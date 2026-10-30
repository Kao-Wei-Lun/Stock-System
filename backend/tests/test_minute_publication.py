from datetime import datetime
from unittest.mock import AsyncMock
import pytest
from stock_bar_time import TZ
from stock_minute_history import historical_availability
from stock_minute_repair import repair
from test_minute_repair_check import fixture


@pytest.mark.parametrize('day,hour,minute,reason',[
    ('2026-10-30',16,34,'source_not_final'),
    ('2026-10-30',16,35,'ready'),
    ('2026-10-29',9,0,'ready'),
    ('2026-11-02',18,0,'future_session'),
    ('2023-05-22',18,0,'before_source_start'),
])
def test_source_publication_boundaries(day,hour,minute,reason):
    value=historical_availability(day,now=datetime(2026,10,30,hour,minute,tzinfo=TZ),sessions=lambda d:{'status':'open'})
    assert value['reason_code']==reason
    assert value['ready']==(reason=='ready')


def test_closed_and_unknown_sessions_never_ready():
    for status,reason in [('closed','non_trading_date'),('unknown','calendar_unavailable')]:
        assert historical_availability('2026-10-29',now=datetime(2026,10,30,tzinfo=TZ),sessions=lambda d:{'status':status})['reason_code']==reason


@pytest.mark.anyio
async def test_same_day_preview_blocks_early_execution_without_io(tmp_path):
    s,_,_=fixture(tmp_path)
    now=datetime(2026,10,30,16,34,tzinfo=TZ)
    value=await repair(s,'2330.TW','2026-10-30',now=now)
    assert not value['can_execute'] and value['availability']['reason_code']=='source_not_final'
    with pytest.raises(ValueError,match='source_not_final'):
        await repair(s,'2330.TW','2026-10-30',now=now,dry_run=False)
    s.db.read_minute_observations.assert_not_awaited()
    s.provider.fetch_stock_historical_candles.assert_not_awaited()


@pytest.mark.anyio
async def test_same_day_after_publication_can_preview_and_prior_contract_rule_unchanged(tmp_path):
    from stock_minute_repair import validate
    s,_,_=fixture(tmp_path);now=datetime(2026,10,30,16,35,tzinfo=TZ)
    value=await repair(s,'2330.TW','2026-10-30',now=now)
    assert value['can_execute'] and value['availability']['ready']
    with pytest.raises(ValueError,match='completed_prior_session_required'):validate('2330.TW','2026-10-30',now)
    s.provider.fetch_stock_historical_candles.assert_not_awaited()
