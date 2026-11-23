"""Official final settlement for monthly mini-index paper positions."""
import csv
import math
import re
from datetime import datetime, time
from zoneinfo import ZoneInfo

import httpx

SETTLEMENT_URL = 'https://openapi.taifex.com.tw/v1/FinalSettlementPriceIndexFutures'
TAIPEI = ZoneInfo('Asia/Taipei')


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
    rows = csv.DictReader(csv_text.lstrip('\ufeff').splitlines())
    required = {'到期日', '商品代號', '契約月份', '最後結算價'}
    if not required <= set(rows.fieldnames or []):
        raise ValueError('期交所最後結算資料格式不符')
    matches = [row for row in rows if row['商品代號'].strip() == 'TX/MTX/TMF'
               and row['契約月份'].strip() in {str(value) for value in candidates}]
    if len(matches) != 1:
        raise ValueError('未取得可唯一對應舊契約的期交所最後結算價')
    row = matches[0]
    day = datetime.strptime(row['到期日'], '%Y%m%d').date()
    effective = datetime.combine(day, time(14, 30), TAIPEI)
    price = float(row['最後結算價'])
    if day.strftime('%Y%m') != row['契約月份'] or effective > now or not math.isfinite(price) or price <= 0:
        raise ValueError('期交所最後結算資料尚未生效或數值不符')
    return {'symbol': symbol, 'contract_month': row['契約月份'], 'price': price,
            'effective_at': effective.isoformat(), 'source_url': SETTLEMENT_URL}


def settlement_document():
    with httpx.stream('GET', SETTLEMENT_URL, timeout=5) as response:
        response.raise_for_status()
        payload = bytearray()
        for chunk in response.iter_bytes():
            payload.extend(chunk)
            if len(payload) > 250_000:
                raise ValueError('期交所最後結算檔大小超出預期')
    return payload.decode('utf-8-sig')


def fetch_final_settlement(symbol):
    return final_settlement(settlement_document(),symbol)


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
