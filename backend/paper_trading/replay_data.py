"""Recover contract provenance by exact stored-bar matching, never price adjustment."""
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

CONTRACT_ROWS_SQL = """
SELECT o.ticker AS contract_symbol, o.date, o.open, o.high, o.low, o.close, o.volume,
       c.expiry_date
FROM ohlcv o
JOIN (SELECT resolved_symbol, MIN(end_date) AS expiry_date
      FROM paper_trading_contract_resolutions
      WHERE end_date IS NOT NULL
      GROUP BY resolved_symbol HAVING COUNT(DISTINCT end_date) = 1) c
  ON c.resolved_symbol = o.ticker
WHERE o.ticker LIKE %s AND o.`interval` = '1m' AND o.date >= %s AND o.date <= %s
ORDER BY o.date, o.ticker
"""


def bar_fingerprint(row):
    dt = datetime.fromisoformat(str(row.get("time") or row.get("date") or row.get("timestamp")))
    dt = dt.replace(tzinfo=ZoneInfo("Asia/Taipei")) if dt.tzinfo is None else dt.astimezone(ZoneInfo("Asia/Taipei"))
    return (dt.isoformat(), *(float(row[k]) for k in ("open", "high", "low", "close", "volume")))


def annotate_contracts(bars, contract_rows):
    matches = defaultdict(set)
    for row in contract_rows:
        matches[bar_fingerprint(row)].add((row["contract_symbol"], str(row["expiry_date"])[:10]))
    result = []
    for row in bars:
        options = matches[bar_fingerprint(row)]
        # Ambiguous identity must never silently become a nearby-month assumption.
        item = {**row, "contract_metadata_status": "unmatched" if not options else "ambiguous"}
        item.pop("contract_symbol", None)
        item.pop("expiry_date", None)
        if len(options) == 1:
            item["contract_symbol"], item["expiry_date"] = next(iter(options))
            item["contract_metadata_status"] = "verified"
        result.append(item)
    return result
