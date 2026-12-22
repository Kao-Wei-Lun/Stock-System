import { computed, reactive, ref } from "vue";

const replayStorageKey = 'quantvision-paper-replay-job';
const stages = { queued: '已排隊', reading: '讀取期貨分鐘資料', computing: '計算回放',
  saving: '儲存結果', cancelling: '等待取消', cancelled: '回放已取消', completed: '回放完成', failed: '回放失敗' };

export function usePaperReplays({ apiFetch, notify, sectionLoading, sectionErrors }) {
  const replayRuns = ref([]);
  const replayResult = ref(null);
  const runningReplay = ref(false);
  const replayJob = ref(null);
  const replayStage = computed(() => stages[replayJob.value?.status]);
  const canCancelReplay = computed(() => ['queued', 'reading', 'computing'].includes(replayJob.value?.status));
  let disposed = false;
  const replayStrategyForm = reactive({
    strategy_type: "v2",
    v2_variant: "v2_winrate_candidate",
    stop_loss_points: 60,
    take_profit_points: 120,
  });
  const replayForm = reactive({
    account_id: null,
    start_date: "",
    end_date: "",
  });

  async function loadReplayRuns() {
    sectionLoading.replay = true;
    sectionErrors.replay = "";
    try {
      const data = await apiFetch("/replay/runs");
      replayRuns.value = data.items || [];
    } catch (error) {
      sectionErrors.replay = error.message || "未知錯誤";
    } finally {
      sectionLoading.replay = false;
    }
  }

  async function runReplay(buildStrategyConfig) {
    if (runningReplay.value) return;
    runningReplay.value = true;
    replayResult.value = null;
    replayJob.value = null;
    try {
      if (/^tmf_(day_trend|hourly)_/.test(replayStrategyForm.strategy_type) ||
          ["tmf_regime_pullback_v1", "tmf_opening_range_retest_v1", "tmf_range_rejection_v1", "tmf_shared_regime_pool_v1", "tmf_opening_drift_v1"].includes(replayStrategyForm.strategy_type)) {
        const capabilities = await apiFetch("/research/strategies");
        if (!capabilities.strategy_types?.includes(replayStrategyForm.strategy_type)) {
          throw new Error("後端尚未載入新版研究策略，請完成維護重啟後再回放。");
        }
      }
      const request = {
        method: "POST",
        body: JSON.stringify({
          ...replayForm,
          strategy_config: buildStrategyConfig(replayStrategyForm),
        }),
      };
      let job;
      try {
        job = await apiFetch('/replay/jobs', request);
      } catch (error) {
        if (error.status !== 404) throw error;
        await showResult(await apiFetch('/replay/run', request));
        return;
      }
      sessionStorage.setItem(replayStorageKey, job.job_id);
      await pollReplay(job);
    } catch (error) {
      if (!disposed) notify(error.message, "error");
    } finally {
      runningReplay.value = false;
    }
  }

  async function showResult(data) {
    replayResult.value = data.result;
    notify('回放完成', 'success');
    await loadReplayRuns();
  }

  async function pollReplay(job) {
    while (!disposed) {
      replayJob.value = job;
      if (['completed', 'failed', 'cancelled'].includes(job.status)) {
        sessionStorage.removeItem(replayStorageKey);
        if (job.status === 'completed') await showResult(job.result);
        if (job.status === 'failed') throw new Error(job.error || '回放失敗');
        return;
      }
      await new Promise(resolve => setTimeout(resolve, 1000));
      if (!disposed) job = await apiFetch(`/replay/jobs/${job.job_id}`);
    }
  }

  async function resumeReplay() {
    const id = sessionStorage.getItem(replayStorageKey);
    if (!id || runningReplay.value) return;
    runningReplay.value = true;
    try {
      await pollReplay(await apiFetch(`/replay/jobs/${id}`));
    } catch (error) {
      if (error.status === 404) sessionStorage.removeItem(replayStorageKey);
      else if (!disposed) notify(error.message, 'error');
    } finally {
      runningReplay.value = false;
    }
  }

  async function cancelReplay() {
    if (!canCancelReplay.value) return;
    const id = replayJob.value.job_id;
    try {
      const updated = await apiFetch(`/replay/jobs/${id}/cancel`, { method: 'POST' });
      if (replayJob.value?.job_id === id && canCancelReplay.value) replayJob.value = updated;
    } catch (error) {
      if (!disposed) notify(error.message, 'error');
    }
  }

  return {
    replayRuns,
    replayResult,
    runningReplay,
    replayStrategyForm,
    replayForm,
    loadReplayRuns,
    runReplay,
    replayStage,
    canCancelReplay,
    cancelReplay,
    resumeReplay,
    dispose: () => { disposed = true; },
  };
}
