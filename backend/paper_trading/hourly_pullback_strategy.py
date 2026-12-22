"""微台日盤 60 / (15 或 5) / 1 分鐘回檔，歷史回放與前向模擬共用。"""
from collections import Counter
from datetime import timedelta
from types import SimpleNamespace

from paper_trading.cost_model import OrderSide, SessionType
from paper_trading.indicator_combo_strategy import ClockBarAggregator
from paper_trading.opening_drift_strategy import OPEN_MINUTE
from paper_trading.replay_engine import ReplayEngine
from paper_trading.strategy_engine import HOURLY_TYPES, Signal, SignalAction, SignalDirection


STOP, TARGET, HOLD = 100, 200, 45
LAST_FILL = 12 * 60 + 45
FLAT = LAST_FILL + HOLD


class HourlyPullback:
    def __init__(self, minutes, confirm, trace):
        if minutes not in (5, 15):
            raise ValueError("只比較 5 分與 15 分回檔")
        self.minutes, self.confirm, self.trace = minutes, confirm, trace
        self.name = f"tmf_hourly_{minutes}m_" + ("confirm" if confirm else "direct")
        self.filter_counts = Counter()
        self.reset_session()

    def reset_session(self):
        self.tx = self.hour = self.setup = None
        self.bars = []
        self.direction = 0
        self.attempted = False
        self.clear_position_info()

    def update_tx_bar(self, bar):
        self.tx = bar

    def _new_hour(self):
        # 08:45 起每滿 60 根才更新方向，前一小時的回檔訊號同時失效。
        self.setup = None
        self.hour = h = ClockBarAggregator._aggregate(self.bars[-60:])
        body = h.close - h.open
        self.direction = 0
        if body * (self.tx.close - self.tx_open) > 0 and abs(body) >= .4 * (h.high - h.low):
            self.direction = 1 if body > 0 else -1
        else:
            self.filter_counts["neutral_hour"] += 1

    def update_tmf_bar(self, bar, session, *, has_position=False, position_side=None,
                       position_entry_price=None, position_qty=0):
        if session != SessionType.DAY:
            return None
        minute = bar.time.hour * 60 + bar.time.minute
        if has_position:
            return self._exit(bar, minute, position_side, position_entry_price)
        if self.attempted or minute >= LAST_FILL:
            return None
        if (minute - OPEN_MINUTE != len(self.bars) or not self.tx or self.tx.time != bar.time
                or min(self.tx.volume, bar.volume) <= 0):
            self.attempted = True
            self.filter_counts["incomplete"] += 1
            return None
        if len(self.bars) % 60 == 0:
            self.tx_open = self.tx.open
        self.bars.append(bar)
        n = len(self.bars)
        if n % 60 == 0:
            self._new_hour()
            return None
        if not self.direction or not self._can_observe_setup(bar):
            return None

        # 只對已成立的回檔計時，收盤穿越中點或超過五根就取消。
        mid = (self.hour.high + self.hour.low) / 2
        if self.direction * (bar.close - mid) <= 0:
            self.setup = None
            return None
        if self.setup and bar.time > self.setup.time + timedelta(minutes=5):
            self.setup = None
            self.filter_counts["setup_expired"] += 1
        if self.setup:
            prior = self.bars[-4:-1]
            level = max(b.high for b in prior) if self.direction > 0 else min(b.low for b in prior)
            if self.direction * (bar.close - level) > 0:
                return self._enter(bar, level)
        if n % self.minutes == 0:
            candidate = ClockBarAggregator._aggregate(self.bars[-self.minutes:])
            if self.direction * (candidate.close - candidate.open) < 0:
                self.setup = candidate
                self.filter_counts["pullbacks"] += 1
                if not self.confirm:
                    return self._enter(bar, None)
        return None

    def _can_observe_setup(self, bar):
        return True

    def _enter(self, bar, level):
        self.attempted = True  # 即使風控拒絕，也不追第二次。
        long = self.direction > 0
        self.trace[bar.time.date().isoformat()] = {
            "hour_last_bar": self.hour.time.isoformat(), "hour_open": self.hour.open,
            "hour_close": self.hour.close, "mid": (self.hour.high + self.hour.low) / 2,
            "setup_last_bar": self.setup.time.isoformat(), "setup_open": self.setup.open,
            "setup_close": self.setup.close, "breakout_level": level,
            "signal_bar": bar.time.isoformat(), "signal_close": bar.close,
        }
        return Signal(bar.time, SignalDirection.LONG if long else SignalDirection.SHORT,
                      SignalAction.BUY if long else SignalAction.SELL, qty=1, entry_price=bar.close,
                      session=SessionType.DAY, reason=self.name)

    def get_effective_stop_distances(self, bar, session, profile):
        return SimpleNamespace(initial_stop=STOP)

    def set_position_info(self, entry_price, side):
        self.entry = entry_price

    def clear_position_info(self):
        self.entry = self.first_minute = None

    def _exit(self, bar, minute, side, entry_price):
        # 回放引擎先按開盤價成交，再檢查該分鐘高低。雙觸時歸入停損，均於下一根開盤出場。
        if self.first_minute is None:
            self.first_minute = minute
        price = self.entry if self.entry is not None else entry_price
        long = side == OrderSide.BUY
        stopped = bar.low <= price - STOP if long else bar.high >= price + STOP
        target = bar.high >= price + TARGET if long else bar.low <= price - TARGET
        if not stopped and not target and minute + 1 < min(FLAT, self.first_minute + HOLD):
            return None
        reason = "stop" if stopped else "target" if target else "time"
        return Signal(bar.time, SignalDirection.LONG if long else SignalDirection.SHORT,
                      SignalAction.CLOSE_LONG if long else SignalAction.CLOSE_SHORT,
                      entry_price=bar.close, session=SessionType.DAY, reason=self.name + "_" + reason)


