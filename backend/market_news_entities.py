"""Conservative issuer relationships; association is not a trading signal."""
import re
from collections import defaultdict
from capital_flow import instrument


def target(ticker):
    ticker = str(ticker or '').strip().upper()
    # Only an exact TAIFEX contract carries this family meaning. Bare US TMF
    # must never silently turn into a Taiwan futures alias.
    match = re.fullmatch(r'(TMF|TXF|MXF)[A-L]\d', ticker)
    market = 'TW' if match or ticker.endswith(('.TW', '.TWO')) or ticker == '^TWII' else 'HK' if ticker.endswith('.HK') else 'CN' if ticker.endswith(('.SS','.SZ')) else 'US'
    return dict(ticker=ticker, market=market, family=match[1] if match else None)


def relate(item, ticker):
    selected = target(ticker)
    for e in item.get('entities', []):
        if e.get('ticker') == selected['ticker'] and e.get('market', selected['market']) == selected['market']:
            return 'direct', '來源明確指向此商品，或標題辨識到代碼／公司名稱'
    if selected['family'] and any(e.get('market')=='TW' and e.get('family')==selected['family'] for e in item.get('entities', [])):
        return 'family', '同一台指期貨商品家族，請核對實際契約月份'
    # Generic news/macroeconomics are background only. Another company's
    # dividend/earnings event must not become this ticker's direct event.
    if not item.get('entities') and (selected['market'] in item.get('markets', []) or 'GLOBAL' in item.get('markets', [])):
        return 'market_context', '整體市場背景，並非此標的的直接消息'
    return None, None


def enrich(items, roster):
    by_ticker = {r['ticker']:r for r in roster}
    aliases = defaultdict(list)
    for r in roster:
        if target(r['ticker'])['market'] != 'TW':
            continue
        for name in {r.get('name'), r.get('short_name')}:
            if name and len(name) >= 2:
                aliases[name].append(r)
    result = []
    for incoming in items:
        row = dict(incoming)
        entities = [dict(e) for e in row.get('entities', [])]
        if 'TW' in row.get('markets', []) and row['kind']=='news':
            title = row['title']
            for name, matches in aliases.items():
                # Two-character names overlap cities/common nouns (台南, 大同).
                # Require an immediately adjacent financial predicate or a code;
                # uniqueness in the issuer roster alone is not disambiguation.
                matched = name in title and (len(name) >= 3 or re.search(
                    re.escape(name)+r'[：:， ]?(?:營收|獲利|股價|除息|配息|法說|財報|董事會|每股|增資|庫藏股|EPS)', title))
                if len(matches)==1 and matched:
                    r=matches[0]
                    entities.append(dict(ticker=r['ticker'],name=r['name'],market='TW',relation='direct',reason='標題中的唯一公司名稱'))
            # A code alone is ambiguous with a year/price: require punctuation
            # used for ticker notation, never arbitrary four-digit numbers.
            for code in re.findall(r'[（(](\d{4,6}[A-Z]?)[)）]',title):
                matches=[r for t,r in by_ticker.items() if t in (code+'.TW',code+'.TWO')]
                if len(matches)==1:
                    r=matches[0];entities.append(dict(ticker=r['ticker'],name=r['name'],market='TW',relation='direct',reason='標題代碼'))
        unique={}
        for e in entities:
            r=by_ticker.get(e['ticker'],{})
            e['market']=e.get('market') or target(e['ticker'])['market']
            if e.get('instrument_type') in (None,'unknown'):
                e['instrument_type']=instrument({**r,**e}) if e['market']=='TW' else 'unknown'
            e['name']=r.get('name') or e.get('name') or e['ticker']
            e['sector']=r.get('sector') or e.get('sector')
            e['id']=f"{e['market']}:{e['instrument_type']}:{e['ticker']}"
            unique[e['id']]=e
        row['entities']=list(unique.values())
        row['credibility']='official' if row.get('source_class')=='official' else 'source_attributed'
        row['price_confirmation']='not_evaluated'
        result.append(row)
    return result
