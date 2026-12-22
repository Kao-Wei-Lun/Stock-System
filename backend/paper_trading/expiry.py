"""Official final settlement for monthly mini-index paper positions."""
import csv
import json
import math
import re
from datetime import datetime, time
from zoneinfo import ZoneInfo

import httpx

SETTLEMENT_URL = 'https://openapi.taifex.com.tw/v1/FinalSettlementPriceIndexFutures'
HISTORY_URL = 'https://www.taifex.com.tw/cht/5/futIndxFSP'
TAIPEI = ZoneInfo('Asia/Taipei')
_COLUMNS = ('到期日', '商品代號', '契約月份', '最後結算價')
_API_COLUMNS = ('TheFinalSettlementDay', 'Contract', 'ContractDeliveryMonth', 'TheFinalSettlementPrice')
_BAD_FORMAT = '期交所最後結算資料格式不符'


class _NotPublished(ValueError):
    """The latest release may have rotated to a different product."""


def _unique_fields(pairs):
    # JSON normally keeps the last duplicate field. An ambiguous price or
    # contract identity must never be used to close a paper position.
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError(_BAD_FORMAT)
    return row


def _settlement_rows(text):
    # The same official URL serves a JSON array as application/octet-stream.
    # Detect the body, keeping the earlier exchange CSV format readable.
    text = text.lstrip('\ufeff \r\n\t')
    if text.startswith('['):
        try:
            rows = json.loads(text, object_pairs_hook=_unique_fields)
        except (json.JSONDecodeError, RecursionError) as exc:
            raise ValueError(_BAD_FORMAT) from exc
        columns = _API_COLUMNS
    else:
        rows = csv.DictReader(text.splitlines())
        headers = rows.fieldnames or []
        if any(headers.count(name) != 1 for name in _COLUMNS):
            raise ValueError(_BAD_FORMAT)
        columns = _COLUMNS
    for row in rows:
        if not isinstance(row, dict) or any(type(row.get(key)) not in (str, int, float) for key in columns):
            raise ValueError(_BAD_FORMAT)
        yield {name: str(row[key]).strip() for name, key in zip(_COLUMNS, columns)}


def final_settlement(csv_text, symbol, *, now=None):
    now = (now or datetime.now(TAIPEI)).astimezone(TAIPEI)
    contract = re.fullmatch(r'TMF([A-L])(\d)', symbol)
    if not contract:
        raise ValueError('此舊契約沒有支援的官方最後結算來源')
    # Disambiguate the exchange's one-digit year within the supported rollover
    # horizon. A weekly contract or similarly named product cannot match.
    month = ord(contract[1]) - ord('A') + 1
    candidates = [year * 100 + month for year in (now.year - 1, now.year)
                  if year % 10 == int(contract[2]) and
                  0 <= (now.year - year) * 12 + now.month - month <= 12]
    months = {str(value) for value in candidates}
    matches = [row for row in _settlement_rows(csv_text) if row['商品代號'] == 'TX/MTX/TMF'
               and row['契約月份'] in months]
    if not matches:
        raise _NotPublished('未取得可唯一對應舊契約的期交所最後結算價')
    if len(matches) != 1:
        raise ValueError('未取得可唯一對應舊契約的期交所最後結算價')
    row = matches[0]
    if not re.fullmatch(r'[0-9]{8}', row['到期日']) or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', row['最後結算價']):
        raise ValueError(_BAD_FORMAT)
    try:
        day = datetime.strptime(row['到期日'], '%Y%m%d').date()
    except ValueError as exc:
        raise ValueError(_BAD_FORMAT) from exc
    effective = datetime.combine(day, time(14, 30), TAIPEI)
    price = float(row['最後結算價'])
    if day.strftime('%Y%m') != row['契約月份'] or effective > now or not math.isfinite(price) or price <= 0:
        raise ValueError('期交所最後結算資料尚未生效或數值不符')
    return {'symbol': symbol, 'contract_month': row['契約月份'], 'price': price,
            'effective_at': effective.isoformat(), 'source_url': SETTLEMENT_URL}


def _download(url, limit):
    with httpx.stream('GET', url, timeout=5) as response:
        response.raise_for_status()
        payload = bytearray()
        for chunk in response.iter_bytes():
            payload.extend(chunk)
            if len(payload) > limit:
                raise ValueError('期交所最後結算檔大小超出預期')
    return payload.decode('utf-8-sig')


