"""Predeclared stock research rules. Scores are never win probabilities."""
from copy import deepcopy
from stock_minute_dataset import digest

VERSION='stock-setups-research-v1'
COMMON={'liquidity_median_twd':20000000,'daily_lookback':20,'atr_days':14,
        'confirmation_start':'09:15','last_entry':'13:20','exit_bar':'13:24',
        'max_extension_atr':0.5,'max_risk_atr':2,'target_r':2,
        'notional_twd':100000,'capital_twd':1000000,'max_positions':5,'max_participation':0.01,
        'min_closed_trades':100,'min_distinct_dates':60,'train_sessions':120,
        'validation_sessions':20,'test_sessions':20,'purge_sessions':10,'bootstrap_samples':1000,'seed':271027}
STRATEGIES={
    'baseline_opening_retest':{'label':'原版開盤區間回測對照','opening_minutes':15,'retest_tolerance_pct':0.2,'baseline':True},
    'heat_breakout_retest':{'label':'持續活躍與突破回測','history_days':5,'activity_ratio':2,'sector_up_pct':60,'sector_min_stocks':5,'retest_tolerance_pct':0.2},
    'trend_pullback_recovery':{'label':'趨勢量縮回檔再轉強','ma_fast':5,'ma_slow':20,'ma_slope_days':3},
    'sector_broadening':{'label':'族群擴散與開盤回測','sector_days':3,'sector_up_pct':60,'sector_min_stocks':5,'ma_extension_atr':1.5,'opening_minutes':15,'retest_tolerance_pct':0.2},
}


def registry():
    return [{'strategy_id':key,'strategy_version':VERSION,'research_only':True,'instrument_types':['stock'],
             'rules':deepcopy(value),'common':deepcopy(COMMON),'rules_hash':digest([VERSION,key,value,COMMON]),
             'status':'insufficient_evidence','notice':'固定規則研究觀察，不保證獲利；未通過前瞻與成本驗證。'} for key,value in STRATEGIES.items()]


def strategy(identity):
    result=next((r for r in registry() if r['strategy_id']==identity),None)
    if result is None:raise ValueError('unknown_strategy')
    return result
