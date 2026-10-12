"""Mutually exclusive trend/range proposals sent to ONE replay account/broker."""
from collections import Counter
from paper_trading.range_rejection_strategy import RangeRejectionStrategyEngine
from paper_trading.regime_pullback_strategy import RegimePullbackStrategyEngine

STRATEGY_TYPE = 'tmf_shared_regime_pool_v1'
RULES = {'priority':'trend_then_range', 'capital_mode':'single_replay_account',
         'simultaneous_positions':1, 'pyramiding':False, 'risk_engine':'shared',
         'components':['tmf_regime_pullback_v1','tmf_range_rejection_v1']}


class SharedRegimePoolStrategyEngine:
    def __init__(self, config, cost_model, product):
        self.trend=RegimePullbackStrategyEngine(config,cost_model,product)
        self.range=RangeRejectionStrategyEngine(config,cost_model,product)
        self.owner=None
        self.signals=[]

    @property
    def filter_counts(self):
        return Counter({f'trend:{k}':v for k,v in self.trend.filter_counts.items()}) + Counter({f'range:{k}':v for k,v in self.range.filter_counts.items()})

    @property
    def current_direction(self): return (self.owner or self.trend).current_direction

    @property
    def current_atr(self): return (self.owner or self.trend).current_atr

    def update_tx_bar(self, bar):
        self.trend.update_tx_bar(bar); self.range.update_tx_bar(bar)

    def update_tmf_bar(self, bar, session, **position):
        if position.get('has_position'):
            if self.owner is None: raise ValueError('Shared pool position has no strategy owner')
            other=self.range if self.owner is self.trend else self.trend
            other.warmup_tmf_bar(bar,session)
            signal=self.owner.update_tmf_bar(bar,session,**position)
        else:
            signal=self.trend.update_tmf_bar(bar,session,**position)
            if signal:
                self.owner=self.trend
                self.range.warmup_tmf_bar(bar,session)
            else:
                signal=self.range.update_tmf_bar(bar,session,**position)
                if signal: self.owner=self.range
        if signal: self.signals.append(signal)
        return signal

    def get_effective_stop_distances(self, bar, session, profile):
        return self.owner.get_effective_stop_distances(bar,session,profile)

    def set_position_info(self, entry_price, side):
        self.owner.set_position_info(entry_price,side)

    def clear_position_info(self):
        if self.owner: self.owner.clear_position_info()
        self.owner=None

    def reset_session(self):
        self.trend.reset_session(); self.range.reset_session()
