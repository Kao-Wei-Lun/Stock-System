"""Distinguish missing daily bars from explicit end-of-day no-trade evidence."""
import json
import math
from datetime import datetime
from zoneinfo import ZoneInfo


def valid_daily_tickers(rows, target_date):
    valid = set()
    for ticker, row in rows.items():
        try:
            o,h,l,c,v = (float(row.get(k)) for k in ('open','high','low','close','volume'))
            if (row.get('source') == 'fubon_neo' and str(row['date'])[:10] == target_date
                and all(math.isfinite(x) for x in (o,h,l,c,v)) and min(o,h,l,c)>0
                and l <= min(o,c) <= max(o,c) <= h and v >= 0):
                valid.add(ticker)
        except (TypeError,ValueError,KeyError):
            pass
    return valid


def verified_no_trade_tickers(archives, target_date):
    verified = set()
    for archive in archives:
        try:
            market = archive['market']
            payload = archive['payload_json']
            if isinstance(payload, str): payload = json.loads(payload)
            rows = payload['data']
            stamp = str(payload['time'])
            # Never use a retrieval date, intraday zero, or all-empty source as proof.
            if (market not in {'TSE', 'OTC'} or payload.get('market') != market
                or str(archive['snapshot_date'])[:10] != target_date or payload.get('date') != target_date
                or len(stamp) != 6 or not stamp.isdigit() or not '133000' <= stamp <= '235959'
                or payload.get('summary', {}).get('count') != len(rows)):
                continue
            if not any(isinstance(r.get('price'), (int,float)) and math.isfinite(r['price'])
                       and r['price'] > 0 for r in rows):
                continue
            counts = {}
            for row in rows:
                counts[row.get('ticker')] = counts.get(row.get('ticker'), 0) + 1
            suffix = '.TW' if market == 'TSE' else '.TWO'
            for row in rows:
                ticker = row.get('ticker', '')
                if (row.get('market') != market or not ticker.endswith(suffix) or counts[ticker] != 1
                    or row.get('volume') != 0 or row.get('trade_value') != 0
                    or any(row.get(k) is not None for k in ('open','high','low','price'))):
                    continue
                if row.get('quote_timestamp'):
                    quote_time = datetime.fromisoformat(row['quote_timestamp'].replace('Z','+00:00'))
                    if quote_time.tzinfo is None: continue
                    quote_time = quote_time.astimezone(ZoneInfo('Asia/Taipei'))
                    if quote_time.date().isoformat() != target_date or (quote_time.hour,quote_time.minute) < (13,30):
                        continue
                verified.add(ticker)
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
    return verified
