"""Public market feeds and official bulk sources, independent of selected tickers.

Only headlines/links are retained from commercial feeds. No article scraping.
An incomplete feed traversal fails atomically; a later retry starts at its root.
"""
import asyncio
import calendar
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import re
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo
import xml.etree.ElementTree as ET

import httpx
from bs4 import BeautifulSoup
from company_evidence import SOURCES, roc_date
from market_importance import revenue_evidence

TWSE_DIV = 'https://openapi.twse.com.tw/v1/exchangeReport/TWT48U_ALL'
TPEX_DIV = 'https://www.tpex.org.tw/openapi/v1/tpex_exright_prepost'
MEETINGS = 'https://www.twse.com.tw/news/eventList?response=json'
FOMC = 'https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm'
BLS = 'https://www.bls.gov/schedule/news_release/bls.ics'


async def download(url):
    # Bounded time/size and ordinary TLS validation; no credential or quota changes.
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        async with client.stream('GET', url) as response:
            response.raise_for_status()
            chunks, size = [], 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > 8_000_000:
                    raise ValueError('source_size_limit')
                chunks.append(chunk)
            return b''.join(chunks).decode('utf-8-sig')


def rss_page(text, url, markets, kind='news'):
    if '<!DOCTYPE' in text.upper() or '<!ENTITY' in text.upper():
        raise ValueError('unsupported_xml_declaration')
    root = ET.fromstring(text)
    if root.tag.split('}')[-1] not in ('rss', 'feed', 'RDF'):
        raise ValueError('invalid_feed')
    rows = []
    for node in root.iter():
        if node.tag.split('}')[-1] not in ('item', 'entry'):
            continue
        fields = {c.tag.split('}')[-1]: c for c in node}
        def value(key):
            return ''.join(fields[key].itertext()).strip() if key in fields else ''
        link = value('link') or (fields['link'].get('href', '') if 'link' in fields else '')
        title = value('title')
        if not title or not link:
            raise ValueError('feed_item_missing_title_or_link')
        stamp = value('pubDate') or value('published') or value('date') or value('updated')
        published = None
        if stamp:
            try:
                parsed = parsedate_to_datetime(stamp)
            except (ValueError, TypeError):
                parsed = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
            if parsed.tzinfo is None:
                raise ValueError('feed_timestamp_missing_timezone')
            published = parsed.isoformat()
        rows.append(dict(kind=kind, title=title, url=urljoin(url, link),
                         source_id=value('guid') or value('id') or urljoin(url, link),
                         published_at=published, markets=markets, entities=[], importance='unrated',
                         publication_note='來源發布時間' if published else '來源未提供發布時間',
                         summary='', relation='market_context',
                         source_class='official' if urlsplit(url).hostname in ('www.twse.com.tw','www.federalreserve.gov') else 'media'))
    next_url = next((urljoin(url, n.get('href')) for n in root.iter()
                     if n.tag.split('}')[-1] == 'link' and n.get('rel') == 'next' and n.get('href')), None)
    if next_url and (urlsplit(next_url).scheme != 'https' or urlsplit(next_url).netloc != urlsplit(url).netloc):
        raise ValueError('untrusted_feed_pagination')
    return rows, next_url


async def collect_feed(url, markets, kind='news', fetch=download):
    rows, seen, page = [], set(), url
    for _ in range(8):
        if page in seen:
            raise ValueError('feed_pagination_cycle')
        seen.add(page)
        items, page = rss_page(await fetch(page), page, markets, kind)
        rows.extend(items)
        if not page:
            return rows
    raise ValueError('feed_pagination_incomplete')


def entity(ticker, name, instrument_type='unknown', **extra):
    return dict(id=f'TW:{instrument_type}:{ticker}', market='TW', ticker=ticker,
                name=name, instrument_type=instrument_type, relation='direct', **extra)


def dividends(payload, otc=False):
    if not isinstance(payload, list):
        raise ValueError('invalid_dividend_schema')
    items = []
    for raw in payload:
        code = str(raw['SecuritiesCompanyCode' if otc else 'Code']).strip()
        name = raw['CompanyName' if otc else 'Name']
        day = roc_date(raw['ExRrightsExDividendDate' if otc else 'Date'])
        ticker = code + ('.TWO' if otc else '.TW')
        items.append(dict(source_id=f'{ticker}:{day}', kind='event', event_type='ex_dividend',
            title=f'{name}（{code}）除權息', url=TPEX_DIV if otc else TWSE_DIV,
            published_at=None, event_date=day, event_time=None, original_timezone='Asia/Taipei',
            markets=['TW'], entities=[entity(ticker, name)], importance='medium',
            summary=f"現金股利：{raw.get('CashDividend') or '尚未提供'}；以官方公告為準。"))
    return items


