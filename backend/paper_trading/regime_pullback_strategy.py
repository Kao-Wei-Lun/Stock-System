"""Fixed, unoptimized balanced pullback hypothesis for paper research only."""
from collections import Counter
from datetime import timedelta
import math
from types import SimpleNamespace

from paper_trading.cost_model import CostModel, OrderSide, SessionType, TMF_SPEC
from paper_trading.indicator_combo_strategy import ClockBarAggregator, _build_indicator_snapshot
from paper_trading.strategy_engine import Signal, SignalAction, SignalDirection, StrategyConfig

STRATEGY_TYPE = 'tmf_regime_pullback_v1'


def efficiency_ratio(bars, lookback=20):
    if len(bars) < lookback + 1:
        return None
    closes = [b.close for b in bars[-lookback - 1:]]
    path = sum(abs(b - a) for a, b in zip(closes, closes[1:]))
    return abs(closes[-1] - closes[0]) / path if path else 0.0


class RegimePullbackStrategyEngine:
    """15m TX direction, completed 5m TMF setups, 1m protective signals.

    Thresholds are frozen under this strategy version, not optimized defaults.
    Exits are signals executed by the broker on the NEXT bar, not guaranteed
    stop-price fills. No pyramiding; every entry requests one contract.
    """
    def __init__(self, config=None, cost_model=None, product=TMF_SPEC):
        self.config = config or StrategyConfig.from_dict({'strategy_type': STRATEGY_TYPE})
        self.cost_model, self.product = cost_model or CostModel(), product
        self._tx_aggregator, self._tmf_aggregator = ClockBarAggregator(15), ClockBarAggregator(5)
        self._trend_bars, self._entry_bars, self.signals = [], [], []
        self._trend_snapshot = self._entry_snapshot = None
        self._last_tx_time = self._last_entry_time = None
        self._current_direction = SignalDirection.NEUTRAL
        self._entry_price = self._entry_side = self._stop_price = self._target_price = None
        self._pending_atr = self._entry_atr = None
        self._bars_held = self._session_attempts = 0
        self._cooldown_until = None
        self.filter_counts = Counter()

    @property
    def current_direction(self):
        return self._current_direction

    @property
    def current_atr(self):
        value = (self._entry_snapshot or {}).get('atr14', 0)
        return value if math.isfinite(value) else 0

    def update_tx_bar(self, bar):
        if self._last_tx_time and bar.time <= self._last_tx_time:
            return
        self._last_tx_time = bar.time
        completed = self._tx_aggregator.update(bar)
        if completed:
            self._trend_bars = (self._trend_bars + [completed])[-120:]
            self._trend_snapshot = _build_indicator_snapshot(self._trend_bars)
            t = self._trend_snapshot
            self._current_direction = SignalDirection.NEUTRAL
            if t and all(math.isfinite(t[k]) for k in ('ema20', 'ema60', 'ema20_slope3', 'atr14')):
                if t['close'] > t['ema20'] > t['ema60'] and t['ema20_slope3'] > .1 * t['atr14']:
                    self._current_direction = SignalDirection.LONG
                elif t['close'] < t['ema20'] < t['ema60'] and t['ema20_slope3'] < -.1 * t['atr14']:
                    self._current_direction = SignalDirection.SHORT

    def _append_entry(self, bar):
        self._entry_bars = (self._entry_bars + [bar])[-120:]
        self._entry_snapshot = _build_indicator_snapshot(self._entry_bars)

    def warmup_tmf_bar(self, bar, session):
        completed = self._tmf_aggregator.update(bar)
        if completed:
            self._append_entry(completed)

    def update_tmf_bar(self, bar, session, *, has_position=False, position_side=None,
                       position_entry_price=None, position_qty=0):
        if self._last_entry_time and bar.time <= self._last_entry_time:
            return None
        self._last_entry_time = bar.time
        completed = self._tmf_aggregator.update(bar)
        if completed:
            self._append_entry(completed)
        signal = None
        if has_position and position_side is not None:
            if self._entry_price is None:
                self.set_position_info(position_entry_price, position_side)
            # Intraminute protection remains active even while direction data is stale.
            self._bars_held += 1
            long = position_side == OrderSide.BUY
            stop_hit = bar.low <= self._stop_price if long else bar.high >= self._stop_price
            target_hit = bar.high >= self._target_price if long else bar.low <= self._target_price
            reason = 'stop_signal' if stop_hit else 'target_signal' if target_hit else 'time_exit' if self._bars_held >= 60 else None
            if reason:
                signal = Signal(bar_time=bar.time, direction=SignalDirection.LONG if long else SignalDirection.SHORT,
                    action=SignalAction.CLOSE_LONG if long else SignalAction.CLOSE_SHORT,
                    qty=max(1, position_qty), reason=f'{STRATEGY_TYPE}_{reason}', session=session)
            elif completed:
                # Trail after 1R progress, based on completed close; never loosen.
                risk = 1.5 * self._entry_atr
                if long and bar.close - self._entry_price >= risk:
                    self._stop_price = max(self._stop_price, bar.close - risk)
                elif not long and self._entry_price - bar.close >= risk:
                    self._stop_price = min(self._stop_price, bar.close + risk)
        elif completed:
            signal = self._check_entry(completed, session)
        if signal:
            self.signals.append(signal)
        return signal

    def _blocked(self, reason):
        self.filter_counts[reason] += 1
        return None

    def _check_entry(self, bar, session):
        if self._cooldown_until and bar.time < self._cooldown_until:
            return self._blocked('cooldown')
        if self._session_attempts >= 3:
            return self._blocked('session_signal_cap')
        age = (bar.time - self._last_tx_time).total_seconds() if self._last_tx_time else math.inf
        if not 0 <= age <= 60:
            return self._blocked('direction_data_stale')
        minute = bar.time.hour * 60 + bar.time.minute
        allowed = 555 <= minute < 780 if session == SessionType.DAY else minute >= 930 or minute < 225
        if not allowed:
            return self._blocked('entry_time_window')
        snapshot = self._entry_snapshot
        if len(self._entry_bars) < 21 or not snapshot or not self._trend_snapshot:
            return self._blocked('warmup')
        er = efficiency_ratio(self._trend_bars)
        if er is None or er < .3 or self._current_direction == SignalDirection.NEUTRAL:
            return self._blocked('range_regime')
        atr, ma = snapshot['atr14'], snapshot['ema20']
        if not all(math.isfinite(v) and v > 0 for v in (atr, ma)):
            return self._blocked('invalid_atr')
        # Bound one-bar shock and stop/cost ratio, using the SAME run cost model.
        if bar.high - bar.low > 2.5 * atr or atr / bar.close > .006:
            return self._blocked('volatility_shock')
        cost = self.cost_model.total_estimated_cost(1, session, self.product, bar.close)
        if 1.5 * atr * self.product.point_value < 4 * cost:
            return self._blocked('cost_too_large')
        if abs(bar.close - ma) > 1.5 * atr:
            return self._blocked('chase_limit')
        prior = self._entry_bars[-2]
        prior_snapshot = _build_indicator_snapshot(self._entry_bars[:-1])
        average_volume = sum(b.volume for b in self._entry_bars[-21:-1]) / 20
        if bar.volume <= 0 or bar.volume < .7 * average_volume:
            return self._blocked('low_volume')
        long = self._current_direction == SignalDirection.LONG
        if long:
            triggered = prior.low <= prior_snapshot['ema20'] + .25 * atr and bar.close > prior.high and bar.close > ma
        else:
            triggered = prior.high >= prior_snapshot['ema20'] - .25 * atr and bar.close < prior.low and bar.close < ma
        if not triggered:
            return self._blocked('no_pullback_trigger')
        self._pending_atr = atr
        self._session_attempts += 1
        return Signal(bar_time=bar.time, direction=self._current_direction,
            action=SignalAction.BUY if long else SignalAction.SELL, entry_price=bar.close,
            qty=1, reason=f'{STRATEGY_TYPE}_entry er={er:.3f} atr={atr:.2f}', session=session)

    def get_effective_stop_distances(self, bar, session, profile=None):
        return SimpleNamespace(initial_stop=1.5 * (self._pending_atr or self.current_atr))

    def set_position_info(self, entry_price, side):
        self._entry_price, self._entry_side = entry_price, side
        self._entry_atr = max(self._pending_atr or self.current_atr, 1.0)
        direction = 1 if side == OrderSide.BUY else -1
        self._stop_price = entry_price - direction * 1.5 * self._entry_atr
        self._target_price = entry_price + direction * 2.25 * self._entry_atr
        self._pending_atr = None
        self._bars_held = 0

    def clear_position_info(self):
        if self._entry_price is not None and self._last_entry_time:
            self._cooldown_until = self._last_entry_time + timedelta(minutes=15)
        self._entry_price = self._entry_side = self._stop_price = self._target_price = None
        self._entry_atr = self._pending_atr = None
        self._bars_held = 0

    def reset_session(self):
        self._tx_aggregator.reset()
        self._tmf_aggregator.reset()
        self._session_attempts = 0

    def reset(self):
        self.__init__(self.config, self.cost_model, self.product)
