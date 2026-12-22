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
from futopt_session import resolve_futopt_session
from dol_bls_calendar import URL as DOL_BLS, documents as dol_documents, read_pdf as read_dol_pdf
from market_importance import revenue_evidence
from omb_calendar import INDEX as OMB_INDEX, documents as omb_documents, read_pdf as read_omb_pdf

TWSE_DIV = 'https://openapi.twse.com.tw/v1/exchangeReport/TWT48U_ALL'
TPEX_DIV = 'https://www.tpex.org.tw/openapi/v1/tpex_exright_prepost'
MEETINGS = 'https://www.twse.com.tw/news/eventList?response=json'
FOMC = 'https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm'
BLS = 'https://www.bls.gov/schedule/news_release/bls.ics'
BEA = 'https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics'
YAHOO_MARKET = 'https://tw.stock.yahoo.com/rss?category=tw-market'


async def download(url, *, binary=False):
    # Retry transient transport/5xx failures once, never repeat 403/429 here.
    # Source-level backoff remains authoritative and has its own Retry-After.
    for attempt in range(2):
        try:
            async with asyncio.timeout(15):
                return await _download_once(url, binary=True) if binary else await _download_once(url)
        except (httpx.TransportError,httpx.HTTPStatusError,TimeoutError) as exc:
            code=getattr(getattr(exc,'response',None),'status_code',None)
            stage=('connect_timeout' if isinstance(exc,httpx.ConnectTimeout) else
                   'read_timeout' if isinstance(exc,httpx.ReadTimeout) else
                   'total_timeout' if isinstance(exc,TimeoutError) else
                   'access_denied' if code==403 else 'rate_limited' if code==429 else
                   'http_error' if code else 'connection_error')
            exc.source_diagnostics={'stage':stage,'attempts':attempt+1,'http_status':code}
            if attempt or code is not None and code<500:raise
            await asyncio.sleep(1)


async def _download_once(url, *, binary=False):
    # Bounded time/size and ordinary TLS validation; no credential or quota changes.
    # The published Yahoo RSS endpoint serves XML to the named application
    # client, while the default HTTPX request receives a 404 on this host.
    headers = {'User-Agent': 'Stock-System market news reader/1.0'} if url == YAHOO_MARKET else None
    async with httpx.AsyncClient(timeout=httpx.Timeout(10,connect=5), follow_redirects=True,
                                 headers=headers) as client:
        async with client.stream('GET', url) as response:
            response.raise_for_status()
            chunks, size = [], 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > (2_000_000 if binary else 8_000_000):
                    raise ValueError('source_size_limit')
                chunks.append(chunk)
            payload = b''.join(chunks)
            return payload if binary else payload.decode('utf-8-sig')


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


def bls_calendar(text, *, default_url=BLS):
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
            title=fields['SUMMARY'], url=fields.get('URL', default_url), published_at=None,
            event_date=day, event_time=event_time, original_timezone=tz.group(1) if tz else 'UTC' if event_time else 'date_only',
            original_date=stamp, markets=['US', 'GLOBAL'], entities=[], importance='high'))
    return rows


async def collect_bea(fetch=download):
    # BEA is a distinct official publisher; its GDP/PCE calendar does not
    # replace missing BLS CPI/employment releases or imply BLS has recovered.
    rows=bls_calendar(await fetch(BEA),default_url=BEA)
    if not rows:raise ValueError('bea_calendar_empty')
    for row in rows:
        row.update(source_class='official',retrieval_method='official_ics',
            title=re.sub(r'\\([,;\\])',r'\1',row['title']),
            summary='美國經濟分析局官方發布日程；發布時間採來源時區，非數據公布結果，不能取代 BLS 日程。')
    return rows


def bls_html_calendar(text,url):
    """Official list view only. Eastern Time uses DST-aware zone conversion."""
    soup=BeautifulSoup(text,'html.parser')
    if not re.search(r'all times.*?eastern time',soup.get_text(' ',strip=True),re.I):
        raise ValueError('bls_calendar_timezone_not_verified')
    rows=[]
    for table in soup.find_all('table'):
        headers=[h.get_text(' ',strip=True).lower() for h in table.find_all('th')]
        if not all(any(word in h for h in headers) for word in ('date','time','release')):continue
        for tr in table.find_all('tr'):
            cells=tr.find_all('td',recursive=False)
            if len(cells)!=3:continue
            raw_date,raw_time,title=[c.get_text(' ',strip=True) for c in cells]
            if not raw_time:continue  # Date-only holiday rows aren't releases.
            date=datetime.strptime(raw_date,'%A, %B %d, %Y')
            clock=datetime.strptime(raw_time,'%I:%M %p')
            at=date.replace(hour=clock.hour,minute=clock.minute,tzinfo=ZoneInfo('America/New_York'))
            if not title:raise ValueError('bls_calendar_missing_title')
            rows.append(dict(source_id=f'html:{at.date()}:{title}',kind='event',event_type='macro',title=title,
                url=url,published_at=None,event_date=at.astimezone(ZoneInfo('Asia/Taipei')).date().isoformat(),
                event_time=at.isoformat(),original_timezone='America/New_York',original_date=raw_date,
                markets=['US','GLOBAL'],entities=[],importance='high',retrieval_method='official_html'))
    if not rows:raise ValueError('bls_calendar_schema_changed')
    return rows