def meeting_notices(payload):
    if payload.get('stat', '').lower() != 'ok' or not isinstance(payload.get('data'), list):
        raise ValueError('invalid_meeting_schema')
    # Monthly notices link to the actual issuer schedule. Do not invent a meeting
    # date from the notice's month or present all issuers as individually covered.
    return [dict(source_id=str(r[2]), kind='announcement', event_type='investor_meeting_notice',
        title=r[1], url=f'https://www.twse.com.tw/zh/about/news/event/content.html?{r[2]}',
        published_at=None, markets=['TW'], entities=[], importance='unrated',
        summary='官方活動／法說公告；個別公司日期與時刻請查原始附件，尚未結構化。')
        for r in payload['data'] if '法人說明會' in r[1] or '業績發表會' in r[1]]


def fomc_calendar(text):
    soup = BeautifulSoup(text, 'html.parser')
    items = []
    for row in soup.select('.fomc-meeting'):
        heading = row.find_previous(['h3', 'h4'])
        year = int(re.search(r'20\d{2}', heading.get_text()).group())
        month = row.select_one('.fomc-meeting__month').get_text(strip=True)
        days = row.select_one('.fomc-meeting__date').get_text(strip=True)
        # A cross-month meeting belongs to the last month; the full original
        # wording is retained. No assumed 14:00 timestamp for date-only data.
        month_number = next(i for i, m in enumerate(calendar.month_name) if m and m.startswith(month.split('/')[-1]))
        day = int(re.findall(r'\d+', days)[-1])
        date = datetime(year, month_number, day).date().isoformat()
        items.append(dict(source_id=f'fomc:{year}:{month}', title='FOMC 利率決策會議',
            kind='event', event_type='macro', url=FOMC, published_at=None, event_date=date,
            event_time=None, original_timezone='America/New_York', original_date=f'{year} {month} {days}',
            markets=['US', 'GLOBAL'], entities=[], importance='high', summary='會議日期；發布時刻未提供。'))
    if not items:
        raise ValueError('fomc_calendar_schema_changed')
    return items


def bls_calendar(text):
    if 'BEGIN:VCALENDAR' not in text:
        raise ValueError('invalid_ics')
    text = re.sub(r'\r?\n[ \t]', '', text)
    rows = []
    for block in text.split('BEGIN:VEVENT')[1:]:
        fields = dict(line.split(':', 1) for line in block.split('END:VEVENT')[0].splitlines() if ':' in line)
        key = next(k for k in fields if k.startswith('DTSTART'))
        stamp = fields[key]
        tz = re.search(r'TZID=([^;:]+)', key)
        event_time = None
        if 'T' in stamp:
            if not tz and not stamp.endswith('Z'):
                raise ValueError('ics_timezone_required')
            zone = ZoneInfo(tz.group(1)) if tz else timezone.utc
            value = datetime.strptime(stamp.rstrip('Z'), '%Y%m%dT%H%M%S').replace(tzinfo=zone)
            event_time = value.isoformat()
            day = value.astimezone(ZoneInfo('Asia/Taipei')).date().isoformat()
        else:
            day = datetime.strptime(stamp, '%Y%m%d').date().isoformat()
        if 'RRULE' in fields:
            raise ValueError('ics_recurrence_requires_expansion')
        rows.append(dict(source_id=fields['UID'], kind='event', event_type='macro',
            title=fields['SUMMARY'], url=fields.get('URL', BLS), published_at=None,
            event_date=day, event_time=event_time, original_timezone=tz.group(1) if tz else 'UTC' if event_time else 'date_only',
            original_date=stamp, markets=['US', 'GLOBAL'], entities=[], importance='high'))
    return rows


