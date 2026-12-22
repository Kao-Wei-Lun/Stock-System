"""
QuantVision Pro — Paper Trading Bot Runner

即時模擬交易 Bot：
- 註冊為 FubonRealtimePool 的 message handler
- 接收 TX/TMF 的即時 candle（1m）
- 每收到新 K 棒就驅動一次 策略 → 風控 → 模擬成交閉環
- 支援自動在盤前啟動、收盤停止

共用同一套策略引擎/風控/模擬券商/Paper Account，
與 ReplayEngine 的差異僅在資料驅動方式（即時 WS vs 歷史陣列）。
"""

from __future__ import annotations

import asyncio
import logging
from functools import wraps
from threading import RLock
from datetime import datetime, timezone, timedelta
from enum import Enum
from typing import Any, Callable, Optional

from paper_trading.cost_model import (
    CostModel,
    FuturesProductSpec,
    OrderSide,
    SessionType,
    TMF_SPEC,
    DEFAULT_COST_MODEL,
)
from paper_trading.risk_engine import (
    RiskConfig,
    RiskEngine,
    HoldingPolicy,
    determine_session,
    trading_session_key,
    risk_day_key,
    DAY_SESSION_OPEN, DAY_SESSION_CLOSE, NIGHT_SESSION_OPEN, NIGHT_SESSION_CLOSE,
)
from paper_trading.simulation_broker import (
    Bar,
    FillReason,
    SimulationBroker,
)
from paper_trading.paper_account import PaperAccount
from paper_trading.research import assess_strategy
from paper_trading.strategy_engine import (
    DAY_FORWARD_TYPES, HOURLY_TYPES,
    REPLAY_ONLY_STRATEGIES,
    INDICATOR_STRATEGY_TYPES,
    TMF_KD_MACD_MA_STRATEGY_TYPES,
    StrategyConfig,
    StrategyEngine,
    SignalAction,
)

log = logging.getLogger(__name__)


