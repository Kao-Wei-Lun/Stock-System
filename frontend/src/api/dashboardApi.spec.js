import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createDashboardApi } from "./dashboardApi";

function jsonResponse(payload, status = 200) {
  return Promise.resolve({
    ok: status >= 200 && status < 300,
    status,
    headers: {
      get(name) {
        return name === "content-type" ? "application/json" : "";
      },
    },
    json: async () => payload,
  });
}

describe("dashboardApi", () => {
  it("lets screener requests wait beyond the ordinary 15 second limit", async () => {
    vi.useFakeTimers();
    globalThis.fetch = vi.fn((_url, options) => new Promise((_resolve, reject) => {
      options.signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
    }));
    const api = createDashboardApi({ requestTimeoutMs: 15000, screenerTimeoutMs: 60000 });
    const work = api.runScreener({ filters: {} });
    const rejection = expect(work).rejects.toMatchObject({ code: "QV_API_TIMEOUT" });
    await vi.advanceTimersByTimeAsync(15001);
    expect(globalThis.fetch.mock.calls[0][1].signal.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(45000);
    await rejection;
    expect(globalThis.fetch).toHaveBeenCalledTimes(1);
    vi.useRealTimers();
  });
  beforeEach(() => {
    globalThis.fetch = vi.fn();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("requests the unified system data-quality snapshot", async () => {
    globalThis.fetch.mockImplementation(() => jsonResponse({ status: "healthy", components: {} }));
    const api = createDashboardApi({ baseUrl: "http://localhost:8001" });

    await api.getSystemDataQuality();

    expect(globalThis.fetch).toHaveBeenCalledWith("http://localhost:8001/api/system/data-quality", {});
  });

  it("creates workspaces with JSON payloads", async () => {
    globalThis.fetch.mockImplementation(() => jsonResponse({ id: 9, name: "Morning Desk" }));
    const api = createDashboardApi({ baseUrl: "http://127.0.0.1:8001/" });

    const payload = {
      name: "Morning Desk",
      chart_layout: "single",
      payload: { drawings: [] },
    };
    const result = await api.createWorkspace(payload);

    expect(result).toEqual({ id: 9, name: "Morning Desk" });
    expect(globalThis.fetch).toHaveBeenCalledWith("http://127.0.0.1:8001/api/workspaces", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  });

  it("builds notification query strings", async () => {
    globalThis.fetch.mockImplementation(() => jsonResponse({ items: [] }));
    const api = createDashboardApi();

    await api.listNotifications({ unreadOnly: true, limit: 20 });

    expect(globalThis.fetch).toHaveBeenCalledWith("/api/notifications?unread_only=true&limit=20", {});
  });

  it("builds alert trigger log query strings", async () => {
    globalThis.fetch.mockImplementation(() => jsonResponse({ items: [] }));
    const api = createDashboardApi();

    await api.listAlertTriggers(7, { limit: 10 });

    expect(globalThis.fetch).toHaveBeenCalledWith("/api/alerts/7/triggers?limit=10", {});
  });

  it("marks notifications as read", async () => {
    globalThis.fetch.mockImplementation(() => jsonResponse({ id: 5, read_at: "2026-03-29T03:00:00+00:00" }));
    const api = createDashboardApi({ baseUrl: "http://localhost:8001" });

    const result = await api.markNotificationRead(5);

    expect(result.read_at).toBe("2026-03-29T03:00:00+00:00");
    expect(globalThis.fetch).toHaveBeenCalledWith("http://localhost:8001/api/notifications/5/read", {
      method: "POST",
    });
  });

  it("requests quote metadata from the quote endpoint", async () => {
    globalThis.fetch.mockImplementation(() =>
      jsonResponse({
        ticker: "AAPL",
        source: "yahoo_finance",
        quote_type: "delayed_snapshot",
        is_delayed: true,
      }),
    );
    const api = createDashboardApi({ baseUrl: "http://localhost:8001" });

    const result = await api.getQuote("AAPL");

    expect(result.quote_type).toBe("delayed_snapshot");
    expect(globalThis.fetch).toHaveBeenCalledWith("http://localhost:8001/api/quote/AAPL", {});
  });

  it("uses the throttled manual quote refresh endpoint", async () => {
    globalThis.fetch.mockImplementation(() =>
      jsonResponse({ ticker: "AAPL", refresh_status: "refreshed" }),
    );
    const api = createDashboardApi({ baseUrl: "http://localhost:8001" });

    const result = await api.refreshQuote("AAPL");

    expect(result.refresh_status).toBe("refreshed");
    expect(globalThis.fetch).toHaveBeenCalledWith(
      "http://localhost:8001/api/quote/AAPL/refresh",
      { method: "POST" },
    );
  });

  it("requests futopt quote and ohlc payloads from dedicated endpoints", async () => {
    globalThis.fetch
      .mockImplementationOnce(() => jsonResponse({ ticker: "TXFE6", is_delayed: false }))
      .mockImplementationOnce(() => jsonResponse({ ticker: "TXFE6", data: [] }));
    const api = createDashboardApi({ baseUrl: "http://localhost:8001" });

    const quote = await api.getFutoptQuote("TXF");
    const ohlc = await api.getFutoptOhlc("TXF", { period: "5d", interval: "5m", refreshMode: "background" });

    expect(quote.ticker).toBe("TXFE6");
    expect(ohlc.ticker).toBe("TXFE6");
    expect(globalThis.fetch).toHaveBeenNthCalledWith(1, "http://localhost:8001/api/futopt/quote/TXF", {});
    expect(globalThis.fetch).toHaveBeenNthCalledWith(2, "http://localhost:8001/api/futopt/ohlc/TXF?period=5d&interval=5m&refresh_mode=background", {});
  });

  it("uses the dedicated blocking futopt sync endpoint for manual refresh", async () => {
    globalThis.fetch.mockImplementation(() => jsonResponse({ requested_symbol: "*TMFF", row_count: 120 }));
    const api = createDashboardApi({ baseUrl: "http://localhost:8001" });

    await api.syncFutoptOhlc("*TMFF", { period: "1d", interval: "1m" });

    expect(globalThis.fetch).toHaveBeenCalledWith(
      "http://localhost:8001/api/futopt/sync/*TMFF?period=1d&interval=1m",
      { method: "POST" },
    );
  });

  it("forwards abort signals for superseded kline requests", async () => {
    globalThis.fetch.mockImplementation(() => jsonResponse({ ticker: "AAPL", data: [] }));
    const api = createDashboardApi();
    const controller = new AbortController();

    await api.getOhlc("AAPL", { period: "1y", interval: "1d", signal: controller.signal });

    expect(globalThis.fetch).toHaveBeenCalledWith(
      "/api/ohlc/AAPL?period=1y&interval=1d",
      { signal: controller.signal },
    );
  });

  it("builds bounded and incremental kline query strings", async () => {
    globalThis.fetch.mockImplementation(() => jsonResponse({ ticker: "AAPL", data: [] }));
    const api = createDashboardApi();

    await api.getOhlc("AAPL", {
      period: "1d", interval: "1m", limit: 400, warmup: 250, since: "2026-07-23T09:30:00+08:00",
    });

    expect(globalThis.fetch).toHaveBeenCalledWith(
      "/api/ohlc/AAPL?period=1d&interval=1m&limit=400&since=2026-07-23T09%3A30%3A00%2B08%3A00&warmup=250",
      {},
    );
  });

  it("builds Fubon market snapshot endpoints", async () => {
    globalThis.fetch
      .mockImplementationOnce(() => jsonResponse({ market: "TSE", data: [] }))
      .mockImplementationOnce(() => jsonResponse({ market: "TSE", data: [] }))
      .mockImplementationOnce(() => jsonResponse({ market: "OTC", data: [] }));
    const api = createDashboardApi({ baseUrl: "http://localhost:8001" });

    await api.getFubonSnapshot("TSE", { refresh: true });
    await api.getFubonMovers("TSE", { direction: "down", change: "percent", limit: 5 });
    await api.getFubonActives("OTC", { trade: "value", limit: 10, refresh: true });

    expect(globalThis.fetch).toHaveBeenNthCalledWith(1, "http://localhost:8001/api/fubon/snapshot/TSE?refresh=true", {});
    expect(globalThis.fetch).toHaveBeenNthCalledWith(2, "http://localhost:8001/api/fubon/movers/TSE?direction=down&change=percent&limit=5", {});
    expect(globalThis.fetch).toHaveBeenNthCalledWith(3, "http://localhost:8001/api/fubon/actives/OTC?trade=value&limit=10&refresh=true", {});
  });

  it("builds TAIFEX structured query endpoints", async () => {
    globalThis.fetch.mockImplementation(() => jsonResponse({ section: "futures", items: [] }));
    const api = createDashboardApi({ baseUrl: "http://localhost:8001" });

    await api.getTaifexStructured("futures", {
      start_date: "2026-03-01",
      end_date: "2026-03-31",
      commodity: "臺股期貨",
      institution: "外資",
      limit: 300,
    });

    expect(globalThis.fetch).toHaveBeenCalledWith(
      "http://localhost:8001/api/taifex/structured/futures?start_date=2026-03-01&end_date=2026-03-31&commodity=%E8%87%BA%E8%82%A1%E6%9C%9F%E8%B2%A8&institution=%E5%A4%96%E8%B3%87&limit=300",
      {},
    );
  });

  it("builds taiwan chip history query endpoints", async () => {
    globalThis.fetch.mockImplementation(() => jsonResponse({ ticker: "2330.TW", series: [] }));
    const api = createDashboardApi({ baseUrl: "http://localhost:8001" });

    await api.getTaiwanChipHistory("2330.TW", { days: 20, refresh: true });

    expect(globalThis.fetch).toHaveBeenCalledWith(
      "http://localhost:8001/api/tw/chips/2330.TW/history?days=20&refresh=true",
      {},
    );
  });

  it("creates persisted backtest runs", async () => {
    globalThis.fetch.mockImplementation(() => jsonResponse({ id: 21, strategy_key: "ma_cross" }));
    const api = createDashboardApi({ baseUrl: "http://localhost:8001" });

    const payload = {
      ticker: "AAPL",
      strategy: "MA 黃金/死亡交叉",
      start: "2024-01-01",
      end: "2024-12-31",
      capital: 100000,
    };
    const result = await api.createBacktestRun(payload);

    expect(result.id).toBe(21);
    expect(globalThis.fetch).toHaveBeenCalledWith("http://localhost:8001/api/backtests/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  });

  it("builds backtest history query strings", async () => {
    globalThis.fetch.mockImplementation(() => jsonResponse({ items: [] }));
    const api = createDashboardApi();

    await api.listBacktestRuns({ ticker: "AAPL", limit: 10 });

    expect(globalThis.fetch).toHaveBeenCalledWith("/api/backtests/runs?ticker=AAPL&limit=10", {});
  });

  it("builds asset tracking endpoints", async () => {
    globalThis.fetch
      .mockImplementationOnce(() => jsonResponse({ items: [] }))
      .mockImplementationOnce(() => jsonResponse({ items: [] }))
      .mockImplementationOnce(() => jsonResponse({ items: [] }))
      .mockImplementationOnce(() => jsonResponse({ base_currency: "TWD", summary: {} }))
      .mockImplementationOnce(() => jsonResponse({ id: 4, name: "Main Broker" }))
      .mockImplementationOnce(() => jsonResponse({ id: 9, ticker: "2330.TW" }))
      .mockImplementationOnce(() => jsonResponse({ id: 11, account_id: 4 }))
      .mockImplementationOnce(() => jsonResponse({ ok: true, snapshot_id: 11 }));
    const api = createDashboardApi();

    await api.listAssetTrades({ ticker: "2330.TW", limit: 12 });
    await api.listAssetCashLedger({ account_id: 3, from: "2026-04-01", to: "2026-04-18", limit: 20 });
    await api.listAssetReconciliation({ account_id: 4, limit: 8 });
    await api.getAssetPortfolioCurrent({ refresh: true, allocation_group_by: "account" });
    await api.createAssetAccount({ name: "Main Broker", base_currency: "TWD" });
    await api.createAssetTrade({
      account_id: 4,
      trade_date: "2026-04-18T09:30:00",
      ticker: "2330.TW",
      side: "buy",
      quantity: 1,
      price: 900,
    });
    await api.createAssetReconciliation({
      account_id: 4,
      snapshot_date: "2026-04-18T15:00:00",
      cash_actual: 99000,
    }, { refresh: false });
    await api.deleteAssetReconciliation(11);

    expect(globalThis.fetch).toHaveBeenNthCalledWith(1, "/api/assets/trades?ticker=2330.TW&limit=12", {});
    expect(globalThis.fetch).toHaveBeenNthCalledWith(2, "/api/assets/cash-ledger?account_id=3&from=2026-04-01&to=2026-04-18&limit=20", {});
    expect(globalThis.fetch).toHaveBeenNthCalledWith(3, "/api/assets/reconciliation?account_id=4&limit=8", {});
    expect(globalThis.fetch).toHaveBeenNthCalledWith(4, "/api/assets/portfolio/current?refresh=true&allocation_group_by=account", {});
    expect(globalThis.fetch).toHaveBeenNthCalledWith(5, "/api/assets/accounts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: "Main Broker", base_currency: "TWD" }),
    });
    expect(globalThis.fetch).toHaveBeenNthCalledWith(6, "/api/assets/trades", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        account_id: 4,
        trade_date: "2026-04-18T09:30:00",
        ticker: "2330.TW",
        side: "buy",
        quantity: 1,
        price: 900,
      }),
    });
    expect(globalThis.fetch).toHaveBeenNthCalledWith(7, "/api/assets/reconciliation?refresh=false", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        account_id: 4,
        snapshot_date: "2026-04-18T15:00:00",
        cash_actual: 99000,
      }),
    });
    expect(globalThis.fetch).toHaveBeenNthCalledWith(8, "/api/assets/reconciliation/11", {
      method: "DELETE",
    });
  });

  it("builds advanced asset tracking endpoints", async () => {
    globalThis.fetch
      .mockImplementationOnce(() => jsonResponse({ items: [] }))
      .mockImplementationOnce(() => jsonResponse({ items: [] }))
      .mockImplementationOnce(() => jsonResponse({ items: [] }))
      .mockImplementationOnce(() => jsonResponse({ range: "1y", summary: {} }))
      .mockImplementationOnce(() => jsonResponse({ items: [] }))
      .mockImplementationOnce(() => jsonResponse({ dry_run: true, items: [] }))
      .mockImplementationOnce(() => jsonResponse({ summary: { entry_count: 0 } }))
      .mockImplementationOnce(() => jsonResponse({ generated_at: "2026-04-19T00:00:00+00:00" }));
    const api = createDashboardApi();

    await api.listAssetPriceOverrides({ ticker: "AAPL", limit: 10 });
    await api.listAssetFxRates({
      from: "2026-04-01",
      to: "2026-04-19",
      from_currency: "USD",
      to_currency: "TWD",
      limit: 30,
      refresh_public: true,
    });
    await api.listAssetAdjustments({ account_id: 4, ticker: "AAPL", limit: 20 });
    await api.getAssetPerformance({ range: "1y", refresh: false });
    await api.getAssetAlertsCurrent({ refresh: true, performance_range: "90d" });
    await api.importAssetTradesCsv({ csv_text: "trade_date,ticker\\n2026-04-18,AAPL", dry_run: true });
    await api.previewAssetJournalImport({ account_id: 4, limit: 20 });
    await api.recomputeAssetTracking({ refresh: true, performance_range: "1y" });

    expect(globalThis.fetch).toHaveBeenNthCalledWith(1, "/api/assets/price-overrides?ticker=AAPL&limit=10", {});
    expect(globalThis.fetch).toHaveBeenNthCalledWith(
      2,
      "/api/assets/fx-rates?from=2026-04-01&to=2026-04-19&from_currency=USD&to_currency=TWD&limit=30&refresh_public=true",
      {},
    );
    expect(globalThis.fetch).toHaveBeenNthCalledWith(3, "/api/assets/adjustments?account_id=4&ticker=AAPL&limit=20", {});
    expect(globalThis.fetch).toHaveBeenNthCalledWith(4, "/api/assets/performance?range=1y&refresh=false", {});
    expect(globalThis.fetch).toHaveBeenNthCalledWith(5, "/api/assets/alerts/current?refresh=true&performance_range=90d", {});
    expect(globalThis.fetch).toHaveBeenNthCalledWith(6, "/api/assets/import/trades-csv", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ csv_text: "trade_date,ticker\\n2026-04-18,AAPL", dry_run: true }),
    });
    expect(globalThis.fetch).toHaveBeenNthCalledWith(7, "/api/assets/journal-import/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ account_id: 4, limit: 20 }),
    });
    expect(globalThis.fetch).toHaveBeenNthCalledWith(8, "/api/assets/recompute", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh: true, performance_range: "1y" }),
    });
  });

  it("creates journal trades with JSON payloads", async () => {
    globalThis.fetch.mockImplementation(() => jsonResponse({ id: 11, ticker: "AAPL" }));
    const api = createDashboardApi();

    await api.createJournalTrade({
      ticker: "AAPL",
      entry_time: "2026-04-01T09:00",
      entry_price: 200,
      size: 10,
    });

    expect(globalThis.fetch).toHaveBeenCalledWith("/api/journal/trades", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ticker: "AAPL",
        entry_time: "2026-04-01T09:00",
        entry_price: 200,
        size: 10,
      }),
    });
  });

  it("manages journal filter presets", async () => {
    globalThis.fetch
      .mockImplementationOnce(() => jsonResponse({ items: [] }))
      .mockImplementationOnce(() => jsonResponse({ id: 4, name: "高風險日" }))
      .mockImplementationOnce(() => jsonResponse({ ok: true, preset_id: 4 }))
      .mockImplementationOnce(() => jsonResponse({ id: 4, use_count: 1 }));
    const api = createDashboardApi();

    await api.listJournalFilterPresets();
    await api.createJournalFilterPreset({
      name: "高風險日",
      scope: "all",
      filters: { tag: "市場:防守控倉" },
    });
    await api.deleteJournalFilterPreset(4);
    await api.markJournalFilterPresetUsed(4);

    expect(globalThis.fetch).toHaveBeenNthCalledWith(1, "/api/journal/presets", {});
    expect(globalThis.fetch).toHaveBeenNthCalledWith(2, "/api/journal/presets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: "高風險日",
        scope: "all",
        filters: { tag: "市場:防守控倉" },
      }),
    });
    expect(globalThis.fetch).toHaveBeenNthCalledWith(3, "/api/journal/presets/4", {
      method: "DELETE",
    });
    expect(globalThis.fetch).toHaveBeenNthCalledWith(4, "/api/journal/presets/4/use", {
      method: "POST",
    });
  });

  it("patches notification read state", async () => {
    globalThis.fetch.mockImplementation(() => jsonResponse({ id: 5, read_at: null }));
    const api = createDashboardApi();

    await api.setNotificationReadState(5, false);

    expect(globalThis.fetch).toHaveBeenCalledWith("/api/notifications/5/read", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ read: false }),
    });
  });

  it("builds event and macro query strings", async () => {
    globalThis.fetch.mockImplementation(() => jsonResponse({ items: [] }));
    const api = createDashboardApi();

    await api.listEventCalendar({ days: 14, limit: 10, refresh: true });
    await api.getMacroDashboard({ refresh: true });

    expect(globalThis.fetch).toHaveBeenNthCalledWith(1, "/api/events/calendar?days=14&limit=10&refresh=true", {});
    expect(globalThis.fetch).toHaveBeenNthCalledWith(2, "/api/market/macro?refresh=true", {});
  });

  it("posts screener runs and manages screener presets", async () => {
    globalThis.fetch
      .mockImplementationOnce(() => jsonResponse({ total: 1, items: [] }))
      .mockImplementationOnce(() => jsonResponse({ id: 3, name: "Momentum" }));
    const api = createDashboardApi();

    await api.runScreener({ filters: { market: "US" } });
    await api.createScreenerPreset({ name: "Momentum", filters: { market: "US" } });

    expect(globalThis.fetch).toHaveBeenNthCalledWith(1, "/api/screener/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filters: { market: "US" } }),
    });
    expect(globalThis.fetch).toHaveBeenNthCalledWith(2, "/api/screener/presets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: "Momentum", filters: { market: "US" } }),
    });
  });

  it("lists and rolls back auditable asset import batches", async () => {
    globalThis.fetch
      .mockImplementationOnce(() => jsonResponse({ items: [{ id: 12, status: "committed" }] }))
      .mockImplementationOnce(() => jsonResponse({ ok: true, batch: { id: 12, status: "rolled_back" } }));
    const api = createDashboardApi();

    await api.listAssetImportBatches({ limit: 20, offset: 0 });
    await api.rollbackAssetImportBatch(12);

    expect(globalThis.fetch).toHaveBeenNthCalledWith(1, "/api/assets/import-batches?limit=20&offset=0", {});
    expect(globalThis.fetch).toHaveBeenNthCalledWith(2, "/api/assets/import-batches/12/rollback", { method: "POST" });
  });
});
