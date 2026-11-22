"""Official TWSE/TPEx security lifecycle feeds; never infer delisting from absence."""
import asyncio
import json
import re
import ssl
import unicodedata
from datetime import date, datetime, time, timedelta
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo
from isolated_io import run_io


def exchange_date(value):
    text = str(value or '').strip()
    if not text:
        raise ValueError('Missing effective date')
    parts = re.findall(r'\d+', text)
    if len(parts) == 1:
        raw = parts[0]
        if len(raw) not in (7, 8):
            raise ValueError('Invalid exchange date')
        parts = [raw[:-4], raw[-4:-2], raw[-2:]]
    if len(parts) != 3:
        raise ValueError('Invalid exchange date')
    y, m, d = map(int, parts)
    return date(y + 1911 if y < 1911 else y, m, d)


def exchange_datetime(day, stamp='000000'):
    stamp = str(stamp or '').strip()
    if not stamp:
        raise ValueError('Halt/resume time is required')
    if ':' in stamp:
        parts = [int(p) for p in stamp.split(':')]
        hour, minute, second = (parts + [0])[:3]
    else:
        if not re.fullmatch(r'\d{6}', stamp):
            raise ValueError('Invalid exchange time')
        hour, minute, second = int(stamp[:2]), int(stamp[2:4]), int(stamp[4:])
    return datetime.combine(exchange_date(day), time(hour, minute, second))


def ticker(code, market):
    code = str(code).strip()
    if not re.fullmatch(r'\d{4}[A-Z0-9]{0,3}', code):
        raise ValueError('Invalid security code')
    return code + ('.TW' if market == 'TSE' else '.TWO')


def table_rows(payload, required):
    if not isinstance(payload, dict) or str(payload.get('stat', '')).lower() != 'ok':
        raise ValueError('Official table did not return OK')
    tables = payload.get('tables', [payload])
    for table in tables:
        fields = table.get('fields', [])
        if all(k in fields for k in required):
            data = table.get('data')
            if not isinstance(data, list) or int(table.get('totalCount', len(data))) != len(data):
                raise ValueError('Incomplete official table/page')
            if any(not isinstance(r, list) or len(r) != len(fields) for r in data):
                raise ValueError('Official row schema changed')
            return [dict(zip(fields, r)) for r in data]
    raise ValueError('Required official fields are absent')


def records(payload, required):
    if not isinstance(payload, list) or any(not isinstance(r, dict) or not set(required) <= r.keys() for r in payload):
        raise ValueError('Official feed schema changed')
    return payload


