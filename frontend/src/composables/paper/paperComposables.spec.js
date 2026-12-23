import { reactive } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";

import { createPaperApi } from "./paperApi";
import { usePaperAccounts } from "./usePaperAccounts";
import { usePaperBots } from "./usePaperBots";
import { usePaperMargin } from "./usePaperMargin";
import { usePaperReplays } from "./usePaperReplays";

function state() {
  return {
    loading: reactive({ accounts: false, bots: false, replay: false, margin: false }),
    errors: reactive({ accounts: "", bots: "", replay: "", margin: "" }),
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("paper trading composable contracts", () => {
  it.each(["running", "error"])("tracks a queued single start through %s without duplicate requests", async status => {
    vi.useFakeTimers();
    const { loading, errors } = state();
    const notify = vi.fn();
    const roster_recovery = { phase: "waiting", attempts: 0, next_check_at: null };
    let waiting = false;
    const apiFetch = vi.fn(async path => {
      if (path === "/bots") return { items: [{ id: 7, ...(waiting ? { status: "waiting", roster_recovery } : { status: "idle" }) }] };
      if (path === "/bots/7/start") {
        waiting = true;
        return { status: "waiting", bot_id: 7, roster_recovery };
      }
      if (path === "/bots/7/state") return { bot_id: 7, status, error_message: status === "error" ? "需核對續接檔" : null };
      throw Error("Unexpected request");
    });
    const bots = usePaperBots({ apiFetch, notify, sectionLoading: loading, sectionErrors: errors });
    try {
      await bots.loadBots();
      await Promise.all([bots.startBot(7), bots.startBot(7), bots.startAllBots()]);
      expect(notify).toHaveBeenCalledWith(expect.stringContaining("等待富邦近月合約名冊"), "info");
      expect(bots.startableBotCount.value).toBe(0);
      await bots.startBot(7);
      await bots.startAllBots();
      expect(apiFetch.mock.calls.filter(([path]) => path.includes("start"))).toHaveLength(1);
      await vi.advanceTimersByTimeAsync(3100);
      expect(bots.bots.value[0]).toMatchObject({ status, roster_recovery: null, error_message: status === "error" ? "需核對續接檔" : null });
      expect(bots.liveBotState.value.status).toBe(status);
      expect(bots.startableBotCount.value).toBe(status === "error" ? 1 : 0);
    } finally {
      bots.stopPolling();
      vi.useRealTimers();
    }
  });

  it("checks a waiting group with one list call per poll and keeps bulk outcomes separate", async () => {
    vi.useFakeTimers();
    const { loading, errors } = state();
    const notify = vi.fn();
    let ready = false;
    let started = false;
    const apiFetch = vi.fn(async path => {
      if (path === "/bots/start-all") {
        started = true;
        return { started_count: 0, waiting_count: 18, failed_count: 0 };
      }
      if (path === "/bots") return { items: Array.from({ length: 18 }, (_, i) => ({
        id: i + 4, status: ready ? "running" : i === 0 && !started ? "idle" : "waiting",
      })) };
      throw Error("Unexpected request");
    });
    const bots = usePaperBots({ apiFetch, notify, sectionLoading: loading, sectionErrors: errors });
    try {
      await bots.loadBots();
      expect(bots.startableBotCount.value).toBe(1);
      await bots.startAllBots();
      expect(notify).toHaveBeenCalledWith(expect.stringContaining("18 個等待名冊"), "info");
      apiFetch.mockClear();
      ready = true;
      await vi.advanceTimersByTimeAsync(3100);
      expect(apiFetch).toHaveBeenCalledTimes(1);
      expect(apiFetch).toHaveBeenCalledWith("/bots");
      expect(bots.runningBotIds.value).toHaveLength(18);
    } finally {
      bots.stopPolling();
      vi.useRealTimers();
    }
  });

  it("ignores a delayed waiting response after cancellation", async () => {
    vi.useFakeTimers();
    const { loading, errors } = state();
    let stopped = false;
    let finishPoll;
    const apiFetch = vi.fn(async path => {
      if (path === "/bots") return { items: [{ id: 12, status: stopped ? "stopped" : "waiting" }] };
      if (path === "/bots/12/stop") {
        stopped = true;
        return { status: "stopped", bot_id: 12 };
      }
      return new Promise(resolve => { finishPoll = resolve; });
    });
    const bots = usePaperBots({ apiFetch, notify: vi.fn(), sectionLoading: loading, sectionErrors: errors });
    try {
      await bots.loadBots();
      await vi.advanceTimersByTimeAsync(3100);
      await bots.stopBot(12);
      finishPoll({ bot_id: 12, status: "waiting" });
      await vi.advanceTimersByTimeAsync(3100);
      expect(bots.bots.value[0].status).toBe("stopped");
      expect(bots.liveBotState.value).toBeNull();
    } finally {
      bots.stopPolling();
      vi.useRealTimers();
    }
  });

  it.each(["verified_opening_minutes", "verified_day_minutes"])("labels verified minute feed %s", (source) => {
    const { loading, errors } = state();
    const bots = usePaperBots({ apiFetch: vi.fn(), notify: vi.fn(), sectionLoading: loading, sectionErrors: errors });
    bots.liveBotState.value = { data_source: source };
    expect(bots.dataSourceLabel.value).toBe("已核對的日盤分鐘線");
  });

  it('keeps polling an interrupted bot until its new experiment starts', async () => {
    vi.useFakeTimers();
    const {loading, errors}=state(); let recovered=false;
    const apiFetch=vi.fn(async path => path === '/bots'
      ? {items:[{id:4,status:'error',recovery_policy:'restart_experiment'}]}
      : recovered ? {status:'running',bar_count:1,recovery_policy:'restart_experiment',recovery:{generation:1,phase:'started'}}
      : {status:'not_running',recovery_policy:'restart_experiment',recovery:{generation:1,phase:'ready'}});
    const bots=usePaperBots({apiFetch,notify:vi.fn(),sectionLoading:loading,sectionErrors:errors});
    try {
      await bots.loadBots();bots.startPolling();await vi.advanceTimersByTimeAsync(3100);
      expect(bots.bots.value[0].recovery.phase).toBe('ready');
      recovered=true;await vi.advanceTimersByTimeAsync(3100);
      expect(bots.bots.value[0]).toMatchObject({status:'running',bar_count:1,recovery:{generation:1,phase:'started'}});
    } finally { bots.stopPolling();vi.useRealTimers(); }
  });
  it("shows the checkpoint reason when a running bot enters error", async () => {
    vi.useFakeTimers();
    const { loading, errors } = state();
    const apiFetch = vi.fn(async (path) => path === "/bots"
      ? { items: [{ id: 4, status: "running" }] }
      : { status: "error", bar_count: 1409, checkpoint: { error: "離線期間持倉／委託存在缺棒" } });
    const bots = usePaperBots({ apiFetch, notify: vi.fn(), sectionLoading: loading, sectionErrors: errors });
    try {
      await bots.loadBots();
      bots.startPolling();
      await vi.advanceTimersByTimeAsync(3100);
      expect(bots.bots.value[0]).toMatchObject({ status: "error", error_message: "離線期間持倉／委託存在缺棒" });
    } finally {
      bots.stopPolling();
      vi.useRealTimers();
    }
  });
  it.each(['tmf_regime_pullback_v1', 'tmf_opening_drift_v1'])("blocks %s on an old backend", async (strategy) => {
    const { loading, errors } = state();
    const apiFetch = vi.fn().mockResolvedValue({});
    const notify = vi.fn();
    const replays = usePaperReplays({ apiFetch, notify, sectionLoading: loading, sectionErrors: errors });
    replays.replayStrategyForm.strategy_type = strategy;
    await replays.runReplay(() => ({ strategy_type: strategy }));
    expect(apiFetch).toHaveBeenCalledTimes(1);
    expect(apiFetch).toHaveBeenCalledWith('/research/strategies');
    expect(notify).toHaveBeenCalledWith(expect.stringContaining('後端尚未載入'), 'error');
  });
  it('polls queued replay, shows cancellation, and clears its session receipt', async () => {
    const { loading, errors } = state();
    const apiFetch = vi.fn(async path => {
      if (path === '/replay/jobs') return { job_id: 'j1', status: 'queued' };
      if (path.endsWith('/cancel')) return { job_id: 'j1', status: 'cancelling' };
      return { job_id: 'j1', status: 'cancelled' };
    });
    const replays = usePaperReplays({ apiFetch, notify: vi.fn(), sectionLoading: loading, sectionErrors: errors });
    vi.useFakeTimers();
    try {
      const running = replays.runReplay(() => ({ strategy_type: 'v2' }));
      await vi.advanceTimersByTimeAsync(0);
      expect(replays.canCancelReplay.value).toBe(true);
      await replays.cancelReplay();
      expect(replays.replayStage.value).toBe('等待取消');
      await vi.advanceTimersByTimeAsync(1000);
      await running;
      expect(replays.replayStage.value).toBe('回放已取消');
      expect(replays.replayResult.value).toBeNull();
      expect(sessionStorage.length).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });
  it("aborts owned requests when the dashboard is disposed", async () => {
    vi.stubGlobal("fetch", vi.fn((_url, options) => new Promise((_resolve, reject) => {
      options.signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
    })));
    const api = createPaperApi();

    const pending = api.apiFetch("/accounts");
    expect(api.pendingCount()).toBe(1);
    api.dispose();

    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    expect(api.pendingCount()).toBe(0);
  });

  it("loads accounts and preserves the parent form-selection contract", async () => {
    const { loading, errors } = state();
    const apiFetch = vi.fn().mockResolvedValue({ items: [{ id: 4, name: "TMF" }] });
    const accounts = usePaperAccounts({
      apiFetch,
      notify: vi.fn(),
      sectionLoading: loading,
      sectionErrors: errors,
    });
    const botForm = reactive({ account_id: null });
    const replayForm = reactive({ account_id: null });

    await accounts.loadAccounts({ botForm, replayForm });

    expect(apiFetch).toHaveBeenCalledWith("/accounts");
    expect(accounts.accounts.value).toEqual([{ id: 4, name: "TMF" }]);
    expect(botForm.account_id).toBe(4);
    expect(replayForm.account_id).toBe(4);
    expect(loading.accounts).toBe(false);
  });

  it("keeps bot, replay, and margin failures isolated by section", async () => {
    const { loading, errors } = state();
    const notify = vi.fn();
    const apiFetch = vi.fn(async (path) => {
      if (path === "/bots") return { items: [{ id: 2, status: "idle" }] };
      if (path === "/replay/runs") return { items: [{ id: 7 }] };
      if (path === "/accounts/margin/estimate") {
        return { ok: false, error: "provider disconnected", initial_margin_per_contract: 28900 };
      }
      return {};
    });
    const bots = usePaperBots({
      apiFetch,
      notify,
      sectionLoading: loading,
      sectionErrors: errors,
    });
    const replays = usePaperReplays({
      apiFetch,
      notify,
      sectionLoading: loading,
      sectionErrors: errors,
    });
    const accounts = usePaperAccounts({
      apiFetch,
      notify,
      sectionLoading: loading,
      sectionErrors: errors,
    });
    const margin = usePaperMargin({
      apiFetch,
      notify,
      accountForm: accounts.accountForm,
      sectionLoading: loading,
      sectionErrors: errors,
      reloadAccounts: vi.fn(),
    });

    await Promise.all([bots.loadBots(), replays.loadReplayRuns()]);
    await margin.previewAccountMargin();

    expect(bots.bots.value).toHaveLength(1);
    expect(replays.replayRuns.value).toHaveLength(1);
    expect(margin.marginPreview.value.initial_margin_per_contract).toBe(28900);
    expect(errors.margin).toBe("provider disconnected");
    expect(errors.bots).toBe("");
    expect(errors.replay).toBe("");
  });
});
