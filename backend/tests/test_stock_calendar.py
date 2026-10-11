import json
import pytest

from tw_trading_calendar import StockCalendar, DATA_DIR, CalendarUnavailable, MarketClosed, parse_annual
from scripts.update_stock_calendar import save_calendar


@pytest.fixture
def calendar(tmp_path):
    return StockCalendar(DATA_DIR, tmp_path / 'overrides.json')


@pytest.mark.parametrize('day', ['2026-10-09', '2026-10-10', '2026-02-12', '2026-02-13', '2026-02-20', '2026-09-28'])
def test_official_closed_sessions(calendar, day):
    assert calendar.session(day)['status'] == 'closed'
    with pytest.raises(MarketClosed): calendar.require_open(day)


@pytest.mark.parametrize('day', ['2026-01-02', '2026-02-11', '2026-02-23', '2026-10-12'])
def test_informational_open_entries_are_not_holidays(calendar, day):
    assert calendar.require_open(day)['status'] == 'open'


def test_previous_and_missing_session_sequence(calendar):
    assert calendar.previous_or_same('2026-10-11') == '2026-10-08'
    assert calendar.sessions_after('2026-10-08', '2026-10-13') == ['2026-10-12', '2026-10-13']
    assert calendar.previous_or_same('2026-02-22') == '2026-02-11'


def test_unknown_year_and_corrupt_data_never_assume_open(calendar, tmp_path):
    assert calendar.session('2027-01-04')['status'] == 'unknown'
    with pytest.raises(CalendarUnavailable): calendar.require_open('2027-01-04')
    with pytest.raises(CalendarUnavailable): calendar.previous_or_same('2026-01-01')
    assert StockCalendar(tmp_path, tmp_path/'none').session('2026-10-12')['status'] == 'unknown'


def test_official_override_and_invalid_override(calendar):
    calendar.overrides.write_text(json.dumps({'2026-10-12': {'status':'closed','reason':'測試臨時公告', 'source':'https://www.twse.com.tw/test'}}))
    assert calendar.session('2026-10-12')['basis'] == 'official_override'
    assert calendar.previous_or_same('2026-10-12') == '2026-10-08'
    calendar.overrides.write_text('{broken')
    assert calendar.session('2026-10-12')['status'] == 'unknown'


def test_wrong_year_refresh_cannot_replace_existing_data(tmp_path):
    raw = (DATA_DIR/'twse_2026.json').read_bytes()
    path = tmp_path/'twse_2027.json'; path.write_text('original')
    with pytest.raises(CalendarUnavailable): save_calendar(raw, 2027, tmp_path, 'https://www.twse.com.tw/test')
    assert path.read_text() == 'original'
    data = json.loads(raw); data['data'].append(data['data'][0])
    with pytest.raises(CalendarUnavailable): parse_annual(data, 2026)
