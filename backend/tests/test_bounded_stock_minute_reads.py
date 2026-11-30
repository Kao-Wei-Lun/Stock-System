from datetime import datetime, timedelta

import pytest

from repositories.market_data import MarketDataMixin
from stock_bar_time import query_bounds, select_range


class Rows(MarketDataMixin):
    def __init__(self, rows):
        self.rows = sorted(rows, key=lambda row: row["date"], reverse=True)
        self.read = 0
        self.calls = 0

    async def _fetchall(self, sql, params):
        _, _, start, end, limit = params
        strict = "`date` <%s" in sql
        result = [row for row in self.rows if start <= row["date"] <= end
                  and (not strict or row["date"] != end)][:limit]
        self.read += len(result)
        self.calls += 1
        return result


def row(stamp, price=100):
    return {"date": stamp, "open": price, "high": price, "low": price, "close": price,
            "volume": 10, "source": "fubon_neo"}


@pytest.mark.anyio
async def test_latest_minute_limit_reads_small_suffix_of_large_archive():
    origin = datetime(2026, 1, 1, 9)
    rows = [row((origin + timedelta(days=day, minutes=minute)).isoformat(" "))
            for day in range(120) for minute in range(260)]
    # UTC alias shares the same minute as the latest local key.
    rows.append(row("2026-04-30T05:19:00+00:00"))
    database = Rows(rows)
    start, end = "2026-01-01", "2026-04-30T13:19:00+08:00"
    result = await database._get_recent_stock_minutes("2330.TW", start, end, "1m", 300)
    _, _, lower, upper = query_bounds(start, end)
    assert result == select_range(rows, lower, upper)[-300:]
    assert database.read <= 1536


@pytest.mark.anyio
async def test_latest_minute_limit_checks_duplicates_beyond_first_page():
    origin = datetime(2026, 4, 30, 7)
    rows = [row((origin + timedelta(minutes=i)).isoformat(" ")) for i in range(580)]
    rows += [row("2026-04-30T01:00:00-07:39", 123)]
    database = Rows(rows)
    with pytest.raises(ValueError, match="股票分鐘重複衝突"):
        await database._get_recent_stock_minutes(
            "2330.TW", "2026-04-29", "2026-04-30T16:39:00+08:00", "1m", 1,
        )
    assert database.calls == 2
