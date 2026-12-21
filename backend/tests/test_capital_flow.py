from datetime import datetime, timedelta
import json
from capital_flow import CapitalFlowService, window_delta, sector_summary, instrument
from opportunity_tracking import TZ


def test_heatmap_uses_same_day_preauction_archive_only_for_affected_group(tmp_path):
    from flow_review import archive_frame

    day = '2026-10-16'
    start = day + 'T13:24:12+08:00'
    close = day + 'T13:34:12+08:00'
    early = {'as_of': start, 'source_cutoffs': {'TSE': start, 'OTC': start},
             'windows': {'5': {'items': [{'instrument_type': 'stock', 'amount': 10}]}}}
    late = {'as_of': close, 'windows': {'5': {'items': [{'instrument_type': 'etf', 'amount': 10}],
            'market_windows': {'OTC': {'reason_counts': {'trial': 40}}}}}}
    archive_frame(tmp_path, day, '1324.json', early)
    archive_frame(tmp_path, day, '1334.json', late)
    service = CapitalFlowService(tmp_path)

    assert service.snapshot(day)['as_of'] == close
    assert service.snapshot(day, close, heatmap_window='5', heatmap_group='stocks')['as_of'] == close
    assert service.snapshot(day, heatmap_window='5', heatmap_group='indices')['as_of'] == close
    result = service.snapshot(day, heatmap_window='5', heatmap_group='stocks')
    assert result['as_of'] == start and result['stale']
    assert result['heatmap_fallback'] == {'reason': 'closing_auction', 'latest_as_of': close}


def snapshots(stamp, amount=100):
    return {market:{'market':market,'date':str(stamp.date()),'time':stamp.strftime('%H%M%S'),'data':[
        {'ticker':ticker,'symbol':ticker.split('.')[0],'name':'一般股票','type':'EQUITY','sector':'電子',
         'price':10,'trade_value':amount}]} for market,ticker in [('TSE','2330.TW'),('OTC','6488.TWO')]}


def test_capture_survives_skipped_analysis_and_restart(tmp_path):
    service=CapitalFlowService(tmp_path);start=datetime(2026,10,16,9,tzinfo=TZ)
    for minute in range(6):
        stamp=start+timedelta(minutes=minute)
        captured=service.capture(snapshots(stamp,100+minute*100),stamp)
    assert not service.latest
    restored=CapitalFlowService(tmp_path)
    result=restored.ingest({},stamp,captured=captured)
    assert result['windows']['5']['valid']==2
    assert result['windows']['5']['items'][0]['amount']==500
    # Later raw samples cannot leak into an earlier analysis cutoff.
    earlier=restored.ingest(snapshots(start+timedelta(minutes=1),200),start+timedelta(minutes=1))
    assert earlier['windows']['5']['valid']==0


def test_deltas_archive_identity_restart_and_cutoff(tmp_path):
    service=CapitalFlowService(tmp_path);start=datetime(2026,10,16,9,tzinfo=TZ)
    service.ingest(snapshots(start),start)
    end=start+timedelta(minutes=1)
    result=service.ingest(snapshots(end,400),end)
    assert result['windows']['1']['valid']==2
    assert sum(r['amount'] for r in result['windows']['1']['items'])==600
    assert sum(r['amount'] for r in result['windows']['1']['sectors'])==600
    assert result['windows']['5']['status']=='warming_up'
    service.ingest(snapshots(end,999),end) # Same source snapshot cannot change archived evidence.
    assert service.latest['windows']['1']['items'][0]['amount']==300
    restored=CapitalFlowService(tmp_path)
    result=restored.ingest(snapshots(end+timedelta(minutes=1),700),end+timedelta(minutes=1))
    assert result['windows']['1']['sectors'][0]['share_change_pp']==0
    assert restored.snapshot(str(start.date()),start)['as_of']==start.isoformat()
    nextday=start+timedelta(days=1)
    assert restored.ingest(snapshots(nextday,1),nextday)['windows']['1']['status']=='warming_up'


def test_corrections_missing_and_trial_do_not_become_zero(tmp_path):
    service=CapitalFlowService(tmp_path);start=datetime(2026,10,16,9,tzinfo=TZ)
    service.ingest(snapshots(start,400),start)
    end=start+timedelta(minutes=1)
    result=service.ingest(snapshots(end,300),end)
    assert result['windows']['1']['items']==[]
    frame=service._frames['TSE'][-1]
    del frame['rows']['2330.TW']['trade_value']
    assert window_delta(service._frames['TSE'],1)['items']==[]
    assert instrument({'symbol':'1234','sector':'未分類'})=='stock'
    assert instrument({'symbol':'0050','sector':'電子'})=='etf'
    assert instrument({'symbol':'2883','name':'凱基金'})=='stock'
    assert instrument({'symbol':'00908','name':'富邦入息REIT','is_etf':True})=='etf'
    assert instrument({'symbol':'01001T','name':'受益證券'})=='reit'
    assert instrument({'symbol':'2883B','name':'凱基金乙特'})=='other'
    assert instrument({'symbol':'1234','securityType':'18'})=='fund'
    assert instrument({'symbol':'1234','securityType':'04'})=='other'


