from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from flow_pressure_review import record_pressure, review_pressure
from test_flow_stream import START, message, stream


def test_legacy_waiting_rows_are_not_usable_pressure(tmp_path):
    from opportunity_queue import save_json
    from flow_pressure_review import VERSION
    path = tmp_path / 'flow_stream' / 'pressure' / str(START.date()) / '0900.json'
    save_json(path, {'version': VERSION, 'status': 'available', 'as_of': START.isoformat(),
                     'items': [{'ticker': '2330.TW', 'status': 'awaiting_subscription', 'windows': {}}]})
    result = review_pressure(tmp_path, START, 'as_observed')
    assert result['status'] == 'unavailable'
    assert result['pressure_available'] == {'1': 0, '5': 0}
    assert result['items'][0]['ticker'] == '2330.TW'


def test_reconstruction_never_crosses_cutoff_or_subscription_segment(tmp_path):
    service = stream(tmp_path)
    for second in (0,60,120,240,300,301):
        at = START + timedelta(seconds=second)
        service.process(message(second,'aggregates'),at)
    service._archive(service.pending)
    at = START + timedelta(seconds=300)
    archived = review_pressure(tmp_path,at,'research_reconstructed')
    assert archived['status']=='available'
    expected = review_pressure(tmp_path,at,'as_observed')
    assert expected['status']=='unavailable'
    row = archived['items'][0]
    assert row['windows']['1']['end']==at.isoformat()
    assert row['windows']['5']['pressure']['status']=='available'
    assert row['windows']['5']['pressure']['basis']=='來源內外盤量'

    reconnect = message(302,'aggregates')
    reconnect['stream_session'] = 'epoch2'
    later = START + timedelta(seconds=302)
    service.pending.clear()
    service.process(reconnect,later)
    service._archive(service.pending)
    after = review_pressure(tmp_path,later,'research_reconstructed')
    assert after['items'][0]['windows']['5']['reason_code']=='warming_up'


def test_as_observed_preserves_its_actual_timestamp_and_excludes_later_frame(tmp_path):
    service = stream(tmp_path)
    for second in (0,60):
        at = START + timedelta(seconds=second)
        service.process(message(second,'aggregates'),at)
    with patch('flow_storage.check_storage'):
        record_pressure(tmp_path,service.view(at))
    assert review_pressure(tmp_path,at-timedelta(seconds=1),'as_observed')['items']==[]
    later = at + timedelta(seconds=10)
    payload = review_pressure(tmp_path,later,'as_observed')
    assert payload['as_of']==at.isoformat() and payload['cutoff']==later.isoformat()
    assert 'segment' not in payload['items'][0]


def test_review_api_checks_cutoff_timezone_and_study_starts_waiting(client,monkeypatch,tmp_path):
    from routers import alerts
    monkeypatch.setattr(alerts,'stock_flow_stream',SimpleNamespace(folder=tmp_path))
    history='/api/capital-flow/pressure-review'
    assert client.get(history,params={'report_date':'2026-10-16','cutoff':'2026-10-16T09:15:00'}).status_code==400
    response=client.get(history,params={'report_date':'2026-10-16','cutoff':'2026-10-16T09:15:00+08:00'})
    assert response.status_code==200 and response.json()['status']=='unavailable'
    assert client.get('/api/capital-flow/pressure-research').json()['status']=='waiting'


def test_archived_speed_gap_disqualifies_windows_until_coverage_rebuilds(tmp_path):
    service=stream(tmp_path)
    for second in range(121):
        at=START+timedelta(seconds=second)
        service.process(message(second),at)
        if second==40:
            service.process(message(second,size=2),at)
    service._archive(service.pending)
    windows=review_pressure(tmp_path,at,'research_reconstructed')['items'][0]['windows']
    assert windows['1']['status']=='available'
    assert windows['5']['reason_code']=='stream_gap'
