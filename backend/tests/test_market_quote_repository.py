import json

import pytest

from database.helpers import _deserialize_market_quote
from repositories.market_data import MarketDataMixin


class QuoteRepositoryProbe(MarketDataMixin):
    def __init__(self):
        self.executions = []
        self.fetches = 0

    async def _execute(self, sql, params=()):
        self.executions.append((sql, params))
        return 1

    async def get_market_quote(self, _ticker):
        self.fetches += 1
        raise AssertionError("upsert must not issue a read-after-write query")


@pytest.mark.anyio
async def test_market_quote_upsert_is_single_query_and_preserves_partial_fields():
    repository = QuoteRepositoryProbe()

    result = await repository.upsert_market_quote(
        {
            "ticker": "2330.TW",
            "source": "fubon_neo",
            "quote_type": "realtime",
            "is_delayed": False,
            "price": 1000,
            "quote_timestamp": "2026-07-23T01:00:00+00:00",
        }
    )

    assert len(repository.executions) == 1
    assert repository.fetches == 0
    sql, params = repository.executions[0]
    assert "COALESCE(`incoming`.`open`, `market_quotes_latest`.`open`)" in sql
    assert "GREATEST(`market_quotes_latest`.`high`, `incoming`.`high`)" in sql
    assert "JSON_MERGE_PATCH" in sql
    assert "'$._quote_session'" in sql
    assert "TIMESTAMPDIFF(MICROSECOND" in sql
    assert result["ticker"] == "2330.TW"
    assert result["price"] == 1000
    payload = json.loads(params[-1])
    assert "open" not in payload
    assert payload["_quote_session"] == "2026-07-23"


def test_legacy_quote_range_and_book_are_not_reused():
    quote = _deserialize_market_quote({
        "ticker": "2330.TW", "quote_timestamp": "2026-11-30T01:10:00", "price": 2250,
        "high": 2590, "low": 1970, "volume": 220,
        "payload_json": json.dumps({"high": 2295, "low": 2205, "bids": [{"price": 2245}]}),
    })
    assert quote["is_delayed"] is True
    assert quote["quote_timestamp"] == "2026-11-30T01:10:00+00:00"
    assert quote["price"] == 2250
    assert quote["high"] is quote["low"] is quote["volume"] is quote["bids"] is None


def test_verified_session_quote_uses_canonical_extrema_and_precise_event_time():
    stamp = "2026-11-30T01:10:00.123400+00:00"
    quote = _deserialize_market_quote({
        "ticker": "2330.TW", "quote_timestamp": "2026-11-30T01:10:00", "high": 2295, "low": 2205,
        "payload_json": json.dumps({"_quote_session": "2026-11-30", "_quote_event_us": 1,
                                    "quote_timestamp": stamp, "high": 2280}),
    })
    assert quote["quote_timestamp"] == stamp
    assert quote["high"] == 2295
    assert quote["low"] == 2205
    assert "_quote_session" not in quote
