import { fetchWithPolicy } from "../utils/requestPolicy";

function normalizeBaseUrl(baseUrl = "") {
  return String(baseUrl || "").replace(/\/$/, "");
}

function buildJsonRequest(method, body) {
  return {
    method,
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  };
}

export function createDashboardApi({
  baseUrl = "",
  requestTimeoutMs = import.meta.env.MODE === "test" ? 0 : 15_000,
  requestRetries = import.meta.env.MODE === "test" ? 0 : 1,
  screenerTimeoutMs = import.meta.env.MODE === "test" ? 0 : 60_000,
} = {}) {
  const normalizedBaseUrl = normalizeBaseUrl(baseUrl);

  async function request(path, options = {}) {
    const {
      timeoutMs = requestTimeoutMs,
      retries = requestRetries,
      ...fetchOptions
    } = options;
    const response = await fetchWithPolicy(`${normalizedBaseUrl}${path}`, fetchOptions, {
      timeoutMs,
      retries,
    });
    const contentType = response.headers?.get?.("content-type") || "";
    const payload = contentType.includes("application/json") ? await response.json() : null;
    if (!response.ok) {
      const error = new Error(payload?.detail || `HTTP ${response.status}`);
      error.status = response.status;
      throw error;
    }
    return payload;
  }

  return {
    getSystemDataQuality() {
      return request("/api/system/data-quality");
    },
    searchSymbols(query) {
      return request(`/api/search?q=${encodeURIComponent(query)}`);
    },
    getOhlc(ticker, options = {}) {
      const params = new URLSearchParams();
      if (options.period) params.set("period", String(options.period));
      if (options.interval) params.set("interval", String(options.interval));
      if (options.limit != null) params.set("limit", String(options.limit));
      if (options.since) params.set("since", String(options.since));
      if (options.warmup != null) params.set("warmup", String(options.warmup));
      const query = params.toString();
      return request(`/api/ohlc/${encodeURIComponent(ticker)}${query ? `?${query}` : ""}`, {
        ...(options.signal ? { signal: options.signal } : {}),
      });
    },
    getFutoptOhlc(ticker, options = {}) {
      const params = new URLSearchParams();
      if (options.period) params.set("period", String(options.period));
      if (options.interval) params.set("interval", String(options.interval));
      if (options.refreshMode) params.set("refresh_mode", String(options.refreshMode));
      if (options.refresh != null) params.set("refresh", String(Boolean(options.refresh)));
      if (options.session) params.set("session", String(options.session));
      if (options.limit != null) params.set("limit", String(options.limit));
      if (options.since) params.set("since", String(options.since));
      if (options.warmup != null) params.set("warmup", String(options.warmup));
      const query = params.toString();
      return request(`/api/futopt/ohlc/${encodeURIComponent(ticker)}${query ? `?${query}` : ""}`, {
        ...(options.signal ? { signal: options.signal } : {}),
      });
    },
    syncFutoptOhlc(ticker, options = {}) {
      const params = new URLSearchParams();
      if (options.period) params.set("period", String(options.period));
      if (options.interval) params.set("interval", String(options.interval));
      const query = params.toString();
      return request(`/api/futopt/sync/${encodeURIComponent(ticker)}${query ? `?${query}` : ""}`, { method: "POST" });
    },
    getFubonSnapshot(market, options = {}) {
      const params = new URLSearchParams();
      if (options.refresh) params.set("refresh", "true");
      const query = params.toString();
      return request(`/api/fubon/snapshot/${encodeURIComponent(market)}${query ? `?${query}` : ""}`);
    },
    getFubonSnapshotSummary(market, options = {}) {
      const params = new URLSearchParams();
      if (options.refresh) params.set("refresh", "true");
      const query = params.toString();
      return request(`/api/fubon/snapshot/${encodeURIComponent(market)}/summary${query ? `?${query}` : ""}`);
    },
    getFubonMovers(market, options = {}) {
      const params = new URLSearchParams();
      if (options.direction) params.set("direction", String(options.direction));
      if (options.change) params.set("change", String(options.change));
      if (options.limit != null) params.set("limit", String(options.limit));
      if (options.refresh) params.set("refresh", "true");
      const query = params.toString();
      return request(`/api/fubon/movers/${encodeURIComponent(market)}${query ? `?${query}` : ""}`);
    },
    getFubonActives(market, options = {}) {
      const params = new URLSearchParams();
      if (options.trade) params.set("trade", String(options.trade));
      if (options.limit != null) params.set("limit", String(options.limit));
      if (options.refresh) params.set("refresh", "true");
      const query = params.toString();
      return request(`/api/fubon/actives/${encodeURIComponent(market)}${query ? `?${query}` : ""}`);
    },
    listWatchlist() {
      return request("/api/watchlist");
    },
    listWatchlistMetadata() {
      return request("/api/watchlist/metadata");
    },
    createWatchlistGroup(payload) {
      return request("/api/watchlist/groups", buildJsonRequest("POST", payload));
    },
    updateWatchlistGroup(groupId, payload) {
      return request(`/api/watchlist/groups/${groupId}`, buildJsonRequest("PATCH", payload));
    },
    deleteWatchlistGroup(groupId) {
      return request(`/api/watchlist/groups/${groupId}`, { method: "DELETE" });
    },
    createWatchlistItem(payload) {
      return request("/api/watchlist/items", buildJsonRequest("POST", payload));
    },
    deleteWatchlistItem(itemId) {
      return request(`/api/watchlist/items/${itemId}`, { method: "DELETE" });
    },
    reorderWatchlistItems(groupId, itemIds) {
      return request(`/api/watchlist/groups/${groupId}/items/order`, buildJsonRequest("PUT", {
        item_ids: itemIds,
      }));
    },
    listWorkspaces() {
      return request("/api/workspaces");
    },
    getWorkspace(workspaceId) {
      return request(`/api/workspaces/${workspaceId}`);
    },
    createWorkspace(payload) {
      return request("/api/workspaces", buildJsonRequest("POST", payload));
    },
    updateWorkspace(workspaceId, payload) {
      return request(`/api/workspaces/${workspaceId}`, buildJsonRequest("PUT", payload));
    },
    deleteWorkspace(workspaceId) {
      return request(`/api/workspaces/${workspaceId}`, { method: "DELETE" });
    },
    listAlerts() {
      return request("/api/alerts");
    },
    createAlert(payload) {
      return request("/api/alerts", buildJsonRequest("POST", payload));
    },
    updateAlert(alertId, payload) {
      return request(`/api/alerts/${alertId}`, buildJsonRequest("PATCH", payload));
    },
    listAlertTriggers(alertId, options = {}) {
      const params = new URLSearchParams();
      if (options.limit != null) params.set("limit", String(options.limit));
      const query = params.toString();
      return request(`/api/alerts/${alertId}/triggers${query ? `?${query}` : ""}`);
    },
    deleteAlert(alertId) {
      return request(`/api/alerts/${alertId}`, { method: "DELETE" });
    },
    listNotifications(options = {}) {
      const params = new URLSearchParams();
      if (options.unreadOnly) params.set("unread_only", "true");
      if (options.limit != null) params.set("limit", String(options.limit));
      const query = params.toString();
      return request(`/api/notifications${query ? `?${query}` : ""}`);
    },
    markNotificationRead(notificationId) {
      return request(`/api/notifications/${notificationId}/read`, { method: "POST" });
    },
    setNotificationReadState(notificationId, read) {
      return request(`/api/notifications/${notificationId}/read`, buildJsonRequest("PATCH", { read }));
    },
    listJournalTrades(options = {}) {
      const params = new URLSearchParams();
      if (options.ticker) params.set("ticker", String(options.ticker));
      if (options.market) params.set("market", String(options.market));
      if (options.strategy_code) params.set("strategy_code", String(options.strategy_code));
      if (options.tag) params.set("tag", String(options.tag));
      if (options.search) params.set("search", String(options.search));
      if (options.limit != null) params.set("limit", String(options.limit));
      const query = params.toString();
      return request(`/api/journal/trades${query ? `?${query}` : ""}`);
    },
    getJournalTrade(entryId) {
      return request(`/api/journal/trades/${entryId}`);
    },
    listJournalFilterPresets() {
      return request("/api/journal/presets");
    },
    createJournalFilterPreset(payload) {
      return request("/api/journal/presets", buildJsonRequest("POST", payload));
    },
    updateJournalFilterPreset(presetId, payload) {
      return request(`/api/journal/presets/${presetId}`, buildJsonRequest("PUT", payload));
    },
    deleteJournalFilterPreset(presetId) {
      return request(`/api/journal/presets/${presetId}`, { method: "DELETE" });
    },
    markJournalFilterPresetUsed(presetId) {
      return request(`/api/journal/presets/${presetId}/use`, { method: "POST" });
    },
    createJournalTrade(payload) {
      return request("/api/journal/trades", buildJsonRequest("POST", payload));
    },
    updateJournalTrade(entryId, payload) {
      return request(`/api/journal/trades/${entryId}`, buildJsonRequest("PATCH", payload));
    },
    deleteJournalTrade(entryId) {
      return request(`/api/journal/trades/${entryId}`, { method: "DELETE" });
    },
    getJournalTradeStats(options = {}) {
      const params = new URLSearchParams();
      if (options.ticker) params.set("ticker", String(options.ticker));
      if (options.market) params.set("market", String(options.market));
      if (options.strategy_code) params.set("strategy_code", String(options.strategy_code));
      if (options.tag) params.set("tag", String(options.tag));
      if (options.search) params.set("search", String(options.search));
      const query = params.toString();
      return request(`/api/journal/trades/stats${query ? `?${query}` : ""}`);
    },
    listBacktestStrategies() {
      return request("/api/backtests/strategies");
    },
    listBacktestRuns(options = {}) {
      const params = new URLSearchParams();
      if (options.ticker) params.set("ticker", String(options.ticker));
      if (options.limit != null) params.set("limit", String(options.limit));
      const query = params.toString();
      return request(`/api/backtests/runs${query ? `?${query}` : ""}`);
    },
    getBacktestRun(runId) {
      return request(`/api/backtests/runs/${runId}`);
    },
    createBacktestRun(payload) {
      return request("/api/backtests/runs", buildJsonRequest("POST", payload));
    },
    listAssetAccounts() {
      return request("/api/assets/accounts");
    },
    createAssetAccount(payload) {
      return request("/api/assets/accounts", buildJsonRequest("POST", payload));
    },
    updateAssetAccount(accountId, payload) {
      return request(`/api/assets/accounts/${accountId}`, buildJsonRequest("PATCH", payload));
    },
    deleteAssetAccount(accountId) {
      return request(`/api/assets/accounts/${accountId}`, { method: "DELETE" });
    },
    listAssetCashLedger(options = {}) {
      const params = new URLSearchParams();
      if (options.account_id != null) params.set("account_id", String(options.account_id));
      if (options.from) params.set("from", String(options.from));
      if (options.to) params.set("to", String(options.to));
      if (options.limit != null) params.set("limit", String(options.limit));
      const query = params.toString();
      return request(`/api/assets/cash-ledger${query ? `?${query}` : ""}`);
    },
    createAssetCashEntry(payload) {
      return request("/api/assets/cash-ledger", buildJsonRequest("POST", payload));
    },
    updateAssetCashEntry(entryId, payload) {
      return request(`/api/assets/cash-ledger/${entryId}`, buildJsonRequest("PATCH", payload));
    },
    deleteAssetCashEntry(entryId) {
      return request(`/api/assets/cash-ledger/${entryId}`, { method: "DELETE" });
    },
    listAssetTrades(options = {}) {
      const params = new URLSearchParams();
      if (options.account_id != null) params.set("account_id", String(options.account_id));
      if (options.ticker) params.set("ticker", String(options.ticker));
      if (options.from) params.set("from", String(options.from));
      if (options.to) params.set("to", String(options.to));
      if (options.limit != null) params.set("limit", String(options.limit));
      const query = params.toString();
      return request(`/api/assets/trades${query ? `?${query}` : ""}`);
    },
    createAssetTrade(payload) {
      return request("/api/assets/trades", buildJsonRequest("POST", payload));
    },
    updateAssetTrade(entryId, payload) {
      return request(`/api/assets/trades/${entryId}`, buildJsonRequest("PATCH", payload));
    },
    deleteAssetTrade(entryId) {
      return request(`/api/assets/trades/${entryId}`, { method: "DELETE" });
    },
    listAssetReconciliation(options = {}) {
      const params = new URLSearchParams();
      if (options.account_id != null) params.set("account_id", String(options.account_id));
      if (options.limit != null) params.set("limit", String(options.limit));
      const query = params.toString();
      return request(`/api/assets/reconciliation${query ? `?${query}` : ""}`);
    },
    createAssetReconciliation(payload, options = {}) {
      const params = new URLSearchParams();
      if (options.refresh != null) params.set("refresh", String(Boolean(options.refresh)));
      const query = params.toString();
      return request(`/api/assets/reconciliation${query ? `?${query}` : ""}`, buildJsonRequest("POST", payload));
    },
    deleteAssetReconciliation(snapshotId) {
      return request(`/api/assets/reconciliation/${snapshotId}`, { method: "DELETE" });
    },
    listAssetPriceOverrides(options = {}) {
      const params = new URLSearchParams();
      if (options.account_id != null) params.set("account_id", String(options.account_id));
      if (options.ticker) params.set("ticker", String(options.ticker));
      if (options.limit != null) params.set("limit", String(options.limit));
      const query = params.toString();
      return request(`/api/assets/price-overrides${query ? `?${query}` : ""}`);
    },
    createAssetPriceOverride(payload) {
      return request("/api/assets/price-overrides", buildJsonRequest("POST", payload));
    },
    updateAssetPriceOverride(overrideId, payload) {
      return request(`/api/assets/price-overrides/${overrideId}`, buildJsonRequest("PATCH", payload));
    },
    deleteAssetPriceOverride(overrideId) {
      return request(`/api/assets/price-overrides/${overrideId}`, { method: "DELETE" });
    },
    listAssetFxRates(options = {}) {
      const params = new URLSearchParams();
      if (options.from) params.set("from", String(options.from));
      if (options.to) params.set("to", String(options.to));
      if (options.from_currency) params.set("from_currency", String(options.from_currency));
      if (options.to_currency) params.set("to_currency", String(options.to_currency));
      if (options.limit != null) params.set("limit", String(options.limit));
      if (options.refresh_public != null) params.set("refresh_public", options.refresh_public ? "true" : "false");
      const query = params.toString();
      return request(`/api/assets/fx-rates${query ? `?${query}` : ""}`);
    },
    createAssetFxRate(payload) {
      return request("/api/assets/fx-rates", buildJsonRequest("POST", payload));
    },
    updateAssetFxRate(fxRateId, payload) {
      return request(`/api/assets/fx-rates/${fxRateId}`, buildJsonRequest("PATCH", payload));
    },
    deleteAssetFxRate(fxRateId) {
      return request(`/api/assets/fx-rates/${fxRateId}`, { method: "DELETE" });
    },
    listAssetAdjustments(options = {}) {
      const params = new URLSearchParams();
      if (options.account_id != null) params.set("account_id", String(options.account_id));
      if (options.ticker) params.set("ticker", String(options.ticker));
      if (options.from) params.set("from", String(options.from));
      if (options.to) params.set("to", String(options.to));
      if (options.limit != null) params.set("limit", String(options.limit));
      const query = params.toString();
      return request(`/api/assets/adjustments${query ? `?${query}` : ""}`);
    },
    createAssetAdjustment(payload) {
      return request("/api/assets/adjustments", buildJsonRequest("POST", payload));
    },
    updateAssetAdjustment(adjustmentId, payload) {
      return request(`/api/assets/adjustments/${adjustmentId}`, buildJsonRequest("PATCH", payload));
    },
    deleteAssetAdjustment(adjustmentId) {
      return request(`/api/assets/adjustments/${adjustmentId}`, { method: "DELETE" });
    },
    importAssetTradesCsv(payload) {
      return request("/api/assets/import/trades-csv", buildJsonRequest("POST", payload));
    },
    importAssetCashCsv(payload) {
      return request("/api/assets/import/cash-csv", buildJsonRequest("POST", payload));
    },
    listAssetImportBatches(options = {}) {
      const params = new URLSearchParams();
      if (options.limit != null) params.set("limit", String(options.limit));
      if (options.offset != null) params.set("offset", String(options.offset));
      const query = params.toString();
      return request(`/api/assets/import-batches${query ? `?${query}` : ""}`);
    },
    rollbackAssetImportBatch(batchId) {
      return request(`/api/assets/import-batches/${batchId}/rollback`, { method: "POST" });
    },
    previewAssetJournalImport(payload) {
      return request("/api/assets/journal-import/preview", buildJsonRequest("POST", payload));
    },
    importAssetJournal(payload) {
      return request("/api/assets/journal-import", buildJsonRequest("POST", payload));
    },
    recomputeAssetTracking(payload) {
      return request("/api/assets/recompute", buildJsonRequest("POST", payload));
    },
    getAssetAlertsCurrent(options = {}) {
      const params = new URLSearchParams();
      if (options.refresh != null) params.set("refresh", String(Boolean(options.refresh)));
      if (options.performance_range) params.set("performance_range", String(options.performance_range));
      const query = params.toString();
      return request(`/api/assets/alerts/current${query ? `?${query}` : ""}`);
    },
    getAssetPerformance(options = {}) {
      const params = new URLSearchParams();
      if (options.range) params.set("range", String(options.range));
      if (options.refresh != null) params.set("refresh", String(Boolean(options.refresh)));
      const query = params.toString();
      return request(`/api/assets/performance${query ? `?${query}` : ""}`);
    },
    getAssetPortfolioCurrent(options = {}) {
      const params = new URLSearchParams();
      if (options.refresh != null) params.set("refresh", String(Boolean(options.refresh)));
      if (options.allocation_group_by) params.set("allocation_group_by", String(options.allocation_group_by));
      const query = params.toString();
      return request(`/api/assets/portfolio/current${query ? `?${query}` : ""}`);
    },
    getAssetSummaryCurrent(options = {}) {
      const params = new URLSearchParams();
      if (options.refresh != null) params.set("refresh", String(Boolean(options.refresh)));
      const query = params.toString();
      return request(`/api/assets/summary/current${query ? `?${query}` : ""}`);
    },
    getAssetAllocationCurrent(options = {}) {
      const params = new URLSearchParams();
      if (options.refresh != null) params.set("refresh", String(Boolean(options.refresh)));
      if (options.group_by) params.set("group_by", String(options.group_by));
      const query = params.toString();
      return request(`/api/assets/allocation/current${query ? `?${query}` : ""}`);
    },
    getAssetContributorsCurrent(options = {}) {
      const params = new URLSearchParams();
      if (options.refresh != null) params.set("refresh", String(Boolean(options.refresh)));
      if (options.limit != null) params.set("limit", String(options.limit));
      const query = params.toString();
      return request(`/api/assets/contributors/current${query ? `?${query}` : ""}`);
    },
    getAssetHoldingsCurrent(options = {}) {
      const params = new URLSearchParams();
      if (options.refresh != null) params.set("refresh", String(Boolean(options.refresh)));
      const query = params.toString();
      return request(`/api/assets/holdings/current${query ? `?${query}` : ""}`);
    },
    getQuote(ticker) {
      return request(`/api/quote/${encodeURIComponent(ticker)}`);
    },
    refreshQuote(ticker) {
      return request(`/api/quote/${encodeURIComponent(ticker)}/refresh`, { method: "POST" });
    },
    getFutoptQuote(ticker) {
      return request(`/api/futopt/quote/${encodeURIComponent(ticker)}`);
    },
    listEventCalendar(options = {}) {
      const params = new URLSearchParams();
      if (options.days != null) params.set("days", String(options.days));
      if (options.limit != null) params.set("limit", String(options.limit));
      if (options.refresh) params.set("refresh", "true");
      const query = params.toString();
      return request(`/api/events/calendar${query ? `?${query}` : ""}`);
    },
    getTickerEvents(ticker, options = {}) {
      const params = new URLSearchParams();
      if (options.refresh) params.set("refresh", "true");
      const query = params.toString();
      return request(`/api/events/${encodeURIComponent(ticker)}${query ? `?${query}` : ""}`);
    },
    listNews(options = {}) {
      const params = new URLSearchParams();
      if (options.limit != null) params.set("limit", String(options.limit));
      const query = params.toString();
      return request(`/api/news${query ? `?${query}` : ""}`);
    },
    getTickerNews(ticker, options = {}) {
      const params = new URLSearchParams();
      if (options.limit != null) params.set("limit", String(options.limit));
      if (options.refresh) params.set("refresh", "true");
      const query = params.toString();
      return request(`/api/news/${encodeURIComponent(ticker)}${query ? `?${query}` : ""}`);
    },
    getMacroDashboard(options = {}) {
      const params = new URLSearchParams();
      if (options.refresh) params.set("refresh", "true");
      const query = params.toString();
      return request(`/api/market/macro${query ? `?${query}` : ""}`);
    },
    getFundamentals(ticker, options = {}) {
      const params = new URLSearchParams();
      if (options.refresh) params.set("refresh", "true");
      const query = params.toString();
      return request(`/api/fundamentals/${encodeURIComponent(ticker)}${query ? `?${query}` : ""}`);
    },
    getFundamentalEvents(ticker, options = {}) {
      const params = new URLSearchParams();
      if (options.refresh) params.set("refresh", "true");
      const query = params.toString();
      return request(`/api/fundamentals/${encodeURIComponent(ticker)}/events${query ? `?${query}` : ""}`);
    },
    getTaiwanChips(ticker, options = {}) {
      const params = new URLSearchParams();
      if (options.refresh) params.set("refresh", "true");
      const query = params.toString();
      return request(`/api/tw/chips/${encodeURIComponent(ticker)}${query ? `?${query}` : ""}`);
    },
    getTaiwanChipHistory(ticker, options = {}) {
      const params = new URLSearchParams();
      if (options.days != null) params.set("days", String(options.days));
      if (options.refresh) params.set("refresh", "true");
      const query = params.toString();
      return request(`/api/tw/chips/${encodeURIComponent(ticker)}/history${query ? `?${query}` : ""}`);
    },
    getTaifexStructured(section, options = {}) {
      const params = new URLSearchParams();
      if (options.date) params.set("date", String(options.date));
      if (options.start_date) params.set("start_date", String(options.start_date));
      if (options.end_date) params.set("end_date", String(options.end_date));
      if (options.commodity) params.set("commodity", String(options.commodity));
      if (options.institution) params.set("institution", String(options.institution));
      if (options.option_side) params.set("option_side", String(options.option_side));
      if (options.limit != null) params.set("limit", String(options.limit));
      const query = params.toString();
      return request(`/api/taifex/structured/${encodeURIComponent(section)}${query ? `?${query}` : ""}`);
    },
    listScreenerPresets() {
      return request("/api/screener/presets");
    },
    createScreenerPreset(payload) {
      return request("/api/screener/presets", buildJsonRequest("POST", payload));
    },
    updateScreenerPreset(presetId, payload) {
      return request(`/api/screener/presets/${presetId}`, buildJsonRequest("PUT", payload));
    },
    deleteScreenerPreset(presetId) {
      return request(`/api/screener/presets/${presetId}`, { method: "DELETE" });
    },
    runScreener(payload) {
      return request("/api/screener/run", { ...buildJsonRequest("POST", payload), timeoutMs: screenerTimeoutMs, retries: 0 });
    },
  };
}

export const dashboardApi = createDashboardApi();