def test_sector_change_requires_identical_members_and_shows_concentration():
    a={'ticker':'a','instrument_type':'stock','sector':'電子','amount':80}
    b={**a,'ticker':'b','amount':20}
    result=sector_summary([a,b],[a])
    assert result[0]['share_change_pp'] is None
    assert result[0]['top1_pct']==80 and result[0]['top3_pct']==100


def test_historical_baselines_need_five_completed_dates(tmp_path):
    service=CapitalFlowService(tmp_path);start=datetime(2026,10,5,9,tzinfo=TZ)
    for day in range(6):
        stamp=start+timedelta(days=day)
        service.ingest(snapshots(stamp,100),stamp)
        result=service.ingest(snapshots(stamp+timedelta(minutes=1),200),stamp+timedelta(minutes=1))
    history=result['windows']['1']['items'][0]['same_time_history']
    assert history['sample_count']==5 and history['ratio']==1


def test_baseline_reads_each_neighbor_once_when_history_exceeds_cache(tmp_path, monkeypatch):
    from collections import Counter
    import flow_baseline

    start = datetime(2026, 10, 1, 10, tzinfo=TZ)
    reads = Counter()
    original = flow_baseline.archive_read

    def counted(path):
        reads[path] += 1
        return original(path)

    def frame(stamp):
        windows = {}
        for length in ('1', '5', '15'):
            windows[length] = {
                'market_windows': {market: {'end': stamp.isoformat(), 'actual_seconds': int(length)*60,
                                            'status': 'available'} for market in ('TSE', 'OTC')},
                'items': [{'market': market, 'ticker': market, 'amount': 500,
                           'sector': 'A', 'instrument_type': 'stock'} for market in ('TSE', 'OTC')],
            }
        return {'date': str(stamp.date()), 'as_of': stamp.isoformat(), 'windows': windows}

    for offset in range(15):
        day = start + timedelta(days=offset)
        folder = tmp_path / 'capital_flow' / str(day.date())
        folder.mkdir(parents=True)
        for minute in range(-1, 4):
            stamp = day + timedelta(minutes=minute)
            (folder / f'{stamp:%H%M}.json').write_text(json.dumps(frame(stamp)), encoding='utf-8')
    monkeypatch.setattr(flow_baseline, 'archive_read', counted)
    result = frame(start + timedelta(days=16))
    flow_baseline.SourceTimeBaselines(tmp_path).enrich(result)
    assert len(reads) == 75 and max(reads.values()) == 1
    for window in result['windows'].values():
        for row in window['items']:
            assert row['same_time_history']['sample_count'] == 15
            assert row['same_time_history']['ratio'] == 1


def test_missing_snapshot_interval_and_future_time_fail_closed(tmp_path):
    service=CapitalFlowService(tmp_path);start=datetime(2026,10,16,9,tzinfo=TZ)
    service.ingest(snapshots(start),start)
    end=start+timedelta(minutes=5)
    result=service.ingest(snapshots(end,500),end)
    assert result['windows']['5']['market_windows']['TSE']['status']=='gap'
    result=service.ingest(snapshots(end+timedelta(minutes=2)),end)
    assert result['source_errors']==['TSE','OTC']
    assert result['source_rejections']['OTC']=={'reason':'future_snapshot','source_minus_local_seconds':120}
    assert result['windows']['5']['status']=='unavailable'
    assert result['windows']['5']['reason_code']=='source_unavailable'


def test_one_market_failure_preserves_healthy_market(tmp_path):
    service=CapitalFlowService(tmp_path);start=datetime(2026,10,16,9,tzinfo=TZ)
    service.ingest(snapshots(start),start)
    end=start+timedelta(minutes=1)
    values=snapshots(end,400);values['OTC']=None
    result=service.ingest(values,end)
    assert result['source_errors']==['OTC']
    assert result['source_rejections']=={'OTC':{'reason':'missing_snapshot'}}
    assert result['windows']['1']['status']=='partial'
    assert [r['ticker'] for r in result['windows']['1']['items']]==['2330.TW']
    assert result['windows']['1']['cross_market_aligned'] is False


