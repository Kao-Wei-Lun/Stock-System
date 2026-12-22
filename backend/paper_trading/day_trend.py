"""微台日盤前向模擬。依序餵入已完成的同月大台與微台分鐘棒。"""
from collections import defaultdict
from datetime import date, datetime, timedelta
import json
from pathlib import Path

from paper_trading.opening_drift_strategy import OPEN_MINUTE, EXIT_MINUTE, window_issue
from paper_trading.opening_regime_research import RegimeWindowEngine, classify
from paper_trading.replay_engine import ReplayEngine
from paper_trading.strategy_engine import DAY_TREND_TYPES, SignalDirection

SIGNAL_ROOT = Path(__file__).resolve().parents[2] / ".runtime" / "paper-signals"


class DayTrendStrategy(RegimeWindowEngine):
    def __init__(self, name):
        self.history = []
        self.history_days = []
        self.observation_day = None
        self.message = "等待日盤分鐘線"
        self.signals = []
        self.skip_entry = False
        super().__init__("day", DAY_TREND_TYPES[name], {})
        self.name = name

    def reset_session(self):
        super().reset_session()
        self.current_direction = SignalDirection.NEUTRAL
        self.features = {}
        self.signals = []
        self.stop_points = 100 if self.variant == "trend_fixed" else None

    def entry_signal(self, bar):
        day = bar.time.date().isoformat()
        info = classify([pair[0] for pair in self.opening[:15]], self.history)
        self.features = {day: info}
        if self.variant == "trend_atr":
            self.stop_points = info["stop_points"]
        if self.skip_entry:
            self.message = "已過進場時間，當日不補單"
            return None
        signal = super().entry_signal(bar)
        if signal:
            self.current_direction = signal.direction
            self.message = "已產生模擬訊號，成交依風控及後續分鐘線判定"
        else:
            self.message = {"warmup": "前五日資料不足", "shock": "波動過大，觀望",
                            "range": "震盪盤，觀望", "trend": "大台與微台未同向，觀望"}[info["regime"]]
        return signal

    def update_tmf_bar(self, bar, session, **kwargs):
        signal = super().update_tmf_bar(bar, session, **kwargs)
        if signal:
            self.signals.append(signal.to_dict())
        return signal

    def state(self):
        return {"day": self.observation_day, "history_days": self.history_days,
                "features": self.features.get(self.observation_day), "message": self.message,
                "stop_points": self.stop_points, "signals": self.signals}


def paired_windows(rows, now, *, end_minute=EXIT_MINUTE):
    """別名與實際合約已由 SQL 逐欄比對。排除重複匹配、未收棒及僅有盤中快照的尾棒。"""
    groups = defaultdict(lambda: [[], []])
    # 同值回補不一定改變 updated_at。有同商品後續分鐘時，不以舊寫入時間誤刪已收棒資料。
    latest = {}
    for row in rows:
        key = (row["ticker"], str(row["date"])[:10])
        latest[key] = max(latest.get(key, ""), str(row["date"]))
    for row in rows:
        bar = ReplayEngine._parse_bar(row)
        if not bar or bar.time + timedelta(minutes=1) > now:
            continue
        updated = row.get("updated_at")
        if str(row["date"]) == latest[(row["ticker"], str(row["date"])[:10])]:
            if not updated or datetime.fromisoformat(str(updated)).replace(tzinfo=now.tzinfo) < bar.time + timedelta(minutes=1):
                continue
        minute = bar.time.hour * 60 + bar.time.minute
        if OPEN_MINUTE <= minute <= end_minute:
            groups[bar.time.date().isoformat()][0 if row["ticker"] == "TXF" else 1].append(
                (minute, bar, {**row, "contract_metadata_status": "verified"}))
    return groups


def seed_history(strategy, groups, day):
    valid = [(d, pair) for d, pair in sorted(groups.items()) if d < day
             and not window_issue(d, pair, OPEN_MINUTE, EXIT_MINUTE)][-5:]
    strategy.history_days = [d for d, _ in valid]
    strategy.history = [classify([b for _, b, _ in pair[1][:15]], [])["atr"] for _, pair in valid]


def publish(bot):
    strategy = bot.strategy
    if not strategy.observation_day:
        return
    path = SIGNAL_ROOT / str(bot.bot_id) / f"signals_{strategy.observation_day}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"paper_only": True, "bot_id": bot.bot_id, "strategy": strategy.name,
               "contract": bot.tmf_symbol, **strategy.state(),
               "trades": [t.to_dict() for t in bot.account.trades
                          if t.entry_time.date().isoformat() == strategy.observation_day]}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    tmp.replace(path)


