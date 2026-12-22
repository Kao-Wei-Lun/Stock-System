"""Verified exchange notices for ETF lifecycle gaps absent from stock-only feeds."""
import hashlib
import json
import re
import unicodedata
from datetime import timedelta

import httpx
from bs4 import BeautifulSoup

from taiwan_security_status import exchange_datetime, table_rows


_NOTICES = {
    '0053.TW': ('twse_etf_split', 'https://www.twse.com.tw/rwd/zh/announcement/'
                'announcement_detail?id=EFD87A77D8FE11F19A80005056BE3760&response=json',
                '臺證商字第1150021973號'),
    '00986B.TWO': ('tpex_etf_delisted', 'https://www.tpex.org.tw/storage/eb_data/11511/11500809721.html',
                  '證櫃債字第11500809721號'),
}
_DAY = r'([0-9]{3}年[0-9]{1,2}月[0-9]{1,2}日)'


def _compact(text):
    return ''.join(unicodedata.normalize('NFKC', text).split())


def _dates(text, pattern):
    matches = list(re.finditer(pattern, text))
    if len(matches) != 1:
        raise ValueError('ETF 公告日期不明確')
    return tuple(exchange_datetime(day) for day in matches[0].groups())


def _split(text, code, number):
    fields = ('發文機關', '發文日期', '發文字號', '主旨', '公告事項')
    rows = table_rows(json.loads(text), fields)
    if len(rows) != 1 or not all(isinstance(rows[0][field], str) for field in fields):
        raise ValueError('證交所分割公告格式不符')
    issuer, issued, reference, title, schedule = (_compact(rows[0][field]) for field in fields)
    if (issuer != '臺灣證券交易所股份有限公司公告' or reference != number
            or re.findall(r'證券代號:([A-Z0-9]+)', title) != [code] or '分割相關時程' not in title):
        raise ValueError('證交所分割公告身分不符')
    published, = _dates(issued, '^中華民國' + _DAY + '$')
    start, end = _dates(schedule, '受益憑證停止在市場買賣日期:自' + _DAY + '起至' + _DAY + '。')
    resume, = _dates(schedule, '新受益憑證上市開始買賣暨舊受益憑證終止上市日期:' + _DAY + '。')
    # Use the stated trading suspension, never the separate transfer-book closure.
    if not published <= start <= end or resume != end + timedelta(days=1):
        raise ValueError('分割停牌區間與恢復買賣日期不符')
    return 'suspended', start, resume, dict(published_on=published.date().isoformat(),
        suspended_from=start.date().isoformat(), suspended_through=end.date().isoformat(),
        resumes_on=resume.date().isoformat())


def _delisting(text, code, number):
    body = _compact(BeautifulSoup(text, 'html.parser').get_text())
    # The notice also suspends margin trading on a different date. Verify both
    # the subject and the operative clauses before excluding regular trades.
    if ('財團法人中華民國證券櫃檯買賣中心公告' not in body or '發文字號:' + number not in body
            or re.findall(r'證券代號:([A-Z0-9]+)', body) != [code, code]):
        raise ValueError('櫃買中心終止公告身分不符')
    published, = _dates(body, '發文日期:中華民國' + _DAY)
    stated, = _dates(body, '受益憑證,將於' + _DAY + '起終止櫃檯買賣')
    start, last = _dates(body, '終止櫃檯買賣日期:' + _DAY + r'\(最後交易日:' + _DAY + r'\)')
    if not published <= last < start or stated != start:
        raise ValueError('終止櫃檯買賣與最後交易日期不符')
    return 'delisted', start, None, dict(published_on=published.date().isoformat(),
        last_trading_day=last.date().isoformat(), delisted_from=start.date().isoformat())


def fetch_notice(ticker: str) -> dict:
    """Read only allowlisted documents. Taipei midnight end boundaries are exclusive."""
    if ticker not in _NOTICES:
        raise ValueError('無此 ETF 的已知官方公告')
    source, url, number = _NOTICES[ticker]
    payload = bytearray()
    with httpx.stream('GET', url, timeout=8, follow_redirects=False) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes():
            payload.extend(chunk)
            if len(payload) > 250_000:
                raise ValueError('ETF 公告過大')
    code = ticker.split('.')[0]
    parser = _split if source == 'twse_etf_split' else _delisting
    kind, start, end, dates = parser(payload.decode('utf-8-sig'), code, number)
    return dict(source=source, source_url=url, ticker=ticker, kind=kind,
                effective_from=start, effective_to=end,
                evidence=dict(document_number=number, code=code,
                              sha256=hashlib.sha256(payload).hexdigest(), **dates))