def test_daily_review_excludes_future_and_nonstock_sectors(tmp_path):
    service=CapitalFlowService(tmp_path);start=datetime(2026,10,16,9,tzinfo=TZ)
    for minute in range(7):
        stamp=start+timedelta(minutes=minute)
        data=snapshots(stamp,100+minute*100)
        data['TSE']['data'].append({**data['TSE']['data'][0],'ticker':'0050.TW','symbol':'0050','trade_value':1000000})
        service.ingest(data,stamp)
    review=service.daily_review('2026-10-16',start+timedelta(minutes=5))
    assert review['sample_count']==6
    assert review['as_of']=='2026-10-16T09:05:00+08:00'
    assert {r['instrument_type'] for r in review['sectors']}=={'stock'}
    assert len(review['leaders'])==2
    assert service.daily_review('2026-10-15',start)['status']=='unavailable'
    service.ingest(snapshots(start),start+timedelta(minutes=7))
    fallback=service.daily_review('2026-10-16',start+timedelta(minutes=7))
    assert fallback['as_of']=='2026-10-16T09:06:00+08:00'
    assert fallback['latest_collection_at']=='2026-10-16T09:07:00+08:00'
    assert fallback['closing_status']=='not_yet_verified'


def test_valid_stock_history_survives_unrelated_trial_but_rejects_different_duration(tmp_path):
    service=CapitalFlowService(tmp_path);start=datetime(2026,10,5,9,tzinfo=TZ)
    for day in range(6):
        stamp=start+timedelta(days=day)
        for seconds in (0,60):
            at=stamp+timedelta(seconds=seconds);data=snapshots(at,100+seconds)
            data['TSE']['data'].append({**data['TSE']['data'][0],'ticker':'1234.TW','symbol':'1234','is_trial':True})
            result=service.ingest(data,at)
    history=result['windows']['1']['items'][0]['same_time_history']
    assert history['sample_count']==5 and history['ratio']==1
    at=start+timedelta(days=6)
    service.ingest(snapshots(at),at)
    result=service.ingest(snapshots(at+timedelta(seconds=75),300),at+timedelta(seconds=75))
    assert result['windows']['1']['items'][0]['same_time_history']['sample_count']==0


def test_source_time_matches_delayed_collection_once_per_day_and_market_relative(tmp_path):
    service=CapitalFlowService(tmp_path);start=datetime(2026,10,5,9,tzinfo=TZ)
    for day in range(5):
        stamp=start+timedelta(days=day)
        service.ingest(snapshots(stamp,100),stamp+timedelta(seconds=70))
        end=stamp+timedelta(minutes=1)
        service.ingest(snapshots(end,200),end+timedelta(seconds=70))
        service.ingest(snapshots(end,200),end+timedelta(seconds=130))
    today=start+timedelta(days=7)
    # Production baseline reads must work after raw historical files are packed.
    from flow_archive_maintenance import maintain
    assert maintain(tmp_path,apply=True,today=today.date(),max_seconds=30)['status']=='ok'
    service=CapitalFlowService(tmp_path)
    service.ingest(snapshots(today,100),today)
    result=service.ingest(snapshots(today+timedelta(minutes=1),400),today+timedelta(minutes=1))
    h=result['windows']['1']['items'][0]['same_time_history']
    assert h['sample_count']==5 and h['ratio']==3 and h['excess_amount']==200
    assert h['relative_market_ratio']==1 # Whole market growing is not a share gain.
    assert h['relative_coverage_min_pct']==100 and h['excluded_days']=={}


def test_zero_baseline_and_bad_history_are_explicit(tmp_path):
    service=CapitalFlowService(tmp_path);start=datetime(2026,10,5,9,tzinfo=TZ)
    for day in range(6):
        stamp=start+timedelta(days=day)
        service.ingest(snapshots(stamp,100),stamp)
        result=service.ingest(snapshots(stamp+timedelta(minutes=1),100),stamp+timedelta(minutes=1))
    h=result['windows']['1']['items'][0]['same_time_history']
    assert h['status']=='zero_baseline' and h['ratio'] is None and h['excess_amount']==0
    path=tmp_path/'capital_flow/2026-10-05/0901.json'
    path.write_text('{broken',encoding='utf-8')
    at=start+timedelta(days=7)
    service.ingest(snapshots(at,100),at)
    result=service.ingest(snapshots(at+timedelta(seconds=80),200),at+timedelta(seconds=80))
    h=result['windows']['1']['items'][0]['same_time_history']
    assert h['sample_count']==0 and h['ratio'] is None
    assert sum(h['excluded_days'].values())==6
    assert h['excluded_days'].get('duration_mismatch',0)>0
