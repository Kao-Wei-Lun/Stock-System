"""Official exchange margin table used by paper trading."""
from datetime import date, datetime

import httpx

from fubon_symbols import is_exact_futopt_future_contract, normalize_futopt_symbol_query


URL = 'https://openapi.taifex.com.tw/v1/IndexFuturesAndOptionsMargining'
CONTRACT_NAMES = {'TMF': '微型臺指期貨', 'TXF': '臺股期貨', 'MXF': '小型臺指'}


def supported_product(symbol):
    normalized = normalize_futopt_symbol_query(symbol)
    product = normalized[:-2] if is_exact_futopt_future_contract(normalized) else normalized
    return product if product in CONTRACT_NAMES else None


def published_margin(rows, symbol, today: date):
    product = supported_product(symbol)
    if product is None:
        return None
    matches = [row for row in rows if row.get('Contract') == CONTRACT_NAMES[product]]
    if len(matches) != 1:
        raise ValueError('TAIFEX margin contract is missing or ambiguous')
    row = matches[0]
    published = datetime.strptime(row['Date'], '%Y%m%d').date()
    initial, maintenance, clearing = (int(row[key]) for key in ('InitialMargin', 'MaintenanceMargin', 'ClearingMargin'))
    if not 0 <= (today - published).days <= 14 or not initial >= maintenance >= clearing > 0:
        raise ValueError('TAIFEX margin date or values could not be verified')
    return {'initial_margin_per_contract': initial, 'maintenance_margin_per_contract': maintenance,
            'resolved_symbol': product, 'currency': 'TWD', 'source': 'taifex_index_margin',
            'published_date': published.isoformat()}


async def fetch_table():
    async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=4)) as client:
        response = await client.get(URL, headers={'Accept': 'application/json'})
        response.raise_for_status()
        rows = response.json()
    if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
        raise ValueError('TAIFEX margin table schema changed')
    return rows