def parse_events(kind, payload, as_of):
    events = []
    ceiling = datetime.combine(as_of + timedelta(days=1), time())
    def add(code, market, status, start, end=None, evidence=None):
        if end is not None and end <= start:
            raise ValueError('Invalid effective interval')
        events.append(dict(ticker=ticker(code,market),kind=status,effective_from=start,
                           effective_to=end,evidence=evidence or {}))

    if kind in ('twse_listed', 'tpex_listed'):
        twse = kind == 'twse_listed'
        code, listed, published = ('公司代號','上市日期','出表日期') if twse else ('SecuritiesCompanyCode','DateOfListing','Date')
        rows = records(payload, [code,listed,published])
        if not rows: raise ValueError('Empty official listed universe')
        dates = {exchange_date(r[published]) for r in rows}
        if len(dates) != 1 or not as_of-timedelta(days=7) <= next(iter(dates)) <= as_of:
            raise ValueError('Stale or inconsistent official universe date')
        for row in rows:
            add(row[code], 'TSE' if twse else 'OTC', 'listed', exchange_datetime(row[listed]), evidence=row)
            # Preserve each dated positive membership observation. Codes may be
            # reused after mergers; an old issuer's delisting is not today's status.
            observed = exchange_datetime(row[published])
            add(row[code], 'TSE' if twse else 'OTC', 'listed_observed', observed,
                observed+timedelta(days=1), row)
    elif kind == 'twse_delisted':
        for r in records(payload, ['Code','DelistingDate']):
            add(r['Code'],'TSE','delisted',exchange_datetime(r['DelistingDate']),evidence=r)
    elif kind == 'tpex_delisted':
        for r in table_rows(payload, ['股票代號','終止上櫃日期']):
            add(r['股票代號'],'OTC','delisted',exchange_datetime(r['終止上櫃日期']),evidence=r)
    elif kind == 'twse_halts':
        for r in table_rows(payload,['證券代號','暫停交易日期','暫停交易時間','恢復交易日期','恢復交易時間']):
            start = exchange_datetime(r['暫停交易日期'],r['暫停交易時間'])
            end = exchange_datetime(r['恢復交易日期'],r['恢復交易時間']) if r['恢復交易日期'] else ceiling
            # Canceled notices can have identical halt/resume timestamps. An
            # unconfirmed future halt cannot establish a completed session.
            if end == start or (not r['恢復交易日期'] and start >= ceiling): continue
            add(r['證券代號'],'TSE','suspended',start,end,r)
    elif kind == 'tpex_halts':
        rows = records(payload,['SecuritiesCompanyCode','DateOfSuspendedTrading','TimeOfSuspendedTrading','DateOfResumedTrading','TimeOfResumedTrading'])
        # TPEx publishes suspension and resumption as separate rows. Pair by
        # security and chronology, not row order or the current trading flag.
        for r in rows:
            if not r['DateOfSuspendedTrading']: continue
            code = r['SecuritiesCompanyCode']
            start = exchange_datetime(r['DateOfSuspendedTrading'], r['TimeOfSuspendedTrading'])
            resumes = [(exchange_datetime(x['DateOfResumedTrading'],x['TimeOfResumedTrading']), x)
                       for x in rows if x['SecuritiesCompanyCode']==code and x['DateOfResumedTrading']]
            later = [(stamp,x) for stamp,x in resumes if stamp > start]
            end, resume = min(later,key=lambda p:p[0]) if later else (ceiling, None)
            add(code,'OTC','suspended',start,end,{'suspension':r,'resumption':resume})
    elif kind == 'twse_stop':
        rows = table_rows(payload,['證券代號','停止買賣開始日期'])
        title = ' '.join(t.get('title','') for t in payload.get('tables',[]))
        match = re.search(r'\d+年\d+月\d+日', title)
        if not match or exchange_date(match[0]) != as_of:
            raise ValueError('Undated/stale suspension list')
        for r in rows:
            add(r['證券代號'],'TSE','suspended',exchange_datetime(r['停止買賣開始日期']),ceiling,r)
    elif kind == 'tpex_stop':
        rows = records(payload,['Date','SecuritiesCompanyCode','SuspensionOfTrading'])
        for r in rows:
            day = exchange_date(r['Date'])
            if not as_of-timedelta(days=7) <= day <= as_of: raise ValueError('Stale status date')
            # Altered/periodic/managed trading is NOT a full suspension. This
            # feed states only that day's status, not when a suspension began.
            if unicodedata.normalize('NFKC', r['SuspensionOfTrading']).upper() == 'Y':
                add(r['SecuritiesCompanyCode'],'OTC','suspended',datetime.combine(day,time()),
                    datetime.combine(day+timedelta(days=1),time()),r)
    elif kind == 'twse_corporate_halts':
        rows = table_rows(payload,['Issuing Date','Reference No.','Subject','id'])
        if payload.get('total') != len(rows): raise ValueError('Incomplete official announcement list')
        # The official English feed also uses month/day, year. Only accept
        # explicit dated trading suspensions; never guess a missing year/date.
        stamp = r'((?:[A-Za-z]+\s+\d{1,2}|\d{1,2}/\d{1,2})\s*,\s*\d{4})'
        for r in rows:
            subject = re.sub(r'\s+',' ',r['Subject']).strip()
            # Only an explicit old-share TRADING suspension qualifies. Transfer
            # book closure and margin/short-sale restrictions never exclude K bars.
            if not re.search(r'Trading of the old (?:stocks|shares) will be suspended',subject,re.I):
                continue
            match = re.search(r'Trading of the old (?:stocks|shares) will be suspended during the period of '
                              + stamp + r',?\s+to\s+' + stamp,subject,re.I)
            code = re.search(r'\bcode\s*[:：]\s*(\d{4})\b',subject,re.I)
            if not match or not code or exchange_date(r['Issuing Date']) > as_of:
                raise ValueError('Corporate trading suspension needs review')
            start, last = [datetime.strptime(re.sub(r'\s*,\s*',', ',v),
                          '%m/%d, %Y' if '/' in v else '%B %d, %Y') for v in match.groups()]
            add(code[1],'TSE','suspended',start,last+timedelta(days=1),r)
    else:
        raise ValueError('Unsupported official status source')
    return events