class HourlyForward(HourlyPullback):
    """啟動前行情只建構小時方向，不能產生過去的模擬委託。"""

    def __init__(self, name):
        self.observation_day = self.entry_from = None
        self.message = "等待日盤分鐘線"
        super().__init__(*HOURLY_TYPES[name], {})

    def reset_session(self):
        super().reset_session()
        self.trace.clear()
        self.signals = []

    @property
    def current_direction(self):
        return {1: SignalDirection.LONG, -1: SignalDirection.SHORT, 0: SignalDirection.NEUTRAL}[self.direction]

    def _can_observe_setup(self, bar):
        if self.entry_from and bar.time < self.entry_from:
            self.setup = None
            return False
        return True

    def update_tmf_bar(self, bar, session, **kwargs):
        signal = super().update_tmf_bar(bar, session, **kwargs)
        if signal:
            self.signals.append(signal.to_dict())
        return signal

    def waiting_message(self, minute):
        if minute >= LAST_FILL:
            return "今日進場時段已結束"
        if not self.hour:
            return "等待首根完整小時 K"
        if not self.direction:
            return "小時方向不明，等待下一根小時 K"
        if self.setup:
            return "已回檔，等待 1 分 K 突破確認"
        return f"等待 {self.minutes} 分 K 回檔"

    def state(self):
        return {"day": self.observation_day, "message": self.message,
                "minutes": self.minutes, "confirm": self.confirm,
                "hour_last_bar": self.hour.time.isoformat() if self.hour else None,
                "mid": (self.hour.high + self.hour.low) / 2 if self.hour else None,
                "setup_last_bar": self.setup.time.isoformat() if self.setup else None,
                "stop_points": STOP, "target_points": TARGET, "holding_minutes": HOLD,
                "direction": self.current_direction.value, "signals": self.signals,
                "trace": self.trace.get(self.observation_day)}


class HourlyReplay(ReplayEngine):
    def __init__(self, minutes, confirm, risk, cost):
        super().__init__(risk_config=risk, cost_model=cost)
        self.minutes, self.confirm, self.trace = minutes, confirm, {}

    def _make_strategy(self):
        return HourlyPullback(self.minutes, self.confirm, self.trace)
