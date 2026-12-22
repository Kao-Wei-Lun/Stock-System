from contextlib import contextmanager
import hashlib
import json
from datetime import datetime
from unittest.mock import Mock

import httpx
import pytest

import etf_status_notices as notices


SPLIT = json.dumps({
    'stat': 'ok', 'fields': ['發文機關', '發文日期', '發文字號', '主旨', '公告事項'],
    'data': [['臺灣證券交易所股份有限公司  公告', '中華民國115年11月05日',
              '臺證商字第1150021973號', '受益憑證（證券代號：0053，簡稱：元大）分割相關時程及作業。',
              '受益憑證停止在市場買賣日期：自115年12月2日起至115年12月7日。\n'
              '停止受益人名簿記載變更起迄日期：自115年12月4日起至115年12月7日。'
              '新受益憑證上市開始買賣暨舊受益憑證終止上市日期：115年12月8日。']],
}, ensure_ascii=False)
DELIST = """
<p>財團法人中華民國證券櫃檯買賣中心 公告</p>
<p>發文日期： 中華民國115年11月19日 發文字號： 證櫃債字第11500809721號</p>
<p>主旨：ETF（證券代號：00986B）受益憑證，將於115年 <b>12月18日</b> 起終止櫃檯買賣，
另自115年 11月20 日起暫停融資融券交易。</p>
<p>終止櫃檯買賣日期： 115年12月18日(最後交易日：115年12月17日)。</p>
<p>證券代號：00986B。</p>"""


def _response(monkeypatch, text, status=200):
    @contextmanager
    def stream(method, url, **options):
        assert method == 'GET' and options['follow_redirects'] is False
        with httpx.Client(transport=httpx.MockTransport(
                lambda request: httpx.Response(status, content=text.encode()))) as client:
            with client.stream(method, url) as response:
                yield response
    monkeypatch.setattr(notices.httpx, 'stream', stream)


@pytest.mark.parametrize('ticker,document,source,kind,start,end', [
    ('0053.TW', SPLIT, 'twse_etf_split', 'suspended', datetime(2026, 12, 2), datetime(2026, 12, 8)),
    ('00986B.TWO', DELIST, 'tpex_etf_delisted', 'delisted', datetime(2026, 12, 18), None),
    ('0053.TW', SPLIT.replace('12月2日', '12月3日'), 'twse_etf_split', 'suspended',
     datetime(2026, 12, 3), datetime(2026, 12, 8)),
], ids=['split', 'delisted', 'dates-from-notice'])
def test_official_notice_uses_operating_dates(monkeypatch, ticker, document, source, kind, start, end):
    _response(monkeypatch, document)
    event = notices.fetch_notice(ticker)
    assert event['source'] == source and event['ticker'] == ticker and event['kind'] == kind
    assert event['source_url'].startswith(('https://www.twse.com.tw/', 'https://www.tpex.org.tw/'))
    assert event['effective_from'] == start and event['effective_to'] == end
    assert event['evidence']['sha256'] == hashlib.sha256(document.encode()).hexdigest()
    assert event['evidence']['code'] == ticker.split('.')[0]


@pytest.mark.parametrize('ticker,document', [
    ('0053.TW', SPLIT.replace('0053', '00530')),
    ('0053.TW', SPLIT.replace('1150021973', '1150021974')),
    ('0053.TW', SPLIT.replace('12月8日', '12月7日')),
    ('0053.TW', SPLIT.replace('12月2日', '12月9日')),
    ('0053.TW', SPLIT.replace('停止在市場買賣', '停止申購')),
    ('0053.TW', SPLIT.replace('"ok"', '"error"')),
    ('00986B.TWO', DELIST.replace('00986B', '00986C', 1)),
    ('00986B.TWO', DELIST.replace('11500809721', '11500809722')),
    ('00986B.TWO', DELIST.replace('12月18日', '12月20日', 1)),
    ('00986B.TWO', DELIST.replace('12月17日', '12月18日')),
    ('00986B.TWO', DELIST + DELIST),
    ('00986B.TWO', 'x' * 250_001),
], ids=['wrong-code', 'wrong-number', 'resume-overlap', 'start-after-end', 'wrong-action',
        'bad-status', 'conflicting-code', 'wrong-tpex-number', 'conflicting-date', 'last-trade',
        'duplicate-notice', 'too-large'])
def test_inconsistent_notice_never_creates_exclusion(monkeypatch, ticker, document):
    _response(monkeypatch, document)
    with pytest.raises(ValueError):
        notices.fetch_notice(ticker)


def test_unlisted_sources_and_redirects_rejected(monkeypatch):
    fetch = Mock()
    monkeypatch.setattr(notices.httpx, 'stream', fetch)
    with pytest.raises(ValueError):
        notices.fetch_notice('0053.TWO')
    fetch.assert_not_called()
    _response(monkeypatch, SPLIT, 302)
    with pytest.raises(httpx.HTTPStatusError):
        notices.fetch_notice('0053.TW')
