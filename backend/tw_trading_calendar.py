"""Published Taiwan stock sessions. Unknown coverage must never mean open."""
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = Path(__file__).with_name('data') / 'trading_calendar'
OVERRIDES = ROOT / '.runtime' / 'tw-market-calendar-overrides.json'


class CalendarUnavailable(ValueError):
    pass


class MarketClosed(ValueError):
    pass


def _date(value):
    return date.fromisoformat(str(value))


def official_url(value):
    url = urlparse(str(value))
    return url.scheme == 'https' and url.hostname in {'www.twse.com.tw', 'wwwc.twse.com.tw', 'www.tpex.org.tw'}


def parse_annual(payload, year):
    """The endpoint can silently return the current year for other requests."""
    if (str(payload.get('stat')).upper() != 'OK' or payload.get('queryYear') != year
            or str(year - 1911) not in str(payload.get('title', ''))):
        raise CalendarUnavailable('官方日曆回傳年份不符，拒絕覆寫')
    rows = payload.get('data') or []
    if len(rows) < 10:
        raise CalendarUnavailable('年度日曆資料不完整')
    result = {}
    for row in rows:
        if not isinstance(row, list) or len(row) != 3:
            raise CalendarUnavailable('年度日曆格式無法辨識')
        day, name, note = row
        if _date(day).year != year or day in result:
            raise CalendarUnavailable('年度日曆日期不符或重複')
        # Opening/last-trading entries are informational OPEN days, not holidays.
        if '開始交易日' in name or '最後交易日' in name:
            status = 'open'
        elif '市場無交易' in name or '放假' in note or '補假' in note:
            status = 'closed'
        else:
            raise CalendarUnavailable(f'未辨識的日曆項目：{day}')
        result[day] = {'status': status, 'reason': name}
    return result


class StockCalendar:
    def __init__(self, data_dir=DATA_DIR, overrides=OVERRIDES):
        self.data_dir, self.overrides = Path(data_dir), Path(overrides)

    def session(self, day):
        day = _date(day)
        key = day.isoformat()
        try:
            # Explicit official emergency notices take priority, including when
            # the annual schedule is not yet available. Invalid files fail shut.
            if self.overrides.exists():
                overrides = json.loads(self.overrides.read_text(encoding='utf-8'))
                for d, item in overrides.items():
                    _date(d)
                    if item.get('status') not in {'open', 'closed'} or not item.get('reason') or not official_url(item.get('source')):
                        raise ValueError('Invalid calendar override')
                if key in overrides:
                    return {'date': key, **overrides[key], 'basis': 'official_override'}
            raw = (self.data_dir / f'twse_{day.year}.json').read_bytes()
            metadata = json.loads((self.data_dir / f'twse_{day.year}.meta.json').read_text(encoding='utf-8'))
            if hashlib.sha256(raw).hexdigest() != metadata['sha256'] or not official_url(metadata['source']):
                raise ValueError('Calendar checksum/source mismatch')
            entries = parse_annual(json.loads(raw), day.year)
            entry = entries.get(key, {'status': 'closed' if day.weekday() >= 5 else 'open',
                                      'reason': '週末休市' if day.weekday() >= 5 else '年度排定交易日'})
            return {'date': key, **entry, 'basis': 'annual_schedule', 'source': metadata['source'],
                    'verified_at': metadata['retrieved_at'],
                    'notice': '年度排程；臨時休市須依官方公告更新覆寫檔，未自動監控公告。'}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {'date': key, 'status': 'unknown', 'basis': 'unavailable',
                    'reason': '交易日曆未涵蓋此年度或資料無效，停止產生新觀察與報告'}

    def require_open(self, day):
        session = self.session(day)
        if session['status'] == 'unknown':
            raise CalendarUnavailable(session['reason'])
        if session['status'] == 'closed':
            raise MarketClosed(session['reason'])
        return session

    def previous_or_same(self, day):
        current = _date(day)
        for _ in range(370):
            session = self.session(current)
            if session['status'] == 'unknown':
                raise CalendarUnavailable(session['reason'])
            if session['status'] == 'open':
                return current.isoformat()
            current -= timedelta(days=1)
        raise CalendarUnavailable('找不到已驗證的前一交易日')

    def sessions_after(self, start, end):
        current, end = _date(start) + timedelta(days=1), _date(end)
        result = []
        if (end - current).days > 3660:
            raise CalendarUnavailable('交易日曆查詢範圍過長')
        while current <= end:
            session = self.session(current)
            if session['status'] == 'unknown':
                raise CalendarUnavailable(session['reason'])
            if session['status'] == 'open':
                result.append(current.isoformat())
            current += timedelta(days=1)
        return result


calendar = StockCalendar()


def skip_closed_report(day):
    """CLI gate runs before API calls, files, snapshot reuse, or delivery claims."""
    session = calendar.session(day)
    if session['status'] == 'unknown':
        raise CalendarUnavailable(session['reason'])
    if session['status'] == 'closed':
        print(json.dumps({'status': 'skipped_market_closed', 'date': str(day), 'reason': session['reason']}))
        return True
    return False
