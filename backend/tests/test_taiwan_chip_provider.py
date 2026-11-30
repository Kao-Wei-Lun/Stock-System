from datetime import date

import pytest

import taiwan_chip_provider as provider_module
from taiwan_chip_provider import TaiwanChipProvider, build_taiwan_chip_summary


class StubResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")
        return None

    def json(self):
        return self._payload


class StubSession:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code
        self.headers = {}

    def get(self, *_args, **_kwargs):
        return StubResponse(self.payload, status_code=self.status_code)


def test_official_market_does_not_depend_on_remote_symbol_directory(monkeypatch):
    def unexpected_lookup(code): raise AssertionError('Official rows must not query FinMind')
    monkeypatch.setattr(provider_module, 'resolve_taiwan_ticker', unexpected_lookup)
    provider = TaiwanChipProvider(session=StubSession({}))
    fields = ['security_code', 'security_name', 'institutional_net']
    row = ['2330', '台積電', '100']
    assert provider._build_snapshot_from_row(row, fields, '2026-10-15', 'current')['ticker'] == '2330.TW'
    assert provider._build_snapshot_from_row(row, fields, '2026-10-15', 'current',
        source='tpex_3itrade_hedge', default_suffix='TWO')['ticker'] == '2330.TWO'


@pytest.mark.anyio
async def test_strict_chip_sync_saves_partial_but_does_not_claim_complete(monkeypatch):
    async def counts(day): return {}
    saved = []
    async def save(rows): saved.extend(rows)
    monkeypatch.setattr(provider_module.db, 'get_taiwan_chip_snapshot_source_counts', counts)
    monkeypatch.setattr(provider_module.db, 'upsert_taiwan_chip_snapshots', save)
    provider = TaiwanChipProvider(session=StubSession({}))
    monkeypatch.setattr(provider, '_fetch_sources_sync', lambda *args: {
        'twse': {'snapshots': [{'ticker': '2330.TW'}]}, 'tpex': {'snapshots': []}})
    with pytest.raises(RuntimeError, match='incomplete'):
        await provider.ensure_daily_snapshot('2026-10-15', allow_fallback=False)
    assert saved == [{'ticker': '2330.TW'}]


def test_taiwan_chip_provider_parses_current_t86_format(monkeypatch):
    monkeypatch.setattr(provider_module, "resolve_taiwan_ticker", lambda code: f"{code}.TW")
    payload = {
        "stat": "OK",
        "date": "20260410",
        "fields": [
            "\u8b49\u5238\u4ee3\u865f",
            "\u8b49\u5238\u540d\u7a31",
            "\u5916\u9678\u8cc7\u8cb7\u9032\u80a1\u6578(\u4e0d\u542b\u5916\u8cc7\u81ea\u71df\u5546)",
            "\u5916\u9678\u8cc7\u8ce3\u51fa\u80a1\u6578(\u4e0d\u542b\u5916\u8cc7\u81ea\u71df\u5546)",
            "\u5916\u9678\u8cc7\u8cb7\u8ce3\u8d85\u80a1\u6578(\u4e0d\u542b\u5916\u8cc7\u81ea\u71df\u5546)",
            "\u5916\u8cc7\u81ea\u71df\u5546\u8cb7\u9032\u80a1\u6578",
            "\u5916\u8cc7\u81ea\u71df\u5546\u8ce3\u51fa\u80a1\u6578",
            "\u5916\u8cc7\u81ea\u71df\u5546\u8cb7\u8ce3\u8d85\u80a1\u6578",
            "\u6295\u4fe1\u8cb7\u9032\u80a1\u6578",
            "\u6295\u4fe1\u8ce3\u51fa\u80a1\u6578",
            "\u6295\u4fe1\u8cb7\u8ce3\u8d85\u80a1\u6578",
            "\u81ea\u71df\u5546\u8cb7\u8ce3\u8d85\u80a1\u6578",
            "\u81ea\u71df\u5546\u8cb7\u9032\u80a1\u6578(\u81ea\u884c\u8cb7\u8ce3)",
            "\u81ea\u71df\u5546\u8ce3\u51fa\u80a1\u6578(\u81ea\u884c\u8cb7\u8ce3)",
            "\u81ea\u71df\u5546\u8cb7\u8ce3\u8d85\u80a1\u6578(\u81ea\u884c\u8cb7\u8ce3)",
            "\u81ea\u71df\u5546\u8cb7\u9032\u80a1\u6578(\u907f\u96aa)",
            "\u81ea\u71df\u5546\u8ce3\u51fa\u80a1\u6578(\u907f\u96aa)",
            "\u81ea\u71df\u5546\u8cb7\u8ce3\u8d85\u80a1\u6578(\u907f\u96aa)",
            "\u4e09\u5927\u6cd5\u4eba\u8cb7\u8ce3\u8d85\u80a1\u6578",
        ],
        "data": [
            [
                "2330",
                "\u53f0\u7a4d\u96fb",
                "1,000",
                "900",
                "100",
                "20",
                "10",
                "10",
                "50",
                "30",
                "20",
                "40",
                "60",
                "50",
                "10",
                "100",
                "80",
                "20",
                "170",
            ]
        ],
    }

    provider = TaiwanChipProvider(session=StubSession(payload))
    result = provider._fetch_daily_snapshot_sync(date(2026, 4, 10))

    assert result["format_version"] == "current"
    assert len(result["snapshots"]) == 1
    snapshot = result["snapshots"][0]
    assert snapshot["ticker"] == "2330.TW"
    assert snapshot["foreign_net_buy_sell"] == 110
    assert snapshot["investment_trust_net_buy_sell"] == 20
    assert snapshot["dealer_net_buy_sell"] == 40
    assert snapshot["institutional_net_buy_sell"] == 170
    assert snapshot["summary"]["bias"] == "bullish"
    assert snapshot["summary"]["signals"][0]["label"] == "\u4e09\u5927\u6cd5\u4eba\u5408\u8a08"

    from unittest.mock import Mock
    import requests

    provider._session.get = Mock(side_effect=[requests.Timeout(), StubResponse(payload)])
    recovered = provider._fetch_daily_snapshot_sync(date(2026, 4, 10))
    assert recovered['snapshots'] == result['snapshots']
    assert [call.args[0] for call in provider._session.get.call_args_list] == [
        provider_module.TWSE_T86_URL, provider_module.TWSE_T86_BACKUP_URL,
    ]


