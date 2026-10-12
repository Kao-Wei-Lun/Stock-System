"""Frozen range false-break hypothesis; completed bars, historical replay only."""
from collections import Counter
from datetime import timedelta
from types import SimpleNamespace

from paper_trading.cost_model import CostModel, OrderSide, TMF_SPEC
from paper_trading.strategy_engine import Signal, SignalAction, SignalDirection, StrategyConfig

STRATEGY_TYPE = 'tmf_range_rejection_v1'
RULES = dict(window_minutes=30, maximum_efficiency=.25, penetration_fraction=.05,
             minimum_reward_risk=1.2, minimum_reward_cost_ratio=3, confirm_within_minutes=3,
             max_holding_minutes=30, max_signals_per_session=2, cooldown_minutes=15,
             execution='completed_signal_next_open', maximum_contracts=1)


def efficiency(bars):
    closes = [b.close for b in bars]
    distance = sum(abs(b-a) for a,b in zip(closes, closes[1:]))
    return abs(closes[-1]-closes[0]) / distance if distance else 0


def contiguous(bars):
    return all(b.time-a.time == timedelta(minutes=1) for a,b in zip(bars,bars[1:]))


class RangeRejectionStrategyEngine:
    def __init__(self, config=None, cost_model=None, product=TMF_SPEC):
        self.config = config or StrategyConfig.from_dict({'strategy_type':STRATEGY_TYPE})
        self.cost_model, self.product = cost_model or CostModel(), product
        self.signals, self.filter_counts = [], Counter()
        self._entry = self._stop = self._target = None
        self._held = 0
        self.reset_session()

    def reset_session(self):
        self._bars, self._tx = [], []
        self._pending = self._pending_stop = self._pending_target = None
        self._last_time = self._cooldown_until = None
        self._attempts = 0

    @property
    def current_direction(self): return SignalDirection.NEUTRAL

    @property
    def current_atr(self): return 0.0

    def update_tx_bar(self, bar):
        if not self._tx or bar.time > self._tx[-1].time:
            self._tx = (self._tx + [bar])[-30:]

    def warmup_tmf_bar(self, bar, session):
        if self._last_time and bar.time <= self._last_time: return
        if self._last_time and bar.time-self._last_time != timedelta(minutes=1): self._bars=[]; self._pending=None
        self._last_time=bar.time
        self._bars=(self._bars+[bar])[-30:]

    def _blocked(self, reason):
        self.filter_counts[reason] += 1
        return None

    def _signal(self, bar, session, action, reason):
        signal = Signal(bar.time, SignalDirection.LONG if action in (SignalAction.BUY, SignalAction.CLOSE_LONG) else SignalDirection.SHORT,
                        action, entry_price=bar.close, qty=1, reason=f'{STRATEGY_TYPE}_{reason}', session=session)
        self.signals.append(signal)
        return signal

    def update_tmf_bar(self, bar, session, *, has_position=False, position_side=None, position_entry_price=None, position_qty=0):
        if self._last_time and bar.time <= self._last_time: return None
        gap = bool(self._last_time and bar.time-self._last_time != timedelta(minutes=1))
        prior = self._bars
        self.warmup_tmf_bar(bar, session)
        if has_position:
            if self._entry is None: self.set_position_info(position_entry_price, position_side)
            self._held += 1
            long = position_side == OrderSide.BUY
            stop_hit = bar.low <= self._stop if long else bar.high >= self._stop
            target_hit = bar.high >= self._target if long else bar.low <= self._target
            # Same-bar ambiguity is adverse-first; actual execution is next open.
            reason = 'stop_signal' if stop_hit else 'target_signal' if target_hit else 'time_exit' if self._held >= 30 or gap else None
            return self._signal(bar, session, SignalAction.CLOSE_LONG if long else SignalAction.CLOSE_SHORT, reason) if reason else None
        if gap or len(prior) != 30 or not contiguous(prior) or any(b.volume <= 0 for b in prior):
            return self._blocked('incomplete_window')
        if self._attempts >= 2 or (self._cooldown_until and bar.time < self._cooldown_until):
            return self._blocked('session_cap_or_cooldown')
        if len(self._tx) != 30 or not contiguous(self._tx) or not 0 <= (bar.time-self._tx[-1].time).total_seconds() <= 60:
            return self._blocked('unverified_direction_window')
        if efficiency(prior) > .25 or efficiency(self._tx) > .25:
            self._pending = None
            return self._blocked('trending_regime')
        if bar.volume <= 0: return self._blocked('no_volume')
        if self._pending:
            candidate = self._pending
            if bar.time-candidate['time'] > timedelta(minutes=3):
                self._pending=None
                return self._blocked('confirmation_expired')
            long = candidate['long']
            if (bar.low <= candidate['stop'] if long else bar.high >= candidate['stop']):
                self._pending=None
                return self._blocked('false_break_failed')
            confirmed = (candidate['close'] < bar.close < candidate['target'] if long else
                         candidate['target'] < bar.close < candidate['close'])
            if not confirmed: return None
            risk, reward = abs(bar.close-candidate['stop']), abs(candidate['target']-bar.close)
            cost = self.cost_model.total_estimated_cost(1, session, self.product, price=bar.close)
            self._pending=None
            if reward < 1.2*risk or reward*self.product.point_value < 3*cost:
                return self._blocked('reward_below_risk_or_cost_gate')
            self._pending_stop, self._pending_target = candidate['stop'], candidate['target']
            self._attempts += 1
            return self._signal(bar, session, SignalAction.BUY if long else SignalAction.SELL, 'confirmed_false_break')
        high, low = max(b.high for b in prior), min(b.low for b in prior)
        width, middle = high-low, (high+low)/2
        if width < 4*self.product.tick_size or width/bar.close > .02:
            return self._blocked('range_width')
        # The completed candidate is excluded from its own reference range.
        long = bar.low < low-.05*width and low < bar.close < middle
        short = bar.high > high+.05*width and middle < bar.close < high
        if long == short: return None
        self._pending = dict(time=bar.time, long=long, close=bar.close, target=middle,
                             stop=bar.low-self.product.tick_size if long else bar.high+self.product.tick_size)
        return None  # A false break and confirmation cannot share a minute.

    def get_effective_stop_distances(self, bar, session, profile=None):
        return SimpleNamespace(initial_stop=max(abs(bar.close-self._pending_stop),self.product.tick_size))

    def set_position_info(self, entry_price, side):
        self._entry=entry_price
        self._stop=self._pending_stop if self._pending_stop is not None else entry_price
        self._target=self._pending_target if self._pending_target is not None else entry_price
        self._held=0

    def clear_position_info(self):
        self._entry=self._stop=self._target=None
        self._pending=self._pending_stop=self._pending_target=None
        self._held=0
        self._cooldown_until=self._last_time+timedelta(minutes=15) if self._last_time else None