async def collect_bls(fetch=download,now=None):
    now=now or datetime.now(timezone.utc)
    try:
        return [{**r,'source_class':'official','retrieval_method':'official_ics'} for r in bls_calendar(await fetch(BLS))]
    except Exception as primary:
        # An alternative official representation, using ordinary public access.
        # If it is denied too, fail closed and retain the last successful cache.
        url=f'https://www.bls.gov/schedule/{now.year}/home.htm'
        try:
            rows=bls_html_calendar(await fetch(url),url)
            if now.month==12:
                next_url=f'https://www.bls.gov/schedule/{now.year+1}/home.htm'
                rows+=bls_html_calendar(await fetch(next_url),next_url)
            return [{**r,'source_class':'official','fallback_reason':type(primary).__name__} for r in rows]
        except Exception as fallback:
            fallback.source_diagnostics={**getattr(fallback,'source_diagnostics',{}),
                'primary_error':type(primary).__name__,'fallback_error':type(fallback).__name__,
                'fallback':'official_html','access_restored':False}
            raise


async def collect_omb(fetch=download, now=None):
    from isolated_io import run_io

    today = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo('America/New_York')).date()
    urls = omb_documents(await fetch(OMB_INDEX), {today.year, today.year + 1})
    rows = []
    for year, url in sorted(urls.items()):
        payload = await fetch(url, binary=True)
        rows.extend(await run_io('official-data', read_omb_pdf, payload, year, url))
    return [row for row in rows if row['event_date'] >= today.isoformat()]


async def collect_dol_bls(fetch=download, now=None):
    from isolated_io import run_io

    now = now or datetime.now(timezone.utc)
    today = now.astimezone(ZoneInfo('America/New_York')).date()
    documents = dol_documents(await fetch(DOL_BLS))

    async def collect(series, stamp, url):
        if stamp > today:
            raise ValueError('dol_bls_document_date_invalid')
        return await run_io('official-data', read_dol_pdf, await fetch(url, binary=True), series, stamp, url)

    rows = await asyncio.gather(*(collect(series, stamp, url) for series, (stamp, url) in documents.items()))
    return [row for row in rows if datetime.fromisoformat(row['event_time']) >= now]


def register_market_sources(service, evidence, futures):
    import json
    async def parsed(url, parser):
        return [{**r, 'source_class':'official'} for r in parser(json.loads(await download(url)))]
    async def company(source):
        await evidence.refresh()
        from isolated_io import run_io
        snapshot = await run_io('news-read', evidence.read, datetime.now(timezone.utc))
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
        # Use one live session for all three families. The next regular
        # roster can still be empty after midnight while futures trade.
        session = resolve_futopt_session('AUTO')
        for family in ('TXF', 'MXF', 'TMF'):
            # Public search silently drops provider errors; use the strict cached
            # metadata method so a disconnected provider cannot mean no expiry.
            contracts = await futures._fetch_cached_tickers(type='FUTURE', exchange='TAIFEX',
                session=session, contractType='I', product=family)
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
        ('yahoo_market', 'Yahoo 股市市場新聞', YAHOO_MARKET, ['TW','GLOBAL'], 'news'),
        ('twse_news', '證交所新聞', 'https://www.twse.com.tw/rwd/zh/news/feed?type=rss', ['TW'], 'news'),
        ('fed_press', 'Fed 官方發布', 'https://www.federalreserve.gov/feeds/press_all.xml', ['US','GLOBAL'], 'announcement'),
    ]
    for source, label, url, markets, kind in feeds:
        service.register(source, lambda u=url,m=markets,k=kind: collect_feed(u,m,k), label=label,
            markets=markets, interval=600, coverage='來源最新 feed 全頁；不保證歷史回補或所有公司新聞',
            **({'request_profile':'named_yahoo_rss_v1'} if source=='yahoo_market' else {}))
    for source in SOURCES:
        service.register(source, lambda s=source: company(s), label=('上市' if source.startswith('twse') else '上櫃') + ('月營收' if 'revenue' in source else '重大訊息'),
            markets=['TW'], interval=1800, coverage='既有官方整批公司證據；每 30 分鐘檢查')
    for source, url, parser, label in [('twse_dividend',TWSE_DIV,dividends,'上市除權息'),
            ('tpex_dividend',TPEX_DIV,lambda p: dividends(p,True),'上櫃除權息'),
            ('twse_meetings',MEETINGS,meeting_notices,'證交所法說活動公告')]:
        service.register(source, lambda u=url,p=parser: parsed(u,p),label=label, markets=['TW'], interval=21600,
            coverage='官方完整回應；法說附件尚未結構化' if source=='twse_meetings' else '官方除權息預告表')
    async def fomc(): return [{**r,'source_class':'official'} for r in fomc_calendar(await download(FOMC))]
    async def bls(): return await collect_bls()
    service.register('fomc',fomc,label='FOMC 會議日程',markets=['US','GLOBAL'],interval=86400,coverage='官方會議日期，時刻未定')
    service.register('bls',bls,label='BLS 經濟數據日程',markets=['US','GLOBAL'],interval=86400,coverage='官方 ICS／官方年度日程備援；皆被拒絕時保留舊資料並標示失敗')
    service.register('dol_bls',collect_dol_bls,label='美國勞工部轉載 BLS 公報',markets=['US','GLOBAL'],interval=86400,
        coverage='就業報告、CPI、PPI 公報各自列出的下次發布日期與時間')
    service.register('omb_pfei',collect_omb,label='OMB 美國經濟指標預定日程',markets=['US','GLOBAL'],interval=86400,
        coverage='官方年度 PDF 的 CPI、PPI 與就業報告預定日期；以 BLS 最新公告為準')
    service.register('bea',collect_bea,label='BEA 經濟數據日程',markets=['US','GLOBAL'],interval=21600,
        coverage='BEA 官方 GDP、個人所得與支出等發布日程；不包含 BLS CPI／就業日程')
    service.register('taifex_expiry',expiry,label='台指期貨契約到期',markets=['TW'],interval=21600,coverage='富邦 TXF／MXF／TMF 月契約 metadata；非全部衍生品')