def test_taiwan_chip_provider_parses_legacy_t86_format(monkeypatch):
    monkeypatch.setattr(provider_module, "resolve_taiwan_ticker", lambda code: f"{code}.TW")
    payload = {
        "stat": "OK",
        "date": "20120502",
        "fields": [
            "\u8b49\u5238\u4ee3\u865f",
            "\u8b49\u5238\u540d\u7a31",
            "\u5916\u8cc7\u8cb7\u9032\u80a1\u6578",
            "\u5916\u8cc7\u8ce3\u51fa\u80a1\u6578",
            "\u5916\u8cc7\u8cb7\u8ce3\u8d85\u80a1\u6578",
            "\u6295\u4fe1\u8cb7\u9032\u80a1\u6578",
            "\u6295\u4fe1\u8ce3\u51fa\u80a1\u6578",
            "\u6295\u4fe1\u8cb7\u8ce3\u8d85\u80a1\u6578",
            "\u81ea\u71df\u5546\u8cb7\u8ce3\u8d85\u80a1\u6578",
            "\u81ea\u71df\u5546\u8cb7\u9032\u80a1\u6578",
            "\u81ea\u71df\u5546\u8ce3\u51fa\u80a1\u6578",
            "\u4e09\u5927\u6cd5\u4eba\u8cb7\u8ce3\u8d85\u80a1\u6578",
        ],
        "data": [
            [
                "2303",
                "\u806f\u96fb",
                "46,911,000",
                "28,499,762",
                "18,411,238",
                "5,707,000",
                "0",
                "5,707,000",
                "646,000",
                "648,000",
                "2,000",
                "24,764,238",
            ]
        ],
    }

    provider = TaiwanChipProvider(session=StubSession(payload))
    result = provider._fetch_daily_snapshot_sync(date(2012, 5, 2))

    assert result["format_version"] == "legacy"
    snapshot = result["snapshots"][0]
    assert snapshot["ticker"] == "2303.TW"
    assert snapshot["foreign_net_buy_sell"] == 18411238
    assert snapshot["investment_trust_net_buy_sell"] == 5707000
    assert snapshot["dealer_net_buy_sell"] == 646000
    assert snapshot["institutional_net_buy_sell"] == 24764238
    assert snapshot["summary"]["bias"] == "bullish"


