"""固定規則的微台分時段研究，僅由離線腳本呼叫，不註冊即時 Bot。"""
from collections import defaultdict, deque
from datetime import datetime, time
from math import ceil
from statistics import median
from zoneinfo import ZoneInfo

from paper_trading.cost_model import SessionType
from paper_trading.opening_drift_strategy import OpeningDriftStrategyEngine, window_issue
from paper_trading.regime_pullback_strategy import efficiency_ratio
from paper_trading.replay_engine import ReplayEngine
from paper_trading.strategy_engine import SignalAction, SignalDirection


WINDOWS = ("day", "night", "us")
VARIANTS = ("fixed", "atr", "trend_fixed", "trend_atr", "range_fade")
TAIPEI = ZoneInfo("Asia/Taipei")
NEW_YORK = ZoneInfo("America/New_York")
# NYSE 休市日。遇到未核對的年份就停止，避免把無現貨開盤的夜盤誤算為美股事件。
# https://www.nyse.com/trade/hours-calendars
NYSE_CLOSED = {
    2026: {"01-01", "01-19", "02-16", "04-03", "05-25", "06-19", "07-03", "09-07", "11-26", "12-25"},
    2027: {"01-01", "01-18", "02-15", "03-26", "05-31", "06-18", "07-05", "09-06", "11-25", "12-24"},
}


def window_start(day, window):
    if window == "day":
        return 8 * 60 + 45
    if window == "night":
        return 15 * 60
    if window != "us" or day.year not in NYSE_CLOSED:
        raise ValueError("請先核對時段與 NYSE 年度行事曆")
    if day.weekday() >= 5 or day.strftime("%m-%d") in NYSE_CLOSED[day.year]:
        return None
    opening = datetime.combine(day, time(9, 30), NEW_YORK).astimezone(TAIPEI)
    return opening.hour * 60 + opening.minute - 15


def classify(opening, history):
    """僅取觀察窗首 15 根。ATR 使用 14 個真實波幅的算術平均，前收取自同一合約。"""
    if len(opening) != 15:
        raise ValueError("盤勢分類需要完整的 15 根分鐘棒")
    atr = sum(max(b.high, a.close) - min(b.low, a.close)
              for a, b in zip(opening, opening[1:])) / 14
    er = efficiency_ratio(opening, 14)
    anchor = median(history) if len(history) == 5 else None
    # 先判斷極端波動，即使價格單向移動也不追進。
    if atr <= 0 or anchor is None or anchor <= 0:
        regime = "warmup"
    elif atr > 1.5 * anchor:
        regime = "shock"
    else:
        regime = "trend" if er >= .30 else "range"
    high, low = max(b.high for b in opening), min(b.low for b in opening)
    location = (opening[-1].close - low) / (high - low) if high > low else .5
    return {"atr": atr, "prior5_atr": anchor, "efficiency": er, "regime": regime,
            "stop_points": ceil(1.5 * atr), "close_location": location}


def prepare_windows(data):
    """同一日期的三個時段獨立稽核。稽核僅決定回放樣本，不用出場走勢選方向。"""
    groups = {w: defaultdict(lambda: [[], []]) for w in WINDOWS}
    observed = set()
    starts = {}
    for i, key in enumerate(("tx_bars", "product_bars")):
        previous = None
        for row in data[key]:
            bar = ReplayEngine._parse_bar(row)
            if not bar or (previous is not None and bar.time <= previous):
                raise ValueError(f"{key} 行情格式錯誤、重複或時間倒序")
            if row.get("expiry_date"):
                datetime.fromisoformat(str(row["expiry_date"])[:10])
            previous = bar.time
            minute = bar.time.hour * 60 + bar.time.minute
            if minute < 525:
                continue
            day = bar.time.date().isoformat()
            observed.add(day)
            if day not in starts:
                starts[day] = {w: window_start(bar.time.date(), w) for w in WINDOWS}
            for w, start in starts[day].items():
                if start is not None and start <= minute <= start + 45:
                    groups[w][day][i].append((minute, bar, row))

    samples, exclusions = {}, {}
    for w in WINDOWS:
        samples[w], exclusions[w] = {}, {}
        history = deque(maxlen=5)
        for day in sorted(observed):
            start = starts[day][w]
            if start is None:
                exclusions[w][day] = "nyse_closed"
                continue
            pair = groups[w][day]
            reason = window_issue(day, pair, start, start + 45)
            if reason:
                exclusions[w][day] = reason
                continue
            features = classify([bar for _, bar, _ in pair[1][:15]], history)
            history.append(features["atr"])
            samples[w][day] = {"start": start, "features": features,
                               "bars": [[r for _, _, r in rows] for rows in pair]}
    return samples, exclusions


class RegimeWindowEngine(OpeningDriftStrategyEngine):
    """重用 v1 的雙商品同向、延後一分鐘、單口、停損及第 45 分鐘出場邏輯。"""
    def __init__(self, window, variant, features, side="both"):
        if window not in WINDOWS or variant not in VARIANTS or side not in ("both", "buy", "sell"):
            raise ValueError("無此固定研究版本")
        self.window, self.variant, self.features, self.side = window, variant, features, side
        self.name = f"tmf_{window}_{variant}"
        self.session = SessionType.DAY if window == "day" else SessionType.NIGHT
        super().__init__()

    def update_tx_bar(self, bar):
        if self.tx is None:
            self.start_minute = window_start(bar.time.date(), self.window)
        super().update_tx_bar(bar)

    def entry_signal(self, bar):
        signal = super().entry_signal(bar)
        if not signal:
            return None
        info = self.features[bar.time.date().isoformat()]
        if self.variant.startswith("trend") and info["regime"] != "trend":
            self.filter_counts["not_trend"] += 1
            return None
        if self.variant == "range_fade":
            # 震盪盤只在雙商品同向、微台收在區間外側四分之一時反向模擬。
            up = signal.action == SignalAction.BUY
            near_edge = info["close_location"] >= .75 if up else info["close_location"] <= .25
            if info["regime"] != "range" or not near_edge:
                self.filter_counts["not_range_edge"] += 1
                return None
            signal.action = SignalAction.SELL if up else SignalAction.BUY
            signal.direction = SignalDirection.SHORT if up else SignalDirection.LONG
        if self.side != "both" and signal.action.value != self.side:
            self.filter_counts["other_side"] += 1
            return None
        # ATR 超出風險預算交給原有 RiskEngine 拒單，絕不縮窄停損來取得口數。
        if self.variant in ("atr", "trend_atr", "range_fade"):
            self.stop_points = info["stop_points"]
            if self.stop_points <= 0:
                return None
        return signal


class RegimeReplay(ReplayEngine):
    def __init__(self, window, variant, selected, risk, cost, side="both"):
        super().__init__(risk_config=risk, cost_model=cost)
        self.settings = (window, variant, {d: v["features"] for d, v in selected.items()}, side)

    def _make_strategy(self):
        return RegimeWindowEngine(*self.settings)
