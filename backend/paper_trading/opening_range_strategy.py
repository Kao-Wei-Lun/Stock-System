"""Frozen opening-range/retest hypothesis; historical paper replay only."""
from collections import Counter
from datetime import timedelta
from types import SimpleNamespace

from paper_trading.cost_model import CostModel, OrderSide, SessionType, TMF_SPEC
from paper_trading.indicator_combo_strategy import ClockBarAggregator
from paper_trading.strategy_engine import Signal, SignalAction, SignalDirection, StrategyConfig

STRATEGY_TYPE = 'tmf_opening_range_retest_v1'
RULES = {'opening_minutes': 15, 'breakout_buffer_fraction': .10, 'stop_buffer_fraction': .25,
         'max_chase_fraction': .25, 'target_r': 1.5, 'minimum_target_cost_ratio': 3,
         'max_holding_minutes': 60, 'max_signals_per_session': 2, 'cooldown_minutes': 15,
         'tx_max_age_seconds': 60, 'execution': 'signal_on_completed_minute_fill_next_open'}


class OpeningRangeRetestStrategyEngine:
    def __init__(self, config=None, cost_model=None, product=TMF_SPEC):
        self.config = config or StrategyConfig.from_dict({'strategy_type': STRATEGY_TYPE})
        self.cost_model, self.product = cost_model or CostModel(), product
        self.filter_counts = Counter()
        self.signals = []
        self._entry_price = self._entry_side = self._stop = self._target = None
        self._pending_stop = None
        self._held = 0
        self.reset_session()

    def reset_session(self):
        self._opening = []
        self._last_time = self._last_tx_time = None
        self._broken = None
        self._range_valid = True
        self._attempts = 0
        self._cooldown_until = None
        self._tx_aggregator = ClockBarAggregator(5)
        self._tx_closes = []

    @property
    def current_direction(self):
        if len(self._tx_closes) < 3:
            return SignalDirection.NEUTRAL
        return SignalDirection.LONG if self._tx_closes[-1] > self._tx_closes[-3] else SignalDirection.SHORT if self._tx_closes[-1] < self._tx_closes[-3] else SignalDirection.NEUTRAL

    @property
    def current_atr(self):
        return 0.0  # This model uses the observed opening range, not an ATR estimate.

    def update_tx_bar(self, bar):
        if self._last_tx_time and bar.time <= self._last_tx_time:
            return
        self._last_tx_time = bar.time
        completed = self._tx_aggregator.update(bar)
        if completed:
            self._tx_closes = (self._tx_closes + [completed.close])[-3:]

    def _blocked(self, reason):
        self.filter_counts[reason] += 1
        return None

    def update_tmf_bar(self, bar, session, *, has_position=False, position_side=None,
                       position_entry_price=None, position_qty=0):
        if self._last_time and bar.time <= self._last_time:
            return None
        gap = self._last_time is not None and bar.time - self._last_time != timedelta(minutes=1)
        self._last_time = bar.time
        if has_position:
            if self._entry_price is None:
                self.set_position_info(position_entry_price, position_side)
            self._held += 1
            long = position_side == OrderSide.BUY
            stop_hit = bar.low <= self._stop if long else bar.high >= self._stop
            target_hit = bar.high >= self._target if long else bar.low <= self._target
            reason = 'stop_signal' if stop_hit else 'target_signal' if target_hit else 'time_exit' if self._held >= 60 else None
            if reason:
                return self._signal(bar, session, SignalAction.CLOSE_LONG if long else SignalAction.CLOSE_SHORT, reason)
            return None
        opening = bar.time.replace(hour=8, minute=45, second=0, microsecond=0) if session == SessionType.DAY else bar.time.replace(hour=15, minute=0, second=0, microsecond=0)
        if session == SessionType.NIGHT and bar.time.hour < 6:
            opening -= timedelta(days=1)
        elapsed = int((bar.time - opening).total_seconds() // 60)
        if gap:
            self._range_valid = False
        if 0 <= elapsed < 15:
            if elapsed != len(self._opening) or bar.volume <= 0:
                self._range_valid = False
            self._opening.append(bar)
            return None
        if not self._range_valid or len(self._opening) != 15:
            return self._blocked('incomplete_opening_range')
        if self._attempts >= 2 or (self._cooldown_until and bar.time < self._cooldown_until):
            return self._blocked('session_cap_or_cooldown')
        if not self._last_tx_time or not 0 <= (bar.time - self._last_tx_time).total_seconds() <= 60:
            return self._blocked('stale_direction')
        high, low = max(b.high for b in self._opening), min(b.low for b in self._opening)
        width = high - low
        if width < 4 * self.product.tick_size or bar.volume <= 0:
            return self._blocked('range_or_liquidity')
        if self._broken is None:
            if bar.close > high + .1 * width and self.current_direction == SignalDirection.LONG:
                self._broken = ('long', bar.time)
            elif bar.close < low - .1 * width and self.current_direction == SignalDirection.SHORT:
                self._broken = ('short', bar.time)
            return None  # A breakout and its retest may never be the same candle.
        side, broke_at = self._broken
        if bar.time - broke_at > timedelta(minutes=20):
            self._broken = None
            return self._blocked('retest_expired')
        long = side == 'long'
        level = high if long else low
        stop = level - .25 * width if long else level + .25 * width
        if (bar.low <= stop if long else bar.high >= stop):
            self._broken = None
            return self._blocked('failed_breakout')
        retested = bar.low <= level + .1 * width and level < bar.close <= level + .25 * width if long else bar.high >= level - .1 * width and level - .25 * width <= bar.close < level
        direction = SignalDirection.LONG if long else SignalDirection.SHORT
        if not retested or self.current_direction != direction:
            return None
        risk = abs(bar.close - stop)
        cost = self.cost_model.total_estimated_cost(1, session, self.product, price=bar.close)
        if risk * 1.5 * self.product.point_value < 3 * cost:
            return self._blocked('target_below_cost_gate')
        self._pending_stop = stop
        self._attempts += 1
        self._broken = None
        return self._signal(bar, session, SignalAction.BUY if long else SignalAction.SELL, 'opening_range_retest')

    def _signal(self, bar, session, action, reason):
        long = action in (SignalAction.BUY, SignalAction.CLOSE_LONG)
        signal = Signal(bar.time, SignalDirection.LONG if long else SignalDirection.SHORT,
                        action, entry_price=bar.close, qty=1, reason=f'{STRATEGY_TYPE}_{reason}', session=session)
        self.signals.append(signal)
        return signal

    def get_effective_stop_distances(self, bar, session, profile):
        # Position sizing uses structural risk plus existing risk-engine costs.
        return SimpleNamespace(initial_stop=max(abs(bar.close - self._pending_stop), self.product.tick_size))

    def set_position_info(self, entry_price, side):
        self._entry_price, self._entry_side = entry_price, side
        self._stop = self._pending_stop if self._pending_stop is not None else entry_price
        distance = max(abs(entry_price - self._stop), self.product.tick_size)
        self._target = entry_price + (1 if side == OrderSide.BUY else -1) * 1.5 * distance
        self._held = 0

    def clear_position_info(self):
        self._cooldown_until = self._last_time + timedelta(minutes=15) if self._last_time else None
        self._entry_price = self._entry_side = self._stop = self._target = self._pending_stop = None
        self._held = 0