def test_taiwan_chip_provider_parses_tpex_json_format(monkeypatch):
    monkeypatch.setattr(provider_module, "resolve_taiwan_ticker", lambda code: {"6488": "6488.TWO"}.get(code))
    payload = {
        "stat": "ok",
        "tables": [
            {
                "date": "115/04/10",
                "fields": ["\u4ee3\u865f", "\u540d\u7a31"],
                "data": [
                    [
                        "6488",
                        "\u74b0\u7403\u6676",
                        "1,200",
                        "900",
                        "300",
                        "10",
                        "5",
                        "5",
                        "1,210",
                        "905",
                        "305",
                        "80",
                        "20",
                        "60",
                        "40",
                        "10",
                        "30",
                        "90",
                        "40",
                        "50",
                        "130",
                        "50",
                        "80",
                        "445",
                    ]
                ],
            }
        ],
    }

    provider = TaiwanChipProvider(session=StubSession(payload))
    result = provider._fetch_tpex_daily_snapshot_sync(date(2026, 4, 10))

    assert result["format_version"] == "current"
    assert len(result["snapshots"]) == 1
    snapshot = result["snapshots"][0]
    assert snapshot["ticker"] == "6488.TWO"
    assert snapshot["source"] == "tpex_3itrade_hedge"
    assert snapshot["foreign_net_buy_sell"] == 305
    assert snapshot["investment_trust_net_buy_sell"] == 60
    assert snapshot["dealer_net_buy_sell"] == 80
    assert snapshot["institutional_net_buy_sell"] == 445
    assert snapshot["summary"]["bias"] == "bullish"
    wrong_day = provider._fetch_tpex_daily_snapshot_sync(date(2026, 4, 13))
    assert wrong_day['snapshots'] == [] and wrong_day['status'] == 'date_mismatch'


@pytest.mark.anyio
async def test_retry_fetches_only_missing_market_and_reports_its_failure(monkeypatch):
    from unittest.mock import AsyncMock, Mock
    import requests

    provider = TaiwanChipProvider(session=StubSession({}))
    saved = AsyncMock()
    monkeypatch.setattr(provider_module.db, 'get_taiwan_chip_snapshot_source_counts',
                        AsyncMock(return_value={'twse_t86': 1000}))
    monkeypatch.setattr(provider_module.db, 'upsert_taiwan_chip_snapshots', saved)
    twse = Mock()
    tpex = Mock(side_effect=[
        requests.Timeout('sensitive upstream request detail'),
        {'snapshots': [{'ticker': '6488.TWO'}], 'format_version': 'current'},
    ])
    monkeypatch.setattr(provider, '_fetch_daily_snapshot_sync', twse)
    monkeypatch.setattr(provider, '_fetch_tpex_daily_snapshot_sync', tpex)
    with pytest.raises(RuntimeError, match='tpex=Timeout'):
        await provider.ensure_daily_snapshot('2026-11-25', allow_fallback=False)
    result = await provider.ensure_daily_snapshot('2026-11-25', allow_fallback=False)
    assert result['source_status'] == {'twse': 'stored', 'tpex': 'synced'}
    assert result['source_counts'] == {'twse_t86': 1000, 'tpex_3itrade_hedge': 1}
    twse.assert_not_called()
    saved.assert_awaited_once()


@pytest.mark.anyio
async def test_chip_writes_use_bounded_statements_in_one_transaction():
    from contextlib import asynccontextmanager
    from repositories.taiwan_chip import TaiwanChipMixin

    class Db(TaiwanChipMixin):
        entered = False
        statements = []

        @asynccontextmanager
        async def transaction(self):
            assert not self.entered
            self.entered = True
            try:
                yield
            finally:
                self.entered = False

        async def _execute(self, sql, params):
            assert self.entered
            self.statements.append((sql.count('%s'), len(params)))

    db = Db()
    rows = [{'ticker': '2330.TW', 'market': 'TSE', 'snapshot_date': '2026-11-25', 'source': 'twse_t86'}] * 101
    assert await db.upsert_taiwan_chip_snapshots(rows) == 101
    assert db.statements == [(1300, 1300), (13, 13)]


@pytest.mark.anyio
async def test_taiwan_chip_provider_rejects_dates_before_t86_earliest():
    provider = TaiwanChipProvider(session=StubSession({"stat": "OK", "fields": [], "data": []}))

    with pytest.raises(ValueError, match="earliest date is 2012-05-02"):
        await provider.ensure_daily_snapshot("2012-05-01")