def advance(bot, rows, now, *, starting=False):
    """依行情時間模擬，啟動前已錯過的訊號不追單。持倉中遇缺棒必須等原始資料。"""
    from paper_trading.bot_runner import BotStatus
    strategy = bot.strategy
    day = now.date().isoformat()
    hourly = bot.uses_hourly_feed
    groups = paired_windows(rows, now, end_minute=810 if hourly else EXIT_MINUTE)
    minute = now.hour * 60 + now.minute
    exposed = bool(bot.account.position or bot.broker.pending_orders)
    if exposed and strategy.observation_day != day:
        bot.status = BotStatus.ERROR
        bot._checkpoint_error = "前一交易日尚有模擬部位或委託，停止跨日撮合，請核對缺棒"
        return
    if strategy.observation_day != day or starting:
        if strategy.observation_day != day:
            strategy.reset_session()
            strategy.observation_day = day
            strategy.message = "等待日盤分鐘線"
            if not hourly:
                strategy.skip_entry = False
        if not hourly:
            seed_history(strategy, groups, day)
            bot._warmup_bar_count = len(strategy.history) * 46
        bot._warmup_completed_at = now
    if hourly:
        # 啟動前及長時間中斷補回的舊棒只暖機。已在帳上的部位／委託仍按完整原始行情續接。
        cutoff = now.replace(second=0, microsecond=0) - timedelta(minutes=0 if starting else 10)
        strategy.entry_from = max(strategy.entry_from or cutoff, cutoff)
    elif not strategy.attempted and ((starting and not exposed and minute >= 541) or minute >= 550):
        strategy.skip_entry = True
    pair = groups.get(day)
    if not pair or not all(pair):
        if minute >= 531:
            strategy.message = "等待同月 TXF／TMF 完整日盤資料"
        return
    end = min(pair[0][-1][0], pair[1][-1][0])
    # 不略過缺棒或把跨月價差當作行情，缺漏修復後才可接續。
    pair = [[item for item in group if item[0] <= end] for group in pair]
    problem = window_issue(day, pair, OPEN_MINUTE, end)
    if problem or pair[0][0][1].symbol != bot.tx_symbol or pair[1][0][1].symbol != bot.tmf_symbol:
        strategy.message = "到期日不進場" if problem == "expiry" else "分鐘線缺漏或合約不符，暫停撮合"
        return
    # window_issue 已核對整個日盤的到期日一致。與回放一樣，以 K 棒日期計算禁開倉天數。
    try:
        expiry = date.fromisoformat(str(pair[1][0][2]["expiry_date"])[:10])
    except ValueError:
        strategy.message = "合約到期日無效，暫停撮合"
        return
    for (_, tx, _), (_, tmf, _) in zip(*pair):
        key = tmf.time.strftime("%Y-%m-%d %H:%M")
        if key <= bot._last_processed_minute.get(bot.tmf_symbol, ""):
            continue
        if bot.status != BotStatus.RUNNING:
            return
        # 先處理同分鐘 TXF，再處理 TMF。以一對為單位儲存續接狀態。
        bot._process_tx_candle(tx)
        bot._process_tmf_candle(tmf, days_to_expiry=(expiry - tmf.time.date()).days)
        if bot.status != BotStatus.RUNNING:
            return
        if hourly and tmf.time < strategy.entry_from and not exposed:
            bot._warmup_bar_count += 1
        elif (hourly or not strategy.skip_entry) and (tmf.time.minute % 5 == 0 or bot.account.position):
            bot.account.take_equity_snapshot(tmf.time, tmf.close)
    if bot.broker.pending_orders:
        strategy.message = "等待下一根完整分鐘線模擬成交"
    elif bot.account.position:
        strategy.message = "模擬持倉中"
    elif strategy.signals:
        strategy.message = "當日模擬已平倉" if len(strategy.signals) > 1 or (
            bot.account.trades and bot.account.trades[-1].entry_time.date() == now.date()
        ) else "風控未允許進場"
    elif hourly:
        strategy.message = strategy.waiting_message(minute)
    elif not strategy.attempted:
        strategy.message = "收集開盤分鐘線"
    bot.save_checkpoint()
    publish(bot)