def register_market_sources(service, evidence, futures):
    import json
    async def parsed(url, parser):
        return [{**r, 'source_class':'official'} for r in parser(json.loads(await download(url)))]
    async def company(source):
        await evidence.refresh()
        snapshot = await asyncio.to_thread(evidence.read, datetime.now(timezone.utc))
        state = next((s for s in snapshot['sources'] if s['source'] == source), {})
        if snapshot['status'] != 'available' or state.get('status') != 'available':
            raise RuntimeError('company_evidence_source_unavailable')
        rows = []
        for r in snapshot['items']:
            if r['source'] != source:
                continue
            name = r['raw'].get('公司名稱') or r['raw'].get('公司簡稱') or r['ticker']
            identity = f"{r['ticker']}:{r['data_period']}" if r['kind'] == 'revenue' else r['evidence_id']
            rows.append(dict(source_id=identity, kind='release' if r['kind'] == 'revenue' else 'announcement',
                title=f"{name}（{r['ticker']}）{r['title']}", url=r['source_url'], published_at=r['published_at'],
                data_period=r['data_period'], publication_note=r['publication_note'],
                upstream_available_at=r['available_at'], markets=['TW'], importance='unrated',
                entities=[entity(r['ticker'], name, 'stock', sector=r.get('sector'))],
                summary='官方月營收資料；資料月份不代表發布日期。' if r['kind'] == 'revenue' else '公司重大訊息；請核對原始公告。',
                evidence_id=r['evidence_id'], source_class='official',
                **({'revenue_evidence':revenue_evidence(r['raw'])} if r['kind']=='revenue' else {})))
        return rows
    async def expiry():
        items = []
        for family in ('TXF', 'MXF', 'TMF'):
            # Public search silently drops provider errors; use the strict cached
            # metadata method so a disconnected provider cannot mean no expiry.
            contracts = await futures._fetch_cached_tickers(type='FUTURE', exchange='TAIFEX',
                session='REGULAR', contractType='I', product=family)
            if not contracts:
                raise RuntimeError('contract_metadata_unavailable')
            for r in contracts:
                symbol = r['symbol']
                day = str(r.get('endDate') or r.get('settlementDate') or '')
                day = datetime.strptime(day[:10], '%Y-%m-%d').date().isoformat()
                items.append(dict(source_id=symbol, kind='event', event_type='expiry',
                    title=f"{r.get('name') or symbol}（{symbol}）契約到期", url='https://www.taifex.com.tw/cht/2/tMF',
                    published_at=None, event_date=day, event_time=None, original_timezone='Asia/Taipei',
                    markets=['TW'], importance='high', entities=[entity(symbol,r.get('name') or symbol,'future',family=family)],
                    summary='富邦實際契約到期日；未驗證的時刻不推算，最後交易規則請核對期交所。'))
        return items
    feeds = [
        # CNA explicitly permits personal noncommercial RSS reading. Retain the
        # required attribution; only the headline/link is stored, not full text.
        ('cna_finance', '中央通訊社 · 產經證券', 'https://feeds.feedburner.com/rsscna/finance', ['TW','GLOBAL'], 'news'),
        ('yahoo_market', 'Yahoo 股市市場新聞', 'https://tw.stock.yahoo.com/rss?category=tw-market', ['TW','GLOBAL'], 'news'),
        ('twse_news', '證交所新聞', 'https://www.twse.com.tw/rwd/zh/news/feed?type=rss', ['TW'], 'news'),
        ('fed_press', 'Fed 官方發布', 'https://www.federalreserve.gov/feeds/press_all.xml', ['US','GLOBAL'], 'announcement'),
    ]
    for source, label, url, markets, kind in feeds:
        service.register(source, lambda u=url,m=markets,k=kind: collect_feed(u,m,k), label=label,
            markets=markets, interval=600, coverage='來源最新 feed 全頁；不保證歷史回補或所有公司新聞')
    for source in SOURCES:
        service.register(source, lambda s=source: company(s), label=('上市' if source.startswith('twse') else '上櫃') + ('月營收' if 'revenue' in source else '重大訊息'),
            markets=['TW'], interval=1800, coverage='既有官方整批公司證據；每 30 分鐘檢查')
    for source, url, parser, label in [('twse_dividend',TWSE_DIV,dividends,'上市除權息'),
            ('tpex_dividend',TPEX_DIV,lambda p: dividends(p,True),'上櫃除權息'),
            ('twse_meetings',MEETINGS,meeting_notices,'證交所法說活動公告')]:
        service.register(source, lambda u=url,p=parser: parsed(u,p),label=label, markets=['TW'], interval=21600,
            coverage='官方完整回應；法說附件尚未結構化' if source=='twse_meetings' else '官方除權息預告表')
    async def fomc(): return [{**r,'source_class':'official'} for r in fomc_calendar(await download(FOMC))]
    async def bls(): return [{**r,'source_class':'official'} for r in bls_calendar(await download(BLS))]
    service.register('fomc',fomc,label='FOMC 會議日程',markets=['US','GLOBAL'],interval=86400,coverage='官方會議日期，時刻未定')
    service.register('bls',bls,label='BLS 經濟數據日程',markets=['US','GLOBAL'],interval=86400,coverage='官方 ICS；拒絕存取時不繞過限制')
    service.register('taifex_expiry',expiry,label='台指期貨契約到期',markets=['TW'],interval=21600,coverage='富邦 TXF／MXF／TMF 月契約 metadata；非全部衍生品')
