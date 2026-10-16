from datetime import datetime, timedelta
from types import SimpleNamespace
import pytest
from opportunity_tracking import TZ, evaluate_intraday_plan
from opportunity_queue import select_plans
from test_opportunity_tracking import plan, bars


def test_missing_interval_is_unknown_unless_continuous_source_proves_no_trade():
    rows=bars(); rows.pop(1)
    now=datetime(2026,10,5,9,4,tzinfo=TZ)
    p=plan()
    broken=evaluate_intraday_plan(p,rows,now)
    assert broken['quality']=='gap' and broken['minute_coverage']['missing_minutes']==1
    proof={'start':'2026-10-05T09:01:00+08:00','end':'2026-10-05T09:02:00+08:00',
           'observed_at':now.isoformat(),'status':'verified_no_trade','continuous':True,
           'volume_start':100,'volume_end':100,'source':'test_continuous_stream'}
    result=evaluate_intraday_plan(p,rows,now,no_trade=[proof])
    assert result['quality']=='current' and result['minute_coverage']['verified_no_trade_minutes']==1
    proof['volume_end']=101
    assert evaluate_intraday_plan(p,rows,now,no_trade=[proof])['quality']=='gap'
    proof['volume_end']=100;proof['observed_at']=(now+timedelta(minutes=1)).isoformat()
    assert evaluate_intraday_plan(p,rows,now,no_trade=[proof])['quality']=='gap'


def test_blocked_old_events_do_not_starve_new_candidates_and_waiters_rotate():
    now=datetime(2026,10,5,10,tzinfo=TZ)
    old=[{**plan(),'ticker':f'{i}.TW','plan_id':str(i)} for i in range(20)]
    new=[{**plan(),'ticker':f'N{i}.TW','plan_id':f'n{i}','created_at':'2026-10-05T09:15:00+08:00'} for i in range(30)]
    states=[{'plan_id':p['plan_id'],'execution_status':'triggered','quality':'gap','last_evaluated_at':now.isoformat()} for p in old]
    selected,_=select_plans(old,new,states,now,lambda *_: ['2026-10-05'])
    assert len(selected)==20 and all(p['ticker'].startswith('N') for p in selected)
    states += [{**p,'quality':'current','execution_status':'pending_trigger','last_evaluated_at':now.isoformat()} for p in selected]
    next_round,_=select_plans(old,new,states,now+timedelta(minutes=1),lambda *_:['2026-10-05'])
    assert {p['plan_id'] for p in new[20:]} <= {p['plan_id'] for p in next_round} | {p['plan_id'] for p in selected}
    assert len({p['ticker'] for p in next_round})==20


@pytest.mark.anyio
async def test_scheduler_exposes_callback_failure_even_when_loop_survives():
    from scheduler import BackgroundScheduler
    from unittest.mock import AsyncMock
    scheduler=BackgroundScheduler(SimpleNamespace(fubon_maintenance_restart_enabled=False),SimpleNamespace())
    callback=AsyncMock(side_effect=ValueError('private detail'))
    run=scheduler._job_callback('flow-test',callback)
    with pytest.raises(ValueError):await run()
    job=scheduler.health_summary()['jobs']['flow-test']
    assert job['consecutive_failures']==1 and job['last_attempt_at'] and job['last_error']=='ValueError'
    callback.side_effect=None;callback.return_value=0
    await run()
    assert scheduler.health_summary()['jobs']['flow-test']['consecutive_failures']==0