def fetch_json(url):
    context = ssl.create_default_context()
    # Python 3.13 enables X509_STRICT; some exchange chains lack SKI. Retain
    # hostname and trust-chain verification, relaxing only that strict flag.
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    request = Request(url, headers={'User-Agent':'Stock-System status audit/1.0','Accept':'application/json'})
    with urlopen(request, timeout=25, context=context) as response:
        return json.load(response)


class TaiwanSecurityStatusService:
    def __init__(self, db, fetch=fetch_json):
        self.db, self.fetch = db, fetch
        self._lock = asyncio.Lock()

    async def sync(self, *, as_of=None, force=False):
        day = date.fromisoformat(as_of) if as_of else datetime.now(ZoneInfo('Asia/Taipei')).date()
        async with self._lock:
            health = {r['source']:r for r in await self.db.get_security_status_health()}
            specs = [
                ('twse_listed','twse_listed','https://openapi.twse.com.tw/v1/opendata/t187ap03_L'),
                ('tpex_listed','tpex_listed','https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O'),
                ('twse_delisted','twse_delisted','https://openapi.twse.com.tw/v1/company/suspendListingCsvAndHtml'),
                ('twse_halts','twse_halts',f'https://www.twse.com.tw/rwd/zh/afterTrading/TWTAWU?startDate=20111003&endDate={day:%Y%m%d}&response=json'),
                ('tpex_halts','tpex_halts','https://www.tpex.org.tw/openapi/v1/tpex_spendi_history'),
                ('twse_stop','twse_stop','https://www.twse.com.tw/rwd/zh/violation/stop?response=json'),
                ('tpex_stop','tpex_stop','https://www.tpex.org.tw/openapi/v1/tpex_cmode'),
                ('twse_corporate_halts','twse_corporate_halts',f'https://wwwc.twse.com.tw/rwd/en/announcement/announcement?startDate={day-timedelta(days=180):%Y%m%d}&endDate={day:%Y%m%d}&response=json'),
            ]
            for year in range(2010, day.year+1):
                source = f'tpex_delisted_{year}'
                if not force and year < day.year-1 and health.get(source,{}).get('status') == 'ok':
                    continue
                specs.append((source,'tpex_delisted',f'https://www.tpex.org.tw/www/zh-tw/company/deListed?date={year}&reason=-1&paging-offset=0&paging-size=10000&response=json'))
            results = []
            for source, kind, url in specs:
                payload = None
                try:
                    payload = await run_io('official-data',self.fetch,url)
                    if kind == 'tpex_delisted' and str(payload.get('date')) != source.rsplit('_',1)[1]:
                        raise ValueError('Delisting response year mismatch')
                    events = parse_events(kind,payload,day)
                    await self.db.store_security_status_batch(source,url,events,payload)
                    results.append({'source':source,'status':'ok','event_count':len(events)})
                except Exception as exc:
                    # Log bounded error types; a failed source cannot erase or
                    # reinterpret previously validated lifecycle evidence.
                    await self.db.store_security_status_batch(source,url,[],payload,error=type(exc).__name__)
                    results.append({'source':source,'status':'error','error':type(exc).__name__})
                await asyncio.sleep(0.15)
            return {'date':day.isoformat(),'status':'partial' if any(r['status']=='error' for r in results) else 'ok','sources':results}