@pytest.mark.anyio
async def test_taiwan_chip_provider_allows_pre_2012_tpex_requests(monkeypatch):
    monkeypatch.setattr(provider_module, "resolve_taiwan_ticker", lambda code: f"{code}.TWO")

    class MultiPayloadSession:
        def __init__(self):
            self.headers = {}

        def get(self, url, *args, **kwargs):
            if "3itrade_hedge_result.php" in url:
                return StubResponse(
                    {
                        "stat": "ok",
                        "tables": [
                            {
                                "date": "101/05/01",
                                "fields": ["\u4ee3\u865f", "\u540d\u7a31"],
                                "data": [
                                    [
                                        "6488",
                                        "\u74b0\u7403\u6676",
                                        "100",
                                        "50",
                                        "50",
                                        "0",
                                        "0",
                                        "0",
                                        "100",
                                        "50",
                                        "50",
                                        "0",
                                        "0",
                                        "0",
                                        "0",
                                        "0",
                                        "0",
                                        "0",
                                        "0",
                                        "0",
                                        "0",
                                        "0",
                                        "0",
                                        "50",
                                    ]
                                ],
                            }
                        ],
                    }
                )
            return StubResponse({"stat": "OK", "fields": [], "data": []})

    async def get_taiwan_chip_snapshot_source_counts(_snapshot_date):
        return {}

    async def upsert_taiwan_chip_snapshots(items):
        return len(items)

    async def get_latest_taiwan_chip_snapshot_date(on_or_before=None):
        return None

    async def get_taiwan_chip_snapshot_count(snapshot_date):
        return 0

    monkeypatch.setattr(provider_module.db, "get_taiwan_chip_snapshot_source_counts", get_taiwan_chip_snapshot_source_counts)
    monkeypatch.setattr(provider_module.db, "upsert_taiwan_chip_snapshots", upsert_taiwan_chip_snapshots)
    monkeypatch.setattr(provider_module.db, "get_latest_taiwan_chip_snapshot_date", get_latest_taiwan_chip_snapshot_date)
    monkeypatch.setattr(provider_module.db, "get_taiwan_chip_snapshot_count", get_taiwan_chip_snapshot_count)

    provider = TaiwanChipProvider(session=MultiPayloadSession())
    result = await provider.ensure_daily_snapshot("2012-05-01", sources=("tpex",), allow_fallback=False)

    assert result["resolved_date"] == "2012-05-01"
    assert result["row_count"] == 1


def test_build_taiwan_chip_summary_uses_official_signals_when_available():
    summary = build_taiwan_chip_summary(
        {
            "ticker": "2330.TW",
            "snapshot_date": "2026-04-10",
            "source": "twse_t86",
            "foreign_net_buy_sell": 110,
            "investment_trust_net_buy_sell": 20,
            "dealer_net_buy_sell": -15,
            "institutional_net_buy_sell": 115,
        }
    )

    assert summary["bias"] == "bullish"
    assert [signal["label"] for signal in summary["signals"]] == [
        "\u4e09\u5927\u6cd5\u4eba\u5408\u8a08",
        "\u5916\u8cc7",
        "\u6295\u4fe1",
        "\u81ea\u71df\u5546",
    ]


@pytest.mark.anyio
async def test_taiwan_chip_provider_raises_when_official_sources_are_unavailable(monkeypatch):
    async def get_taiwan_chip_snapshot(_ticker, _snapshot_date=None, **_kwargs):
        return None

    async def get_taiwan_chip_snapshot_source_counts(_snapshot_date):
        return {}

    async def get_latest_taiwan_chip_snapshot_date(on_or_before=None):
        return None

    async def get_taiwan_chip_snapshot_count(_snapshot_date):
        return 0

    monkeypatch.setattr(provider_module.db, "get_taiwan_chip_snapshot", get_taiwan_chip_snapshot)
    monkeypatch.setattr(provider_module.db, "get_taiwan_chip_snapshot_source_counts", get_taiwan_chip_snapshot_source_counts)
    monkeypatch.setattr(provider_module.db, "get_latest_taiwan_chip_snapshot_date", get_latest_taiwan_chip_snapshot_date)
    monkeypatch.setattr(provider_module.db, "get_taiwan_chip_snapshot_count", get_taiwan_chip_snapshot_count)

    provider = TaiwanChipProvider(session=StubSession({"stat": "OK", "fields": [], "data": []}))
    with pytest.raises(RuntimeError, match="twse=empty"):
        await provider.sync_ticker_snapshot("2330.TW", target_date="2026-04-10", force_refresh=True)
