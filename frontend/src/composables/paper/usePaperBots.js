import { computed, reactive, ref } from "vue";

import { createVisibilityPoller } from "../../utils/visibilityPoller";

function canStart(bot) {
  return bot.status !== "running" && bot.status !== "waiting";
}

export function usePaperBots({ apiFetch, notify, sectionLoading, sectionErrors }) {
  const bots = ref([]);
  const liveBotState = ref(null);
  const creatingBot = ref(false);
  const startingAllBots = ref(false);
  const pendingActions = reactive({});
  const hasPendingAction = computed(() => Object.keys(pendingActions).length > 0);
  const deletingBots = reactive({});
  const botForm = reactive({
    account_id: null,
    name: "TMF 日盤 Bot",
    mode: "realtime",
    holding_policy: "day_only",
  });
  const botStrategyForm = reactive({
    strategy_type: "v2",
    v2_variant: "v2_winrate_candidate",
    stop_loss_points: 60,
    take_profit_points: 120,
  });
  const runningBotIds = computed(() => (
    bots.value.filter((bot) => bot.status === "running").map((bot) => bot.id)
  ));
  const startableBotCount = computed(() => bots.value.filter(canStart).length);
  const waitingCount = computed(() => bots.value.filter(bot => bot.status === "waiting").length);
  const activeBotStatusClass = computed(() => (
    runningBotIds.value.length ? "running" : waitingCount.value ? "waiting" : "idle"
  ));
  const activeBotStatusLabel = computed(() => {
    const running = runningBotIds.value.length;
    const label = running ? `${running} Bot 運行中` : "無運行 Bot";
    return waitingCount.value ? `${label} · ${waitingCount.value} 個等待名冊` : label;
  });
  const directionLabel = computed(() => {
    const direction = liveBotState.value?.direction;
    return { long: "📈 做多", short: "📉 做空", neutral: "⏸ 觀望" }[direction] || direction || "--";
  });
  const dataSourceLabel = computed(() => {
    const source = liveBotState.value?.data_source;
    return {
      fubon_neo: "富邦 API",
      verified_opening_minutes: "已核對的日盤分鐘線",
      verified_day_minutes: "已核對的日盤分鐘線",
    }[source] || source || "--";
  });

  async function loadBots() {
    sectionLoading.bots = true;
    sectionErrors.bots = "";
    try {
      const data = await apiFetch("/bots");
      bots.value = data.items || [];
      if (waitingCount.value) startPolling();
    } catch (error) {
      sectionErrors.bots = error.message || "未知錯誤";
    } finally {
      sectionLoading.bots = false;
    }
  }

  async function createBot(buildStrategyConfig) {
    creatingBot.value = true;
    try {
      if (/^tmf_(day_trend|hourly)_/.test(botStrategyForm.strategy_type)) {
        if (botForm.holding_policy !== "day_only") throw new Error("日盤趨勢模擬不得隔夜");
        const capabilities = await apiFetch("/research/strategies");
        if (!capabilities.paper_forward?.includes(botStrategyForm.strategy_type)) {
          throw new Error("後端尚未載入日盤趨勢模擬，請先更新後端。");
        }
      }
      await apiFetch("/bots", {
        method: "POST",
        body: JSON.stringify({
          ...botForm,
          strategy_config: buildStrategyConfig(botStrategyForm),
        }),
      });
      notify("Bot 建立成功", "success");
      await loadBots();
    } catch (error) {
      notify(error.message, "error");
    } finally {
      creatingBot.value = false;
    }
  }

  async function removeBot(bot) {
    deletingBots[bot.id] = true;
    try {
      await apiFetch(`/bots/${bot.id}`, { method: "DELETE" });
      notify("Bot 已刪除", "success");
      if (liveBotState.value?.bot_id === bot.id) liveBotState.value = null;
      await loadBots();
      return true;
    } catch (error) {
      notify(error.message, "error");
      return false;
    } finally {
      delete deletingBots[bot.id];
    }
  }

  async function startBot(botId) {
    const bot = bots.value.find(item => item.id === botId);
    if (!bot || !canStart(bot) || pendingActions[botId] || startingAllBots.value) return;
    pendingActions[botId] = true;
    try {
      const data = await apiFetch(`/bots/${botId}/start`, { method: "POST" });
      if (data.status === "waiting") {
        bot.status = "waiting";
        bot.roster_recovery = data.roster_recovery;
        liveBotState.value = { ...data, bot_id: botId };
        notify(`Bot ${botId} 等待富邦近月合約名冊，恢復後將自動啟動`, "info");
      } else {
        notify(`Bot ${botId} 已啟動`, "success");
        liveBotState.value = data.bot;
      }
      await loadBots();
      startPolling();
    } catch (error) {
      notify(error.message, "error");
    } finally {
      delete pendingActions[botId];
    }
  }

  async function startAllBots() {
    if (startingAllBots.value || hasPendingAction.value || !startableBotCount.value) return;
    startingAllBots.value = true;
    try {
      const data = await apiFetch("/bots/start-all", { method: "POST" });
      const firstLive = (data.items || []).find((item) => item.bot)?.bot;
      if (firstLive) liveBotState.value = firstLive;
      await loadBots();
      if (runningBotIds.value.length) startPolling();
      if (data.waiting_count || data.failed_count) {
        const parts = [`已啟動 ${data.started_count || 0} 個 Bot`];
        if (data.waiting_count) parts.push(`${data.waiting_count} 個等待名冊`);
        if (data.failed_count) parts.push(`${data.failed_count} 個失敗`);
        notify(parts.join("，"), data.failed_count ? "error" : "info");
      } else if (data.started_count) {
        notify(`已啟動 ${data.started_count} 個 Bot`, "success");
      } else if (data.already_running_count) {
        notify("所有 Bot 已在運行中", "success");
      } else {
        notify("沒有可啟動的 Bot", "info");
      }
    } catch (error) {
      notify(error.message, "error");
    } finally {
      startingAllBots.value = false;
    }
  }

  async function stopBot(botId) {
    if (pendingActions[botId]) return;
    pendingActions[botId] = true;
    const bot = bots.value.find(item => item.id === botId);
    const waiting = bot?.status === "waiting";
    try {
      const data = await apiFetch(`/bots/${botId}/stop`, { method: "POST" });
      notify(`Bot ${botId} ${waiting ? "已取消自動恢復" : "已停止"}`, "success");
      if (bot) {
        bot.status = "stopped";
        bot.roster_recovery = null;
      }
      if (data.bot || liveBotState.value?.bot_id === botId) liveBotState.value = data.bot || null;
      await loadBots();
    } catch (error) {
      notify(error.message, "error");
    } finally {
      delete pendingActions[botId];
    }
  }

  async function refreshBotState(botId) {
    const bot = bots.value.find(item => item.id === botId);
    if (!bot || pendingActions[botId]) return;
    try {
      const state = await apiFetch(`/bots/${botId}/state`);
      if (bots.value.includes(bot) && !pendingActions[botId]) liveBotState.value = state;
    } catch {
      // Polling failures are represented by the persisted bot list.
    }
  }

  async function pollRunningBots() {
    const watched = bots.value.filter(bot => bot.status === 'running' || bot.status === 'waiting' ||
      (bot.recovery_policy === 'restart_experiment' && (bot.status === 'error' || ['pending', 'ready'].includes(bot.recovery?.phase))));
    if (!watched.length) {
      stopPolling();
      return;
    }
    // 名冊延遲可能同時影響整批 Bot。共用列表更新等待狀態，僅詳情頁需要完整帳戶資料。
    let waitingRows = null;
    if (waitingCount.value > 1) {
      waitingRows = new Map();
      try {
        const { items } = await apiFetch("/bots");
        for (const row of items) waitingRows.set(row.id, row);
      } catch {
        // 暫時查不到列表時保留等待狀態，其他執行中的 Bot 照常更新。
      }
    }
    for (const bot of watched) {
      const { id } = bot;
      if (pendingActions[id]) continue;
      try {
        const selected = liveBotState.value?.bot_id === id || watched.length === 1;
        const state = bot.status === "waiting" && waitingRows && !selected
          ? waitingRows.get(id)
          : await apiFetch(`/bots/${id}/state`);
        // 停止或重新載入列表後，不讓較早送出的查詢覆蓋新狀態。
        if (!state || pendingActions[id] || !bots.value.includes(bot)) continue;
        bot.bar_count = state.bar_count ?? bot.bar_count;
        bot.status = state.status === 'not_running' ? 'stopped' : state.status;
        bot.roster_recovery = state.status === "waiting" ? state.roster_recovery : null;
        bot.recovery = state.recovery || bot.recovery;
        bot.recovery_policy = state.recovery_policy || bot.recovery_policy;
        bot.error_message = state.status === "error"
          ? (state.checkpoint?.error || state.error_message || "模擬執行失敗，請查看狀態")
          : null;
        bot.strategy_config = state.strategy_config || bot.strategy_config;
        if (selected && (liveBotState.value?.bot_id === id || watched.length === 1)) {
          liveBotState.value = state;
        }
      } catch {
        // A later poll can recover without blanking the last known state.
      }
    }
  }

  const botPoller = createVisibilityPoller(pollRunningBots, { intervalMs: 3000 });
  function startPolling() {
    botPoller.start();
  }
  function stopPolling() {
    botPoller.stop();
  }

  return {
    bots,
    liveBotState,
    creatingBot,
    startingAllBots,
    pendingActions,
    hasPendingAction,
    canStart,
    deletingBots,
    botForm,
    botStrategyForm,
    runningBotIds,
    startableBotCount,
    activeBotStatusClass,
    activeBotStatusLabel,
    directionLabel,
    dataSourceLabel,
    loadBots,
    createBot,
    removeBot,
    startBot,
    startAllBots,
    stopBot,
    refreshBotState,
    startPolling,
    stopPolling,
  };
}