def settlement_document():
    return _download(SETTLEMENT_URL, 250_000)


def _historical_settlement(document, symbol, *, now=None):
    from bs4 import BeautifulSoup

    # The exchange also publishes overseas products on other dates within
    # the same month. Select only the named TX/MTX/TMF column, never a nearby
    # price, a weekly series, or the last trade of the day.
    soup = BeautifulSoup(document, 'html.parser')
    found = []
    for table in soup.select('table'):
        rows = table.select('tr')
        if not rows:
            continue
        labels = [re.sub(r'\s+', '', h.get_text()).replace('<br>', '')
                  for h in rows[0].find_all('th', recursive=False)]
        if labels[:2] != ['最後結算日', '契約月份']:
            continue
        indexes = [i for i, label in enumerate(labels)
                   if re.search(r'[（(]TX/MTX/TMF[）)]$', label)]
        if not indexes:
            continue
        if len(indexes) != 1 or found:
            raise ValueError(_BAD_FORMAT)
        found.append((rows[1:], len(labels), indexes[0]))
    if not found:
        raise ValueError(_BAD_FORMAT)
    rows, width, column = found[0]
    records = []
    for row in rows:
        fields = [cell.get_text(strip=True) for cell in row.find_all('td', recursive=False)]
        if len(fields) != width:
            raise ValueError(_BAD_FORMAT)
        day, month = fields[:2]
        if fields[column] == '-' or not re.fullmatch(r'[0-9]{6}', month):
            continue
        if not re.fullmatch(r'[0-9]{4}/[0-9]{2}/[0-9]{2}', day):
            raise ValueError(_BAD_FORMAT)
        records.append(dict(zip(_API_COLUMNS, (day.replace('/', ''), 'TX/MTX/TMF', month, fields[column]))))
    receipt = final_settlement(json.dumps(records), symbol, now=now)
    return {**receipt, 'source_url': HISTORY_URL}


def fetch_final_settlement(symbol):
    try:
        return final_settlement(settlement_document(), symbol)
    except _NotPublished:
        # An ambiguous, malformed or not-yet-effective primary record must
        # remain blocked. Only a genuinely missing month uses the archive.
        return _historical_settlement(_download(HISTORY_URL, 2_000_000), symbol)


def receipt_due(symbol,now):
    match=re.fullmatch(r'TMF([A-L])(\d)',symbol)
    if not match:
        return False
    # Attempts are bounded to the expiry part of the month for live bots. The
    # actual date and price still come exclusively from the exchange document.
    years=[year for year in (now.year-1,now.year,now.year+1) if year%10==int(match[2])]
    if not years:
        return False
    delta=(years[0]-now.year)*12+ord(match[1])-ord('A')+1-now.month
    return delta<0 or (delta==0 and now.day>=15)


def reconcile_expiry(state, symbol, lookup):
    account, broker = state['account'], state['broker']
    position = account.position
    pending = broker.pending_orders
    if (position and position.symbol != symbol) or any(order.symbol != symbol for order in pending):
        raise ValueError('模擬持倉或委託與到期契約不符')
    evidence = lookup(symbol)
    effective = datetime.fromisoformat(evidence['effective_at'])
    timestamps = [order.created_at or order.signal_bar_time for order in pending]
    if position:
        timestamps.append(position.entry_time)
    if evidence['symbol'] != symbol or any(
        stamp is None or (stamp.replace(tzinfo=TAIPEI) if stamp.tzinfo is None else stamp) >= effective
        for stamp in timestamps
    ):
        raise ValueError('模擬持倉或委託時間與官方結算不符')

    cancelled = broker.cancel_pending_orders(symbol=symbol)
    result = {**evidence, 'cancelled_orders': [order.order_id for order in cancelled]}
    if position:
        fill = broker.record_expiry_settlement(symbol, position.side, position.qty, evidence['price'], effective)
        account.on_fill(fill)
        account.on_bar(evidence['price'], effective, advance_bar=False)
        account.take_equity_snapshot(effective, evidence['price'])
        result['settlement_fill_id'] = fill.fill_id
    return result
