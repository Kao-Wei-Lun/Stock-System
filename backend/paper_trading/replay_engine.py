"""
QuantVision Pro — Paper Trading Replay Engine

歷史 K 棒回放引擎：
- 逐 bar 迭代 TMF 1m（同步 TX 1m 做方向判斷）
- 策略產生訊號 → 風控檢查 → 模擬委託 → 下一根 bar 撮合
- 收盤前強制平倉（day_only 模式）
- 產出完整回放結果（trades, equity_curve, signals, risk_events, fills, summary）
"""

from __future__ import annotations

import logging
import math
from collections import Counter
from datetime import datetime, date
from typing import Optional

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
)
from paper_trading.simulation_broker import (
    Bar,
    Fill,
    FillReason,
    SimulationBroker,
)
from paper_trading.paper_account import PaperAccount, TradeRecord
from paper_trading.research import assess_strategy
from paper_trading.opening_drift_strategy import (
    STRATEGY_TYPE as OPENING_DRIFT, OpeningDriftStrategyEngine, research_days,
)
from paper_trading.strategy_engine import (
    DAY_TREND_TYPES, DAY_FORWARD_TYPES, HOURLY_TYPES,
    INDICATOR_STRATEGY_TYPES,
    TMF_KD_MACD_MA_STRATEGY_TYPES,
    StrategyConfig,
    StrategyEngine,
    Signal,
    SignalAction,
)

log = logging.getLogger(__name__)


# ─── 回放結果 ─────────────────────────────────────────────────

class ReplayResult:
    """回放結果"""

    def __init__(self):
        self.trades: list[dict] = []
        self.equity_curve: list[dict] = []
        self.signals: list[dict] = []
        self.risk_events: list[dict] = []
        self.fills: list[dict] = []
        self.summary: dict = {}
        self.account_final: dict = {}
        self.bar_count: int = 0
        self.error: Optional[str] = None
        self.execution_quality: dict = {}

    def to_dict(self) -> dict:
        return {
            "trades": self.trades,
            "equity_curve": self.equity_curve,
            "signals": self.signals,
            "risk_events": self.risk_events,
            "fills": self.fills,
            "summary": self.summary,
            "account_final": self.account_final,
            "bar_count": self.bar_count,
            "error": self.error,
            "execution_quality": self.execution_quality,
        }


# ─── 回放引擎 ─────────────────────────────────────────────────

