import json
from datetime import date
from flow_review import FlowReview,archive_frame


def write(folder,name,value):
    from opportunity_queue import save_json
    save_json(folder/'capital_flow'/'2026-10-20'/name,value)


def test_legacy_only_reconstructed_and_no_future_frame(tmp_path):
    frame={'as_of':'2026-10-20T09:15:00+08:00','source_cutoffs':{'TSE':'2026-10-20T09:14:59+08:00'},'windows':{'5':{'items':[]}}}
    write(tmp_path,'0915.json',frame);service=FlowReview(tmp_path)
    assert service.timeline('2026-10-20')['items']==[]
    assert len(service.timeline('2026-10-20','research_reconstructed')['items'])==1
    assert not service.snapshot('2026-10-20','2026-10-20T09:16:00+08:00','as_observed')['review_valid']
    assert service.snapshot('2026-10-20','2026-10-20T09:16:00+08:00','research_reconstructed')['review_valid']
    assert not service.snapshot('2026-10-20','2026-10-20T09:14:00+08:00','research_reconstructed')['review_valid']


def test_archive_does_not_rewrite_original_and_calendar_not_last_file_date(tmp_path):
    value={'as_of':'2026-10-20T09:15:00+08:00','source_cutoffs':{}}
    archive_frame(tmp_path,'2026-10-20','0915.json',value)
    path=tmp_path/'capital_flow'/'2026-10-20'/'0915.json';before=path.read_bytes()
    archive_frame(tmp_path,'2026-10-20','0915.json',{**value,'wrong':True})
    assert path.read_bytes()==before
    values=FlowReview(tmp_path).calendar(date(2026,10,20),date(2026,10,21))
    assert values['items'][0]['archive_exists'] and not values['items'][1]['archive_exists']


def test_review_api_requires_timezone_and_never_calls_live(client,monkeypatch,tmp_path):
    from routers import alerts
    monkeypatch.setattr(alerts.capital_flow_service,'folder',tmp_path)
    r=client.get('/api/capital-flow?mode=review&report_date=2026-10-20&cutoff=2026-10-20T13:00:00')
    assert r.status_code==400
    r=client.get('/api/capital-flow?mode=review&report_date=2026-10-20&cutoff=2026-10-20T13:00:00%2B08:00')
    assert r.status_code==200 and r.json()['reason']=='no_observed_archive'


def test_daily_query_accepts_browser_string_days(client,monkeypatch,tmp_path):
    from routers import alerts
    import afterhours_review
    monkeypatch.setattr(alerts.capital_flow_service,'folder',tmp_path)
    monkeypatch.setattr(afterhours_review,'daily_review',lambda *args,**kw:{'days':kw['days']})
    params={'report_date':'2026-10-20','cutoff':'2026-10-20T13:25:00+08:00','basis':'research_reconstructed'}
    for days in ('3','5'):
        r=client.get('/api/capital-flow/daily',params={**params,'days':days})
        assert r.status_code==200 and r.json()['days']==int(days)
    assert client.get('/api/capital-flow/daily',params={**params,'days':'4'}).status_code==422


def test_frame_cache_rechecks_cutoff_and_publication(tmp_path):
    from flow_review import _read_frame
    frame={'as_of':'2026-10-20T09:15:00+08:00','source_cutoffs':{'TSE':'2026-10-20T09:15:00+08:00'},'available_at':'2026-10-20T09:16:00+08:00','availability_status':'known'}
    write(tmp_path,'0915.json',frame);service=FlowReview(tmp_path)
    index=tmp_path/'flow_review_index'/'2026-10-20.json';index.parent.mkdir()
    index.write_text(json.dumps({'points':{'0915.json':{'cutoff':frame['available_at']}}}),encoding='utf-8')
    assert service.snapshot('2026-10-20','2026-10-20T09:17:00+08:00','as_observed')['review_valid']
    assert not service.snapshot('2026-10-20','2026-10-20T09:15:00+08:00','as_observed')['review_valid']
    write(tmp_path,'0915.json',{**frame,'available_at':'2026-10-20T09:18:00+08:00'})
    assert not service.snapshot('2026-10-20','2026-10-20T09:17:00+08:00','as_observed')['review_valid']
    assert _read_frame.cache_info().maxsize==5
