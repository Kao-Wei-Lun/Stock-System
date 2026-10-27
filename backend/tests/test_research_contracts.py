from datetime import datetime
from stock_strategy_registry import registry,strategy
from research_clock import default_review,review_eligible,TZ


def test_rules_are_independent_copies_and_versioned():
    r=registry();assert len(r)==4 and all(v['research_only'] for v in r)
    original=strategy('heat_breakout_retest')['rules_hash']
    r[1]['common']['target_r']=999
    assert strategy('heat_breakout_retest')['common']['target_r']==2
    assert strategy('heat_breakout_retest')['rules_hash']==original


def test_holiday_uses_completed_trading_day_and_unknown_does_not_guess(monkeypatch):
    import research_clock as c
    monkeypatch.setattr(c.calendar,'session',lambda d:{'status':'closed'})
    monkeypatch.setattr(c.calendar,'previous_or_same',lambda d:'2026-10-22')
    assert default_review(datetime(2026,10,25,12,tzinfo=TZ))=={'mode':'review','date':'2026-10-22'}
    monkeypatch.setattr(c.calendar,'session',lambda d:{'status':'unknown'})
    assert default_review(datetime(2026,10,25,12,tzinfo=TZ))['date'] is None


def test_review_never_promotes_legacy_or_later_received_frames():
    frame={'as_of':'2026-10-20T09:15:00+08:00','source_cutoffs':{'TSE':'2026-10-20T09:14:00+08:00'}}
    cutoff='2026-10-20T09:16:00+08:00'
    assert not review_eligible(frame,cutoff,'as_observed')
    assert review_eligible(frame,cutoff,'research_reconstructed')
    frame.update(availability_status='known',available_at='2026-10-20T09:17:00+08:00')
    assert not review_eligible(frame,cutoff,'as_observed')
