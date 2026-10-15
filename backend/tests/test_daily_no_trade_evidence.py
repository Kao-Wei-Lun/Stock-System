import copy
from collections import Counter
import pytest
from daily_data_quality import verified_no_trade_tickers
from scripts.ai_daily_report_tw import _data_status_warning_reasons, _data_quality_flags_for_ai


def archive():
    return dict(market='TSE', snapshot_date='2026-10-15', payload_json={
        'market':'TSE', 'date':'2026-10-15', 'time':'140000', 'summary':{'count':2}, 'data':[
            {'ticker':'2330.TW','market':'TSE','price':100,'volume':100,'trade_value':10000},
            {'ticker':'1516.TW','market':'TSE','price':None,'open':None,'high':None,'low':None,
             'volume':0,'trade_value':0,'quote_timestamp':None}]})


def test_only_explicit_dated_close_snapshot_proves_no_trade():
    a = archive()
    assert verified_no_trade_tickers([a], '2026-10-15') == {'1516.TW'}
    for field, value in [('date','2026-10-14'), ('time','100000'), ('market','OTC')]:
        bad = copy.deepcopy(a); bad['payload_json'][field] = value
        assert not verified_no_trade_tickers([bad], '2026-10-15')
    for field,value in [('volume',None),('volume',1),('trade_value',None),('price',20),
                        ('quote_timestamp','2026-10-14T05:30:00Z')]:
        bad=copy.deepcopy(a);bad['payload_json']['data'][1][field]=value
        assert not verified_no_trade_tickers([bad], '2026-10-15')
    bad=copy.deepcopy(a);bad['payload_json']['data'][0]['price']=None
    assert not verified_no_trade_tickers([bad], '2026-10-15')


def test_ready_report_does_not_repeat_global_history_queue_warning():
    dated={'target_date':'2026-10-15','coverage_basis':'validated_target_date',
           'report_ready_coverage_pct':100, 'latest_coverage_pct':98.5}
    statuses=Counter(running=2, failed=100, empty=300)
    assert _data_status_warning_reasons(cov_pct=90, universe_count=2956,
        newest_latest='2026-10-15', expected_latest_date='2026-10-15',
        status_counts=statuses, analysis_coverage=dated) == []
    flags=_data_quality_flags_for_ai(coverage={'coverage_pct':90,'report_date_coverage':dated},
        status_counts=statuses, taifex=None)
    assert len(flags)==1 and flags[0]['level']=='info'
    assert '歷史維護' in flags[0]['label']


@pytest.mark.anyio
async def test_no_trade_is_explained_without_inserting_a_daily_bar():
    from repositories.market_data import MarketDataMixin
    class Repo(MarketDataMixin):
        async def list_tw_equity_universe(self, **kwargs):
            return [{'ticker':'2330.TW','symbol':'2330'},{'ticker':'1516.TW','symbol':'1516'}]
        async def get_latest_ohlcv_many(self, *args):
            return {'2330.TW':{'date':'2026-10-15'},'1516.TW':{'date':'2026-10-14'}}
        async def get_ohlcv_on_date_many(self,*args):
            return {'2330.TW':dict(date='2026-10-15',source='fubon_neo',open=100,high=101,low=99,close=100,volume=100)}
        async def _fetchall(self,*args): return [archive()]
    result=await Repo().get_tw_analysis_kline_coverage(target_date='2026-10-15')
    assert result['latest_coverage_pct']==50
    assert result['report_ready_coverage_pct']==100
    assert result['latest_covered_count']==1
    assert result['verified_no_trade_tickers']==['1516.TW']
    assert result['unresolved_tickers']==[]