def has_unobserved_trade_minute(previous: datetime, current: datetime) -> bool:
    """Completed minute bars use open-inclusive, close-exclusive session hours.

    Known daily breaks contain no expected bars. Multi-day/holiday continuity
    cannot be proved by this clock alone, so retain the conservative gap guard.
    """
    missing=int((current-previous).total_seconds()//60)-1
    if missing>1440:return True
    for offset in range(1,missing+1):
        clock=(previous+timedelta(minutes=offset)).time()
        if DAY_SESSION_OPEN<=clock<DAY_SESSION_CLOSE or clock>=NIGHT_SESSION_OPEN or clock<NIGHT_SESSION_CLOSE:
            return True
    return False


def serialized_state(method):
    """SDK callbacks and API threads must observe one coherent simulation state."""
    @wraps(method)
    def locked(self, *args, **kwargs):
        with self._state_lock:
            return method(self, *args, **kwargs)
    return locked


class BotStatus(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    STOPPED = "stopped"
    ERROR = "error"


class PaperTradingBot:
    """
    即時模擬交易 Bot。

    使用方式：
        bot = PaperTradingBot(bot_id=1, config=...)
        bot.start(fubon_realtime_pool)  # 註冊 handler
        # ... bot 自動接收 WS candle 並執行策略
        bot.stop()                       # 取消註冊
    """

    def __init__(
        self,
        bot_id: int,
        *,
        risk_config: Optional[RiskConfig] = None,
        strategy_config: Optional[StrategyConfig] = None,
        cost_model: Optional[CostModel] = None,
        product: FuturesProductSpec = TMF_SPEC,
        tx_symbol: str = "TXF",
        tmf_symbol: str = "TMF",
        tx_requested_symbol: Optional[str] = None,
        tmf_requested_symbol: Optional[str] = None,
        data_source: str = "fubon_neo",
        on_trade: Optional[Callable] = None,
        on_signal: Optional[Callable] = None,
        on_equity_update: Optional[Callable] = None,
        on_risk_event: Optional[Callable] = None,
    ):
        self.bot_id = bot_id
        self.risk_config = risk_config or RiskConfig()
        self.strategy_config = strategy_config or StrategyConfig()
        if self.strategy_config.strategy_type in REPLAY_ONLY_STRATEGIES:
            raise ValueError('此研究策略僅供歷史回放，不可啟動即時 Bot')
        self.cost_model = cost_model or DEFAULT_COST_MODEL
        self.product = product

        # 商品別名 → 用來比對 WS 訊息
        self.tx_symbol = tx_symbol.upper()
        self.tmf_symbol = tmf_symbol.upper()
        self.tx_requested_symbol = (tx_requested_symbol or tx_symbol).upper()
        self.tmf_requested_symbol = (tmf_requested_symbol or tmf_symbol).upper()
        self.data_source = data_source

        # 回調
        self._on_trade = on_trade
        self._on_signal = on_signal
        self._on_equity_update = on_equity_update
        self._on_risk_event = on_risk_event

        # 核心元件
        self.account = PaperAccount(
            starting_equity=self.risk_config.starting_equity,
            cost_model=self.cost_model,
            product=self.product,
            margin_per_contract=self.risk_config.initial_margin_per_contract,
        )
        self.risk = RiskEngine(self.risk_config, self.cost_model, self.product)
        self.broker = SimulationBroker(self.cost_model, self.product)
        self.uses_opening_feed = self.strategy_config.strategy_type in DAY_FORWARD_TYPES
        self.uses_hourly_feed = self.strategy_config.strategy_type in HOURLY_TYPES
        if self.uses_opening_feed:
            from paper_trading.day_trend import DayTrendStrategy
            if self.product.symbol != "TMF" or self.risk_config.holding_policy != HoldingPolicy.DAY_ONLY:
                raise ValueError("日盤趨勢策略只支援微台日內模擬")
            if self.uses_hourly_feed:
                from paper_trading.hourly_pullback_strategy import HourlyForward
                self.strategy = HourlyForward(self.strategy_config.strategy_type)
                self.data_source = "verified_day_minutes"
            else:
                self.strategy = DayTrendStrategy(self.strategy_config.strategy_type)
                self.data_source = "verified_opening_minutes"
        elif self.strategy_config.strategy_type == "tmf_regime_pullback_v1":
            from paper_trading.regime_pullback_strategy import RegimePullbackStrategyEngine
            self.strategy = RegimePullbackStrategyEngine(self.strategy_config, self.cost_model, self.product)
        elif self.strategy_config.strategy_type == "v2":
            from paper_trading.strategy_v2 import StrategyEngineV2
            self.strategy = StrategyEngineV2(self.strategy_config)
        elif self.strategy_config.strategy_type in TMF_KD_MACD_MA_STRATEGY_TYPES:
            from paper_trading.tmf_kd_macd_ma_strategy import TmfKdMacdMaStrategyEngine
            self.strategy = TmfKdMacdMaStrategyEngine(self.strategy_config)
        elif self.strategy_config.strategy_type in INDICATOR_STRATEGY_TYPES:
            from paper_trading.indicator_combo_strategy import IndicatorComboStrategyEngine
            self.strategy = IndicatorComboStrategyEngine(self.strategy_config, self.cost_model, self.product)
        else:
            self.strategy = StrategyEngine(self.strategy_config)

        # 狀態
        self._state_lock = RLock()
        self.status = BotStatus.IDLE
        self._handler_ref = None
        self._realtime_pool = None
        self._current_date: Optional[str] = None
        self._current_session_key: Optional[str] = None
        self._bar_count = 0
        self._warmup_bar_count = 0
        self._warmup_completed_at: Optional[datetime] = None
        self._tick_aggregator: dict[str, dict] = {}
        self._last_processed_minute: dict[str, str] = {}
        self._last_processed_tx_minute: dict[str, str] = {}
        self._latest_realtime_bar: Optional[Bar] = None
        self._latest_realtime_bar_is_partial = False

        # 統計
        self.started_at: Optional[datetime] = None
        self.stopped_at: Optional[datetime] = None
        self._checkpoint_path = None
        self._checkpoint_restored = False
        self._checkpoint_error = None
        self._checkpoint_error_code = None
        self._price_gap = None
        self.experiment = None
        self._checkpoint_rollover_pending = False
        self._checkpoint_rollover = None
        self._pending_initial_margin = None
        self._resume_needs_check = False
        self._resume_first_tick_minutes = {}
        self._persistence_offsets = {'fills':0,'equity':0,'risk':0}

    @serialized_state
    def persistence_batch(self,limit=80):
        sources={'fills':self.broker.all_fills,'equity':self.account.equity_snapshots,
                 'risk':self.risk.get_risk_events()}
        values={}
        for key,source in sources.items():
            start=self._persistence_offsets[key]
            values[key]=[row if isinstance(row,dict) else row.to_dict() for row in source[start:start+limit]]
        return values

    @serialized_state
    def mark_persisted(self,batch):
        for key,rows in batch.items():
            self._persistence_offsets[key]+=len(rows)

    @serialized_state
    def start(self, realtime_pool=None) -> bool:
        """
        啟動 Bot。

        如果提供 realtime_pool，則註冊 message handler 接收即時 candle。
        """
        if self.status == BotStatus.RUNNING:
            return True
        if self._checkpoint_rollover_pending:
            raise ValueError('新契約資料不足，尚未完成換月預熱')

        requires_durable_settlement = bool(self._checkpoint_rollover and
                                           self._checkpoint_rollover.get('expiry_settlement'))
        if requires_durable_settlement:
            # Do not attach live feeds unless accounting and the new contract
            # are durably published together. A failed write can be retried.
            from paper_trading.checkpoint import save
            save(self)

        self.status = BotStatus.RUNNING
        self.started_at = datetime.now()
        if not self._warmup_bar_count and not self._checkpoint_restored:
            self._current_date = None
            self._current_session_key = None
        if not self._checkpoint_restored:
            self._bar_count = 0
        if not requires_durable_settlement:
            self.save_checkpoint()

        if realtime_pool is not None and not self.uses_opening_feed:
            self._realtime_pool = realtime_pool
            self._handler_ref = lambda msg: self._on_ws_message(msg)
            try:
                realtime_pool.register_message_handler(self._handler_ref)
                source_id = f"paper_bot_{self.bot_id}"
                realtime_pool.track_ticker(self.tx_symbol, source=source_id)
                realtime_pool.track_ticker(self.tmf_symbol, source=source_id)
            except Exception:
                # Failed registration must not leave an unowned callback that
                # keeps writing the same checkpoint after the API retries.
                try:
                    self.stop(realtime_pool)
                finally:
                    self.status = BotStatus.ERROR
                raise
            
            log.info(
                "Paper trading bot %s started, listening for %s / %s",
                self.bot_id, self.tx_symbol, self.tmf_symbol,
            )

        return True

    @serialized_state
    def warm_up(self, tx_bars: list[dict], tmf_bars: list[dict]) -> int:
        """Prime strategy indicators from historical bars without creating orders or fills."""
        if self._checkpoint_restored and not self._checkpoint_rollover_pending:
            return self._warmup_bar_count
        rollover = self._checkpoint_rollover_pending
        tx_bar_map: dict[str, Bar] = {}
        for raw_bar in tx_bars or []:
            tx_bar = self._parse_candle(raw_bar, self.tx_symbol)
            if tx_bar is None:
                continue
            tx_bar_map[tx_bar.time.strftime("%Y-%m-%d %H:%M")] = tx_bar
        if tx_bar_map:
            self._last_processed_tx_minute[self.tx_symbol] = max(tx_bar_map)

        parsed_tmf_bars = []
        for raw_bar in tmf_bars or []:
            tmf_bar = self._parse_candle(raw_bar, self.tmf_symbol)
            if tmf_bar is not None:
                parsed_tmf_bars.append(tmf_bar)
        parsed_tmf_bars.sort(key=lambda item: item.time)
        if rollover and not any(bar.time.strftime('%Y-%m-%d %H:%M') in tx_bar_map
                                and determine_session(bar.time) is not None for bar in parsed_tmf_bars):
            raise ValueError('新契約缺少可對齊的方向／交易 K 線，停止換月預熱')

        warmed = 0
        last_tmf_bar: Optional[Bar] = None
        for tmf_bar in parsed_tmf_bars:
            session = determine_session(tmf_bar.time)
            if session is None:
                continue

            if rollover:
                # Historical warmup must never reset restored daily P&L, loss
                # limits, equity or cooldown. Live candles handle the risk day.
                session_key = trading_session_key(tmf_bar.time, session)
                if session_key != self._current_session_key:
                    self._current_session_key = session_key
                    self.strategy.reset_session()
            else:
                self._ensure_trading_context(tmf_bar, session)

            tx_bar = tx_bar_map.get(tmf_bar.time.strftime("%Y-%m-%d %H:%M"))
            if tx_bar is not None:
                self.strategy.update_tx_bar(tx_bar)

            warmup_tmf_bar = getattr(self.strategy, "warmup_tmf_bar", None)
            if callable(warmup_tmf_bar):
                warmup_tmf_bar(tmf_bar, session)
            else:
                self.strategy.update_tmf_bar(tmf_bar, session)
            warmed += 1
            last_tmf_bar = tmf_bar

        self._warmup_bar_count = warmed
        self._warmup_completed_at = datetime.now() if warmed else None
        if last_tmf_bar is not None:
            self._last_processed_minute[last_tmf_bar.symbol or self.tmf_symbol] = (
                last_tmf_bar.time.strftime("%Y-%m-%d %H:%M")
            )
        if rollover and warmed:
            self._checkpoint_rollover_pending = False
        return warmed

    @serialized_state
    def stop(self, realtime_pool=None) -> None:
        """停止 Bot"""
        self.status = BotStatus.STOPPED
        self.stopped_at = datetime.now()

        # Always detach from the actual registration owner, including error
        # recovery paths which do not have a pool argument.
        realtime_pool = self._realtime_pool or realtime_pool

        if realtime_pool and self._handler_ref:
            realtime_pool.unregister_message_handler(self._handler_ref)
            self._handler_ref = None
            
            # 解除追蹤
            source_id = f"paper_bot_{self.bot_id}"
            realtime_pool.untrack_ticker(self.tx_symbol, source=source_id)
            realtime_pool.untrack_ticker(self.tmf_symbol, source=source_id)
        self._realtime_pool = None

        log.info("Paper trading bot %s stopped", self.bot_id)
        self.save_checkpoint()

    @serialized_state
    def save_checkpoint(self):
        if self._checkpoint_path is None:
            return
        try:
            from paper_trading.checkpoint import save
            save(self)
        except Exception as exc:
            self._checkpoint_error = type(exc).__name__
            self.status = BotStatus.ERROR
            raise

    @serialized_state
    def process_candle(self, symbol: str, candle_data: dict, *, is_partial: bool = False) -> None:
        """
        處理一根新的 candle。

        可由 WS handler 或手動呼叫（用於測試）。
        """
        if self.status != BotStatus.RUNNING or self.uses_opening_feed:
            return

        bar = self._parse_candle(candle_data, symbol)
        if bar is None:
            return

        normalized_symbol = symbol.upper()

        # 判斷是 TX 還是 TMF
        is_tx = self._matches_configured_symbol(normalized_symbol, self.tx_symbol, ("TXF", "TX"))
        is_tmf = self._matches_configured_symbol(normalized_symbol, self.tmf_symbol, ("TMF",))

        checkpoint_before = self._checkpoint_progress(normalized_symbol)
        if is_tx:
            self._process_tx_candle(bar, is_partial=is_partial)
            # TMF 虛擬商品（或微台指）若無獨立 WS 報價，可直接以 TXF 報價做為 TMF 價格
            if self.tmf_symbol.upper() == "TMF":
                from paper_trading.simulation_broker import Bar
                tmf_bar = Bar(
                    time=bar.time,
                    open=bar.open,
                    high=bar.high,
                    low=bar.low,
                    close=bar.close,
                    volume=bar.volume,
                    symbol="TMF",
                )
                self._process_tmf_candle(tmf_bar, is_partial=is_partial)
        elif is_tmf:
            self._process_tmf_candle(bar, is_partial=is_partial)

        # Each websocket update can revise the same minute. Persist every
        # strategy advance, exposure gap and risk extreme, but do not fsync
        # the whole simulation on the SDK thread for a mark-only update.
        if not is_partial and checkpoint_before != self._checkpoint_progress(normalized_symbol):
            self.save_checkpoint()

    def _checkpoint_progress(self, symbol: str) -> tuple:
        return (
            self.status, self._bar_count, self._last_processed_tx_minute.get(symbol),
            self.account.peak_equity, self.account.max_drawdown_pct,
        )

    def _is_relevant_symbol(self, symbol: str) -> bool:
        normalized_symbol = symbol.upper()
        return (
            self._matches_configured_symbol(normalized_symbol, self.tx_symbol, ("TXF", "TX"))
            or self._matches_configured_symbol(normalized_symbol, self.tmf_symbol, ("TMF",))
        )

    @staticmethod
    def _matches_configured_symbol(
        symbol: str,
        configured_symbol: str,
        alias_prefixes: tuple[str, ...],
    ) -> bool:
        configured = configured_symbol.upper()
        if symbol == configured:
            return True
        if configured in alias_prefixes:
            return any(symbol.startswith(prefix) for prefix in alias_prefixes)
        return False

    @serialized_state
    def get_state(self) -> dict:
        """取得 Bot 目前狀態"""
        # 最近 50 筆成交
        recent_fills = []
        for f in self.broker.all_fills[-50:]:
            try:
                recent_fills.append(f.to_dict())
            except Exception:
                pass

        # 已完成的交易紀錄
        trades = []
        for t in self.account.trades[-50:]:
            try:
                trades.append(t.to_dict())
            except Exception:
                pass

        # 風控事件
        risk_events = self.risk.get_risk_events()[-20:]
        v2_stop_distances = None
        distance_getter = getattr(self.strategy, "get_effective_stop_distances", None)
        if callable(distance_getter) and self._latest_realtime_bar is not None:
            try:
                session = determine_session(self._latest_realtime_bar.time)
                if session is not None:
                    v2_stop_distances = distance_getter(self._latest_realtime_bar, session).to_dict()
            except Exception:
                v2_stop_distances = None

        return {
            "bot_id": self.bot_id,
            "day_trend": self.strategy.state() if self.uses_opening_feed and not self.uses_hourly_feed else None,
            "hourly_pullback": self.strategy.state() if self.uses_hourly_feed else None,
            "checkpoint": {"enabled": self._checkpoint_path is not None, "restored": self._checkpoint_restored,
                           "error": self._checkpoint_error, "rollover": self._checkpoint_rollover,
                           "rollover_pending": self._checkpoint_rollover_pending,
                           "error_code": self._checkpoint_error_code, "gap": self._price_gap},
            "experiment": self.experiment,
            "status": self.status.value,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "stopped_at": self.stopped_at.isoformat() if self.stopped_at else None,
            "bar_count": self._bar_count,
            "warmup_bar_count": self._warmup_bar_count,
            "warmup_completed_at": self._warmup_completed_at.isoformat() if self._warmup_completed_at else None,
            "latest_realtime_bar": self._latest_realtime_bar.to_dict() if self._latest_realtime_bar else None,
            "latest_realtime_bar_is_partial": self._latest_realtime_bar_is_partial,
            "v2_stop_distances": v2_stop_distances,
            "data_source": self.data_source,
            "direction_symbol": self.tx_requested_symbol,
            "product_symbol": self.tmf_requested_symbol,
            "resolved_direction_symbol": self.tx_symbol,
            "resolved_product_symbol": self.tmf_symbol,
            "strategy_config": self.strategy_config.to_dict(),
            "strategy_variant": getattr(self.strategy_config, "v2_variant", "baseline"),
            "account": self.account.to_dict(),
            "pending_orders": len(self.broker.pending_orders),
            "total_fills": len(self.broker.all_fills),
            "direction": self.strategy.current_direction.value,
            "recent_fills": recent_fills,
            "trades": trades,
            "risk_events": risk_events,
            "capital_mode": "independent_experiment",
            "cost_model_version": self.cost_model.cost_model_version,
            "research_assessment": assess_strategy(
                [t.to_dict() for t in self.account.trades],
                max_drawdown_pct=self.account.max_drawdown_pct * 100,
                cost_model_version=self.cost_model.cost_model_version,
            ),
        }

    # ─── Private ──────────────────────────────────────────────

    def _on_ws_message(self, message: dict) -> None:
        # Drop unrelated traffic before taking the simulation lock. Otherwise
        # a futures checkpoint also stalls the stock socket and its ACKs.
        if message.get("market_type") == "stock" or message.get("channel") == "books":
            return
        self._process_ws_message(message)

    @serialized_state
    def _process_ws_message(self, message: dict) -> None:
        """處理來自 FubonRealtimePool 的 WS 訊息"""
        if self.status != BotStatus.RUNNING:
            return
        try:
            event = str(message.get("event") or "").strip().lower()
            if event != "data":
                return

            channel = str(message.get("channel") or "").strip().lower()
            
            data = message.get("data")
            if not isinstance(data, dict):
                return

            symbol = str(data.get("symbol") or "").strip().upper()
            if not symbol:
                return
            if not self._is_relevant_symbol(symbol):
                return

            if "open" in data and "close" in data:
                # 判斷是否為 K 棒資料: Fubon WS aggregates/candles
                self.process_candle(symbol, data)
            elif channel == "trades" and "price" in data:
                # Fubon WS Mode = Speed 時，僅推播 trades。需在此自行合成 1m K棒。
                price = float(data["price"])
                volume = float(data.get("volume", 0))
                time_val = data.get("time")
                if not time_val:
                    return
                # time_val 為 microseconds
                trade_dt = datetime.fromtimestamp(time_val / 1000000.0, tz=timezone.utc)
                trade_minute = trade_dt.strftime("%Y-%m-%d %H:%M")
                if self._resume_needs_check:
                    self._resume_first_tick_minutes.setdefault(symbol, trade_minute)

                agg = self._tick_aggregator.get(symbol)
                if agg and agg["minute"] != trade_minute:
                    # 分鐘切換，送出上一分鐘的合成 K 棒
                    candle_payload = {
                        "date": agg["minute"] + ":00+00:00",
                        "open": agg["open"],
                        "high": agg["high"],
                        "low": agg["low"],
                        "close": agg["close"],
                        "volume": agg["volume"],
                    }
                    # A subscription resumed mid-minute does not contain that
                    # minute's opening trades; never fill restored orders on it.
                    if self._resume_first_tick_minutes.get(symbol) != agg['minute']:
                        self.process_candle(symbol, candle_payload)
                    agg = None

                if not agg:
                    agg = {
                        "minute": trade_minute,
                        "open": price,
                        "high": price,
                        "low": price,
                        "close": price,
                        "volume": volume,
                    }
                else:
                    agg["high"] = max(agg["high"], price)
                    agg["low"] = min(agg["low"], price)
                    agg["close"] = price
                    agg["volume"] += volume

                self._tick_aggregator[symbol] = agg

                # 同時我們也將「當前未完成的 K 棒」送出，讓策略能即時反應（Strategy 支援 partial bar 更新）
                candle_payload = {
                    "date": trade_minute + ":00+00:00",
                    "open": agg["open"],
                    "high": agg["high"],
                    "low": agg["low"],
                    "close": agg["close"],
                    "volume": agg["volume"],
                }
                self.process_candle(symbol, candle_payload, is_partial=True)

        except Exception as exc:
            log.warning("Paper trading bot %s WS handler error: %s", self.bot_id, exc)

    def _ensure_trading_context(self, bar: Bar, session: SessionType) -> None:
        bar_date = risk_day_key(bar.time)
        if bar_date != self._current_date:
            self._current_date = bar_date
            self.account.reset_daily()
        session_key = trading_session_key(bar.time, session)
        if session_key != self._current_session_key:
            self._current_session_key = session_key
            self.strategy.reset_session()

    def _process_tx_candle(self, bar: Bar, *, is_partial: bool = False) -> None:
        """處理 TX candle → 更新方向判斷"""
        if is_partial:
            return

        session = determine_session(bar.time)
        if session is None:
            return
        symbol_key = bar.symbol or self.tx_symbol
        tx_bar_minute = bar.time.strftime("%Y-%m-%d %H:%M")
        if self._last_processed_tx_minute.get(symbol_key, '') >= tx_bar_minute:
            return

        self._ensure_trading_context(bar, session)
        self._last_processed_tx_minute[symbol_key] = tx_bar_minute
        self.strategy.update_tx_bar(bar)

    def _apply_pending_initial_margin(self):
        if self._pending_initial_margin is None or self.account.position or self.broker.pending_orders:
            return
        from paper_trading.checkpoint import fingerprint
        # Existing simulated exposure keeps the previous policy through close.
        self.risk_config.initial_margin_per_contract = self._pending_initial_margin
        self.risk.config.initial_margin_per_contract = self._pending_initial_margin
        self.account.margin_per_contract = self._pending_initial_margin
        self._pending_initial_margin = None
        self._checkpoint_fingerprint = fingerprint(self)

    def _process_tmf_candle(
        self, bar: Bar, *, is_partial: bool = False, days_to_expiry: Optional[int] = None,
    ) -> None:
        """處理 TMF candle → 完整交易閉環"""
        bar_minute = bar.time.strftime("%Y-%m-%d %H:%M")
        symbol_key = bar.symbol or self.tmf_symbol
        previous = self._last_processed_minute.get(symbol_key, '')
        if previous > bar_minute:
            return
        # Both restart and live transport gaps invalidate exposure execution.
        # Never fill a pending order over unknown prices or silently clear funds.
        exposed = bool(self.account.position or self.broker.pending_orders)
        if not is_partial and previous and previous < bar_minute and exposed:
            prior_time=datetime.strptime(previous, '%Y-%m-%d %H:%M')
            current_time=bar.time.replace(tzinfo=None)
            seconds = (current_time-prior_time).total_seconds()
            if has_unobserved_trade_minute(prior_time,current_time):
                self._checkpoint_error_code = 'exposure_price_gap'
                self._price_gap = {'previous_minute':previous,'next_minute':bar_minute,
                                   'gap_seconds':seconds,'during_resume':self._resume_needs_check}
                self._checkpoint_error = '離線期間持倉／委託存在缺棒，需核對後續接'
                self.status = BotStatus.ERROR
                return
        if self._resume_needs_check:
            # Unknown prices while offline cannot be treated as uninterrupted fills.
            if is_partial or previous >= bar_minute:
                return
            self._resume_needs_check = False
        self._latest_realtime_bar = bar
        self._latest_realtime_bar_is_partial = is_partial

        session = determine_session(bar.time)
        if session is None:
            return

        if is_partial:
            self.account.on_bar(bar.close, bar.time, advance_bar=False)
            return

        if self._last_processed_minute.get(symbol_key, '') >= bar_minute:
            if self._last_processed_minute.get(symbol_key) == bar_minute:
                self.account.on_bar(bar.close, bar.time, advance_bar=False)
            return

        # 防止同一分鐘內收到多次更新導致 bar_count 狂飆
        self._bar_count += 1
        self._last_processed_minute[symbol_key] = bar_minute

        # Risk-day boundary is independent of strategy session and never midnight.
        self._ensure_trading_context(bar, session)

        # 1. 用當前 bar 撮合待成交委託
        fills = self.broker.process_bar(bar)
        for fill in fills:
            trade = self.account.on_fill(fill)
            if self.account.position and self.account.position.side == fill.side:
                self.strategy.set_position_info(fill.fill_price, fill.side)
            if trade:
                if self.account.position:
                    reducer = getattr(self.strategy, "on_position_reduced", None)
                    if callable(reducer):
                        reducer()
                else:
                    self.strategy.clear_position_info()
                if self._on_trade:
                    try:
                        self._on_trade(self.bot_id, trade.to_dict())
                    except Exception:
                        pass

        # 2. 更新帳戶
        self._apply_pending_initial_margin()
        self.account.on_bar(bar.close, bar.time)

        # 3. 收盤前強制平倉
        if self.account.position and self.risk.check_must_flatten(bar.time, session):
            self._force_flatten(bar, session, FillReason.SESSION_CLOSE)
            return

        # 4. 風控強制平倉
        if self.account.position:
            acct_state = self.account.get_account_state()
            if self.risk.check_daily_loss_limit(acct_state) or self.risk.check_drawdown_limit(acct_state):
                self._force_flatten(bar, session, FillReason.RISK_FLATTEN)
                return

        # 5. 策略判斷
        signal = self.strategy.update_tmf_bar(
            bar,
            session,
            has_position=self.account.position is not None,
            position_side=self.account.position.side if self.account.position else None,
            position_entry_price=self.account.position.avg_entry_price if self.account.position else None,
            position_qty=self.account.position.qty if self.account.position else 0,
        )

        if signal:
            if self._on_signal:
                try:
                    self._on_signal(self.bot_id, signal.to_dict())
                except Exception:
                    pass

            # 出場
            if signal.action in (SignalAction.CLOSE_LONG, SignalAction.CLOSE_SHORT):
                if self.account.position:
                    close_side = OrderSide.SELL if signal.action == SignalAction.CLOSE_LONG else OrderSide.BUY
                    close_qty = self.account.position.qty
                    if self.strategy_config.strategy_type == "v2":
                        close_qty = min(self.account.position.qty, max(1, int(signal.qty or 1)))
                    self.broker.create_market_order(
                        symbol=bar.symbol or self.tmf_symbol,
                        side=close_side,
                        qty=close_qty,
                        session=session,
                        reason=signal.reason,
                        signal_bar_time=bar.time,
                    )

            # 進場
            elif signal.action in (SignalAction.BUY, SignalAction.SELL) and self._pending_initial_margin is None:
                acct_state = self.account.get_account_state()
                risk_check = self.risk.check_can_open(
                    acct_state, bar.time, is_expiry_day=days_to_expiry == 0, days_to_expiry=days_to_expiry,
                )
                if risk_check.allowed:
                    profile = self.strategy_config.get_profile(bar.time, session)
                    distance_getter = getattr(self.strategy, "get_effective_stop_distances", None)
                    if callable(distance_getter):
                        stop_distance = distance_getter(bar, session, profile).initial_stop
                        remaining_profile_qty = max(0, profile.max_qty - abs(acct_state.open_position_qty))
                        requested_qty = max(1, int(signal.qty or 1))
                        size_check = self.risk.check_order_size(
                            acct_state,
                            requested_qty,
                            stop_distance,
                            session,
                        )
                        qty = requested_qty if size_check.allowed and requested_qty <= remaining_profile_qty else 0
                        if qty <= 0:
                            details = {
                                "bar_time": bar.time.isoformat(),
                                "signal": signal.reason,
                                "requested_qty": requested_qty,
                                "profile_allowed_qty": remaining_profile_qty,
                                **size_check.details,
                            }
                            self.risk.record_risk_event("order_size_denied", details)
                            if self._on_risk_event:
                                try:
                                    self._on_risk_event(self.bot_id, {
                                        "type": "order_size_denied",
                                        "details": details,
                                    })
                                except Exception:
                                    pass
                    else:
                        stop_distance = profile.stop_loss_points
                        sizing = self.risk.calculate_position_sizing(acct_state, stop_distance, session)
                        remaining_profile_qty = max(0, profile.max_qty - abs(acct_state.open_position_qty))
                        qty = min(sizing.addable_contracts, remaining_profile_qty)
                        if qty <= 0:
                            details = {
                                "bar_time": bar.time.isoformat(),
                                "signal": signal.reason,
                                "requested_qty": qty,
                                "profile_allowed_qty": remaining_profile_qty,
                                "allowed_qty": sizing.addable_contracts,
                                "sizing": sizing.to_dict(),
                            }
                            self.risk.record_risk_event("order_size_denied", details)
                            if self._on_risk_event:
                                try:
                                    self._on_risk_event(self.bot_id, {
                                        "type": "order_size_denied",
                                        "details": details,
                                    })
                                except Exception:
                                    pass
                    if qty > 0:
                        order_side = OrderSide.BUY if signal.action == SignalAction.BUY else OrderSide.SELL
                        self.broker.create_market_order(
                            symbol=bar.symbol or self.tmf_symbol,
                            side=order_side,
                            qty=qty,
                            session=session,
                            reason=signal.reason,
                            signal_bar_time=bar.time,
                        )
                else:
                    self.risk.record_risk_event("open_denied", {
                        "bar_time": bar.time.isoformat(),
                        "reasons": [r.value for r in risk_check.deny_reasons],
                    })
                    if self._on_risk_event:
                        try:
                            self._on_risk_event(self.bot_id, {
                                "type": "open_denied",
                                "reasons": [r.value for r in risk_check.deny_reasons],
                            })
                        except Exception:
                            pass

        # 6. 權益更新回調
        if self._on_equity_update and self._bar_count % 5 == 0:
            try:
                self._on_equity_update(self.bot_id, self.account.to_dict())
            except Exception:
                pass

    def _force_flatten(self, bar: Bar, session: SessionType, reason: FillReason) -> None:
        """強制平倉"""
        if not self.account.position:
            return

        close_side = OrderSide.SELL if self.account.position.is_long else OrderSide.BUY
        fill = self.broker.force_flatten_fill(
            bar.symbol or self.tmf_symbol,
            close_side,
            self.account.position.qty,
            bar,
            reason=reason,
            session=session,
        )
        trade = self.account.on_fill(fill)
        if trade:
            if self.account.position:
                reducer = getattr(self.strategy, "on_position_reduced", None)
                if callable(reducer):
                    reducer()
            else:
                self.strategy.clear_position_info()
            if self._on_trade:
                try:
                    self._on_trade(self.bot_id, trade.to_dict())
                except Exception:
                    pass

        self.risk.record_risk_event(reason.value, {
            "bar_time": bar.time.isoformat(),
            "session": session.value,
        })

    @staticmethod
    def _parse_candle(data: dict, symbol: str) -> Optional[Bar]:
        """解析 WS candle 或 dict 格式的 K 棒"""
        raw_time = data.get("date") or data.get("time") or ""
        try:
            time_str = str(raw_time).replace("Z", "+00:00").replace(" ", "T")
            dt = datetime.fromisoformat(time_str)
            # 確保時區轉換為台北時間，避免影響 determine_session 時段判斷
            import zoneinfo
            if dt.tzinfo is not None:
                dt = dt.astimezone(zoneinfo.ZoneInfo("Asia/Taipei"))
            else:
                dt = dt.replace(tzinfo=zoneinfo.ZoneInfo("Asia/Taipei"))
        except (ValueError, TypeError):
            return None

        try:
            return Bar(
                time=dt,
                open=float(data.get("open", 0)),
                high=float(data.get("high", 0)),
                low=float(data.get("low", 0)),
                close=float(data.get("close", 0)),
                volume=int(data.get("volume", 0)),
                symbol=symbol.upper(),
            )
        except (TypeError, ValueError):
            return None