class ReplayEngine:
    """
    歷史 K 棒回放引擎。

    使用方式：
        engine = ReplayEngine(config)
        result = engine.run(tx_bars, tmf_bars)
    """

    def __init__(
        self,
        risk_config: Optional[RiskConfig] = None,
        strategy_config: Optional[StrategyConfig] = None,
        cost_model: Optional[CostModel] = None,
        product: FuturesProductSpec = TMF_SPEC,
    ):
        self.risk_config = risk_config or RiskConfig()
        self.strategy_config = strategy_config or StrategyConfig()
        self.cost_model = cost_model or DEFAULT_COST_MODEL
        self.product = product

    def run_from_repository_rows(self,tx_rows,tmf_rows,tx_contracts,tmf_contracts):
        from paper_trading.replay_data import annotate_contracts

        def bars(rows,contracts):
            normalized = [{
                'time': str(row.get('date') or row.get('timestamp') or ''),
                'open': float(row.get('open',0)), 'high': float(row.get('high',0)),
                'low': float(row.get('low',0)), 'close': float(row.get('close',0)),
                'volume': int(row.get('volume',0)),
            } for row in rows]
            return annotate_contracts(normalized,contracts)

        return self.run(bars(tx_rows,tx_contracts),bars(tmf_rows,tmf_contracts))

    def run(
        self,
        tx_bars: list[dict],
        tmf_bars: list[dict],
        *,
        equity_snapshot_interval: int = 5,
    ) -> ReplayResult:
        """
        執行回放。

        Args:
            tx_bars: TX 1m K 棒 [{"time": ..., "open": ..., "high": ..., "low": ..., "close": ..., "volume": ...}]
            tmf_bars: TMF 1m K 棒
            equity_snapshot_interval: 每 N 根 bar 取一次權益快照

        Returns:
            ReplayResult
        """
        result = ReplayResult()

        if not tmf_bars:
            result.error = "No TMF bar data provided"
            return result

        # Validate chronology before replay. Silently skipping malformed bars can
        # move orders across a close or a roll and manufacture execution prices.
        for label, rows in (("product", tmf_bars), ("direction", tx_bars)):
            previous = None
            for row in rows:
                parsed = self._parse_bar(row, label)
                if parsed is None or (previous is not None and parsed.time <= previous):
                    result.error = f"Invalid or non-increasing {label} minute bars"
                    return result
                previous = parsed.time
                try:
                    if row.get("expiry_date"):
                        date.fromisoformat(str(row["expiry_date"])[:10])
                except ValueError:
                    result.error = "Invalid contract expiry date"
                    return result
        excluded = {}
        kind = self.strategy_config.strategy_type
        if kind == OPENING_DRIFT or kind in DAY_FORWARD_TYPES:
            if self.product.symbol != "TMF" or self.risk_config.holding_policy != HoldingPolicy.DAY_ONLY:
                result.error = "開盤同向策略僅支援微台日內回放"
                return result
            end = 13 * 60 + 44 if kind in HOURLY_TYPES else 9 * 60 + 30
            days, excluded = research_days(tx_bars, tmf_bars, self._parse_bar, end_minute=end)
            if not days:
                result.error = f"沒有通過契約與完整性檢查的 08:45 至 {end // 60:02}:{end % 60:02} 日盤資料"
                return result
            tx_bars = [row for tx, _ in days.values() for row in tx]
            tmf_bars = [row for _, tmf in days.values() for row in tmf]
            if kind in DAY_TREND_TYPES:
                from paper_trading.opening_regime_research import classify
                history = []
                self._opening_features = {}
                for day, (_, rows) in days.items():
                    info = classify([self._parse_bar(r) for r in rows[:15]], history[-5:])
                    self._opening_features[day] = info
                    history.append(info["atr"])
        quality = result.execution_quality = {
            "policy_version": "contract-aware-replay-v1", "complete": True,
            "unverified_product_bars": sum(not (b.get("contract_symbol") and b.get("expiry_date")) for b in tmf_bars),
            "unverified_direction_bars": sum(not (b.get("contract_symbol") and b.get("expiry_date")) for b in tx_bars),
            "gaps_with_position": 0, "cancelled_boundary_orders": 0, "contract_resets": 0,
        }

        if kind == OPENING_DRIFT or kind in DAY_FORWARD_TYPES:
            quality.update(included_days=len(days), excluded_days=excluded)

        # 初始化元件
        account = PaperAccount(
            starting_equity=self.risk_config.starting_equity,
            cost_model=self.cost_model,
            product=self.product,
            margin_per_contract=self.risk_config.initial_margin_per_contract,
        )
        risk = RiskEngine(self.risk_config, self.cost_model, self.product)
        broker = SimulationBroker(self.cost_model, self.product)
        strategy = self._make_strategy()
        prior_filter_counts = Counter()

        def reset_strategy():
            prior_filter_counts.update(getattr(strategy, "filter_counts", {}))
            return self._make_strategy()

        # 建立 TX bar 索引（用時間戳對齊）
        tx_bar_map = self._build_bar_map(tx_bars)

        # 追蹤日曆日與期貨交易時段。夜盤跨午夜時仍屬於同一個策略 session。
        current_date: Optional[str] = None
        current_session_key: Optional[str] = None
        bar_count = 0
        last_bar = None
        last_contract = None
        last_tx_contract = None

        for raw_bar in tmf_bars:
            tmf_bar = self._parse_bar(raw_bar, "TMF")
            if tmf_bar is None:
                continue

            # 判斷時段
            session = determine_session(tmf_bar.time)
            if session is None:
                continue

            contract = raw_bar.get("contract_symbol")
            expiry = date.fromisoformat(str(raw_bar["expiry_date"])[:10]) if raw_bar.get("expiry_date") else None
            is_expiry = expiry == tmf_bar.time.date()
            days_to_expiry = (expiry - tmf_bar.time.date()).days if expiry else None
            session_key = trading_session_key(tmf_bar.time, session)
            session_changed = current_session_key is not None and session_key != current_session_key
            contract_changed = last_bar is not None and contract != last_contract
            gap = last_bar is not None and not session_changed and (tmf_bar.time - last_bar.time).total_seconds() > 60
            if session_changed or contract_changed or gap:
                cancelled = broker.cancel_pending_orders()
                quality["cancelled_boundary_orders"] += len(cancelled)
                if cancelled:
                    risk.record_risk_event("boundary_orders_cancelled", {"bar_time": tmf_bar.time.isoformat(), "count": len(cancelled)})
                if account.position and (contract_changed or (session_changed and self.risk_config.holding_policy == HoldingPolicy.DAY_ONLY)):
                    # Do not mark to the next contract, or retrospectively fill on
                    # the last old bar. The missing execution cannot be verified.
                    result.error = "Unresolved position at contract/session boundary; missing close data. Replay stopped without synthetic fill."
                    quality["complete"] = False
                    break
                if gap and account.position:
                    quality["gaps_with_position"] += 1
                    risk.record_risk_event("execution_gap_with_position", {"bar_time": tmf_bar.time.isoformat(), "previous_time": last_bar.time.isoformat()})
                # Keep the existing stop/ATR state across a gap while holding.
                # Its unobserved execution is flagged, never reconstructed.
                if contract_changed or (gap and not account.position):
                    strategy = reset_strategy()
                    if contract_changed:
                        quality["contract_resets"] += 1

            if raw_bar.get("contract_metadata_status") in ("unmatched", "ambiguous"):
                broker.cancel_pending_orders()
                if account.position:
                    result.error = "Contract identity missing while a position is open; replay stopped."
                    quality["complete"] = False
                    break
                # New enriched data must not silently fall back to alias execution.
                strategy = reset_strategy()
                last_bar, last_contract, current_session_key = tmf_bar, contract, session_key
                continue
            after_expiry_close = is_expiry and (
                (session == SessionType.NIGHT and tmf_bar.time.hour >= 15)
                or (session == SessionType.DAY and tmf_bar.time.hour * 60 + tmf_bar.time.minute >= 810)
            )
            expired = days_to_expiry is not None and (days_to_expiry < 0 or after_expiry_close)
            if expired:
                broker.cancel_pending_orders()
                if account.position:
                    result.error = "Expired contract position has no verified pre-expiry close; replay stopped."
                    quality["complete"] = False
                    break
                continue

            bar_count += 1

            # 新的日曆日只重置帳戶單日統計，不重置策略狀態。
            bar_date = risk_day_key(tmf_bar.time)
            if bar_date != current_date:
                current_date = bar_date
                account.reset_daily()

            if session_key != current_session_key:
                current_session_key = session_key
                strategy.reset_session()

            # 同步 TX bar
            tx_key = tmf_bar.time.strftime("%Y-%m-%d %H:%M")
            tx_raw = tx_bar_map.get(tx_key)
            direction_verified = not tx_raw or tx_raw.get("contract_metadata_status") not in ("unmatched", "ambiguous")
            if not direction_verified:
                broker.cancel_pending_orders()
                if not account.position:
                    strategy = reset_strategy()
            if tx_raw and direction_verified:
                tx_bar = self._parse_bar(tx_raw, "TXF")
                if tx_bar:
                    tx_contract = tx_raw.get("contract_symbol")
                    if last_tx_contract is not None and tx_contract != last_tx_contract:
                        broker.cancel_pending_orders()
                        if account.position:
                            result.error = "Direction contract rolled while a position was open; replay stopped."
                            quality["complete"] = False
                            break
                        strategy = reset_strategy()
                        quality["contract_resets"] += 1
                    last_tx_contract = tx_contract
                    strategy.update_tx_bar(tx_bar)

            last_bar, last_contract = tmf_bar, contract
            # Pending orders must pass the current bar's session/expiry rules,
            # before any fill. A close signal is not a license to open after close.
            if risk.check_must_flatten(tmf_bar.time, session, is_expiry_day=is_expiry) or not account.position and not risk.check_can_open(
                    account.get_account_state(), tmf_bar.time, is_expiry_day=is_expiry, days_to_expiry=days_to_expiry).allowed:
                broker.cancel_pending_orders()

            # 1. 用當前 bar 撮合待成交委託
            fills = broker.process_bar(tmf_bar)
            for fill in fills:
                trade = account.on_fill(fill)
                result.fills.append(fill.to_dict())
                if account.position and account.position.side == fill.side:
                    strategy.set_position_info(fill.fill_price, fill.side)
                if trade:
                    result.trades.append(trade.to_dict())
                    if account.position:
                        reducer = getattr(strategy, "on_position_reduced", None)
                        if callable(reducer):
                            reducer()
                    else:
                        strategy.clear_position_info()

            # 2. 更新帳戶未實現損益
            account.on_bar(tmf_bar.close, tmf_bar.time)

            # 3. 檢查是否需要強制平倉（收盤前 / 風控）
            if account.position and risk.check_must_flatten(tmf_bar.time, session, is_expiry_day=is_expiry):
                close_side = OrderSide.SELL if account.position.is_long else OrderSide.BUY
                fill = broker.force_flatten_fill(
                    tmf_bar.symbol or "TMF",
                    close_side,
                    account.position.qty,
                    tmf_bar,
                    reason=FillReason.SESSION_CLOSE,
                    session=session,
                )
                trade = account.on_fill(fill)
                result.fills.append(fill.to_dict())
                if trade:
                    result.trades.append(trade.to_dict())
                if account.position:
                    reducer = getattr(strategy, "on_position_reduced", None)
                    if callable(reducer):
                        reducer()
                else:
                    strategy.clear_position_info()
                risk.record_risk_event("session_close_flatten", {
                    "bar_time": tmf_bar.time.isoformat(),
                    "session": session.value,
                })
                broker.cancel_pending_orders()
                continue  # 已平倉，跳過策略判斷

            # 4. 檢查單日虧損 / 回撤限制 → 強制平倉
            if account.position:
                acct_state = account.get_account_state()
                if risk.check_daily_loss_limit(acct_state) or risk.check_drawdown_limit(acct_state):
                    close_side = OrderSide.SELL if account.position.is_long else OrderSide.BUY
                    fill = broker.force_flatten_fill(
                        tmf_bar.symbol or "TMF",
                        close_side,
                        account.position.qty,
                        tmf_bar,
                        reason=FillReason.RISK_FLATTEN,
                        session=session,
                    )
                    trade = account.on_fill(fill)
                    result.fills.append(fill.to_dict())
                    if trade:
                        result.trades.append(trade.to_dict())
                    if account.position:
                        reducer = getattr(strategy, "on_position_reduced", None)
                        if callable(reducer):
                            reducer()
                    else:
                        strategy.clear_position_info()
                    event_type = "daily_loss_limit" if risk.check_daily_loss_limit(acct_state) else "max_drawdown"
                    risk.record_risk_event(event_type, {
                        "bar_time": tmf_bar.time.isoformat(),
                        "equity": acct_state.equity,
                    })
                    broker.cancel_pending_orders()
                    continue

            # 5. 策略判斷
            signal = strategy.update_tmf_bar(
                tmf_bar,
                session,
                has_position=account.position is not None,
                position_side=account.position.side if account.position else None,
                position_entry_price=account.position.avg_entry_price if account.position else None,
                position_qty=account.position.qty if account.position else 0,
            )

            if signal:
                result.signals.append(signal.to_dict())

                # 停損/停利出場
                if signal.action in (SignalAction.CLOSE_LONG, SignalAction.CLOSE_SHORT):
                    if account.position:
                        close_side = OrderSide.SELL if signal.action == SignalAction.CLOSE_LONG else OrderSide.BUY
                        close_qty = account.position.qty
                        if self.strategy_config.strategy_type == "v2":
                            close_qty = min(account.position.qty, max(1, int(signal.qty or 1)))
                        broker.create_market_order(
                            symbol=tmf_bar.symbol or "TMF",
                            side=close_side,
                            qty=close_qty,
                            session=session,
                            reason=signal.reason,
                            signal_bar_time=tmf_bar.time,
                        )

                # 進場
                elif signal.action in (SignalAction.BUY, SignalAction.SELL):
                    acct_state = account.get_account_state()
                    risk_check = risk.check_can_open(acct_state, tmf_bar.time, is_expiry_day=is_expiry, days_to_expiry=days_to_expiry)
                    if risk_check.allowed and direction_verified:
                        profile = self.strategy_config.get_profile(tmf_bar.time, session)
                        distance_getter = getattr(strategy, "get_effective_stop_distances", None)
                        if callable(distance_getter):
                            stop_distance = distance_getter(tmf_bar, session, profile).initial_stop
                            remaining_profile_qty = max(0, profile.max_qty - abs(acct_state.open_position_qty))
                            requested_qty = max(1, int(signal.qty or 1))
                            size_check = risk.check_order_size(
                                acct_state,
                                requested_qty,
                                stop_distance,
                                session,
                            )
                            qty = requested_qty if size_check.allowed and requested_qty <= remaining_profile_qty else 0
                            if qty <= 0:
                                risk.record_risk_event("order_size_denied", {
                                    "bar_time": tmf_bar.time.isoformat(),
                                    "signal": signal.reason,
                                    "requested_qty": requested_qty,
                                    "profile_allowed_qty": remaining_profile_qty,
                                    **size_check.details,
                                })
                        else:
                            stop_distance = profile.stop_loss_points
                            sizing = risk.calculate_position_sizing(acct_state, stop_distance, session)
                            remaining_profile_qty = max(0, profile.max_qty - abs(acct_state.open_position_qty))
                            qty = min(sizing.addable_contracts, remaining_profile_qty)
                            if qty <= 0:
                                risk.record_risk_event("order_size_denied", {
                                    "bar_time": tmf_bar.time.isoformat(),
                                    "signal": signal.reason,
                                    "requested_qty": qty,
                                    "profile_allowed_qty": remaining_profile_qty,
                                    "allowed_qty": sizing.addable_contracts,
                                    "sizing": sizing.to_dict(),
                                })
                        if qty > 0:
                            order_side = OrderSide.BUY if signal.action == SignalAction.BUY else OrderSide.SELL
                            broker.create_market_order(
                                symbol=tmf_bar.symbol or "TMF",
                                side=order_side,
                                qty=qty,
                                session=session,
                                reason=signal.reason,
                                signal_bar_time=tmf_bar.time,
                            )
                    else:
                        risk.record_risk_event("open_denied", {
                            "bar_time": tmf_bar.time.isoformat(),
                            "reasons": [r.value for r in risk_check.deny_reasons],
                            "signal": signal.reason,
                        })

            # 6. 權益快照
            if bar_count % equity_snapshot_interval == 0:
                account.take_equity_snapshot(tmf_bar.time, tmf_bar.close)

        # 最終：若仍有持倉則平倉（day_only）
        if not result.error and account.position and self.risk_config.holding_policy == HoldingPolicy.DAY_ONLY:
            if last_bar:
                close_side = OrderSide.SELL if account.position.is_long else OrderSide.BUY
                fill = broker.force_flatten_fill(
                    last_bar.symbol, close_side, account.position.qty, last_bar,
                    reason=FillReason.SESSION_CLOSE,
                    session=determine_session(last_bar.time),
                )
                trade = account.on_fill(fill)
                result.fills.append(fill.to_dict())
                if trade:
                    result.trades.append(trade.to_dict())
                strategy.clear_position_info()

        # 最終權益快照
        if last_bar:
            account.take_equity_snapshot(last_bar.time, last_bar.close)

        # 組裝結果
        result.equity_curve = [s.to_dict() for s in account.equity_snapshots]
        result.risk_events = risk.get_risk_events()
        result.summary = account.get_summary()
        if self.strategy_config.strategy_type == 'tmf_shared_regime_pool_v1':
            result.summary['capital_mode'] = 'single_replay_account'
            result.summary['capital_notice'] = '趨勢與震盪訊號互斥，共用同一模擬本金、風控及持倉；不相加獨立 Bot 報酬。'
        prior_filter_counts.update(getattr(strategy, 'filter_counts', {}))
        result.summary['entry_filter_counts'] = dict(prior_filter_counts)
        result.summary["research_assessment"] = assess_strategy(
            result.trades, max_drawdown_pct=account.max_drawdown_pct * 100,
            cost_model_version=self.cost_model.cost_model_version,
        )
        if self.strategy_config.strategy_type == OPENING_DRIFT:
            # 全期統計可能因回撤停交易而略過後續虧損，不可據此升級策略。
            assessment = result.summary["research_assessment"]
            assessment["status"] = "review_required"
            assessment["reasons"].append("開盤同向 v1 在 2026 年分段驗證未通過，僅供歷史研究。")
            if any(e["event_type"] == "max_drawdown" for e in result.risk_events):
                assessment["reasons"].append("本次回放觸發回撤限制，後續訊號可能無法開倉。")
        quality["valid_for_research"] = bool(quality["complete"] and not quality["unverified_product_bars"]
            and not quality["unverified_direction_bars"] and not quality["gaps_with_position"] and tx_bars)
        result.summary["execution_quality"] = quality
        if not quality["valid_for_research"]:
            result.summary["research_assessment"]["status"] = "execution_unverified"
            result.summary["research_assessment"]["reasons"].append("契約／到期資料或缺棒執行未通過驗證，不得視為可交易績效")
        result.account_final = account.to_dict()
        result.bar_count = bar_count

        return result

    def _make_strategy(self):
        if self.strategy_config.strategy_type in HOURLY_TYPES:
            from paper_trading.hourly_pullback_strategy import HourlyPullback
            return HourlyPullback(*HOURLY_TYPES[self.strategy_config.strategy_type], {})
        if self.strategy_config.strategy_type in DAY_TREND_TYPES:
            from paper_trading.opening_regime_research import RegimeWindowEngine
            return RegimeWindowEngine("day", DAY_TREND_TYPES[self.strategy_config.strategy_type],
                                      self._opening_features)
        if self.strategy_config.strategy_type == OPENING_DRIFT:
            return OpeningDriftStrategyEngine()
        if self.strategy_config.strategy_type == 'tmf_range_rejection_v1':
            from paper_trading.range_rejection_strategy import RangeRejectionStrategyEngine
            return RangeRejectionStrategyEngine(self.strategy_config, self.cost_model, self.product)
        if self.strategy_config.strategy_type == 'tmf_shared_regime_pool_v1':
            from paper_trading.shared_pool_strategy import SharedRegimePoolStrategyEngine
            return SharedRegimePoolStrategyEngine(self.strategy_config, self.cost_model, self.product)
        if self.strategy_config.strategy_type == "tmf_opening_range_retest_v1":
            from paper_trading.opening_range_strategy import OpeningRangeRetestStrategyEngine
            return OpeningRangeRetestStrategyEngine(self.strategy_config, self.cost_model, self.product)
        if self.strategy_config.strategy_type == "tmf_regime_pullback_v1":
            from paper_trading.regime_pullback_strategy import RegimePullbackStrategyEngine
            return RegimePullbackStrategyEngine(self.strategy_config, self.cost_model, self.product)
        if self.strategy_config.strategy_type == "v2":
            from paper_trading.strategy_v2 import StrategyEngineV2
            return StrategyEngineV2(self.strategy_config)
        if self.strategy_config.strategy_type in TMF_KD_MACD_MA_STRATEGY_TYPES:
            from paper_trading.tmf_kd_macd_ma_strategy import TmfKdMacdMaStrategyEngine
            return TmfKdMacdMaStrategyEngine(self.strategy_config)
        if self.strategy_config.strategy_type in INDICATOR_STRATEGY_TYPES:
            from paper_trading.indicator_combo_strategy import IndicatorComboStrategyEngine
            return IndicatorComboStrategyEngine(self.strategy_config, self.cost_model, self.product)
        return StrategyEngine(self.strategy_config)

    @staticmethod
    def _build_bar_map(bars: list[dict]) -> dict[str, dict]:
        """建立 bar 時間索引"""
        import zoneinfo
        bar_map: dict[str, dict] = {}
        for raw_bar in bars:
            raw_time = raw_bar.get("time") or raw_bar.get("date") or ""
            try:
                dt = datetime.fromisoformat(str(raw_time).replace("Z", "+00:00"))
                if dt.tzinfo is not None:
                    dt = dt.astimezone(zoneinfo.ZoneInfo("Asia/Taipei"))
                else:
                    dt = dt.replace(tzinfo=zoneinfo.ZoneInfo("Asia/Taipei"))
                key = dt.strftime("%Y-%m-%d %H:%M")
                bar_map[key] = raw_bar
            except (ValueError, TypeError):
                continue
        return bar_map

    @staticmethod
    def _parse_bar(raw: dict, symbol: str = "") -> Optional[Bar]:
        """解析 K 棒資料"""
        import zoneinfo
        raw_time = raw.get("time") or raw.get("date") or ""
        try:
            dt = datetime.fromisoformat(str(raw_time).replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                dt = dt.astimezone(zoneinfo.ZoneInfo("Asia/Taipei"))
            else:
                dt = dt.replace(tzinfo=zoneinfo.ZoneInfo("Asia/Taipei"))
        except (ValueError, TypeError):
            return None

        try:
            prices = [float(raw.get(k, 0)) for k in ("open", "high", "low", "close")]
            o, h, l, c = prices
            if not all(math.isfinite(v) and v > 0 for v in prices) or not l <= min(o, c) <= max(o, c) <= h:
                return None
            if not math.isfinite(float(raw.get("volume", 0))) or float(raw.get("volume", 0)) < 0:
                return None
            return Bar(
                time=dt,
                open=float(raw.get("open", 0)),
                high=float(raw.get("high", 0)),
                low=float(raw.get("low", 0)),
                close=float(raw.get("close", 0)),
                volume=int(raw.get("volume", 0)),
                symbol=str(raw.get("contract_symbol") or symbol),
            )
        except (TypeError, ValueError):
            return None
