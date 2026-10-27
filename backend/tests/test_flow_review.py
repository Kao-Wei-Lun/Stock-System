import json
from datetime import date
from flow_review import FlowReview,archive_frame


def write(folder,name,value):
    p=folder/'capital_flow'/'2026-10-20'/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(value),encoding='utf-8')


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
