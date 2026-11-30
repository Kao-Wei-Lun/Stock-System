<template>
  <section class="terminal-page" :class="{ 'is-chart-fullscreen': chartFullscreen }">
    <div v-if="!chartFullscreen" class="terminal-commandbar">
      <div class="terminal-commandbar-main">
        <div class="terminal-kicker">Pro Chart Terminal</div>
        <div class="terminal-title-row">
          <h1>{{ currentTicker }}</h1>
          <div class="terminal-name">{{ currentName }}</div>
        </div>
        <div class="terminal-meta-row">
          <span class="terminal-meta-pill" :class="Number(quote.change_pct || 0) >= 0 ? 'up' : 'dn'">
            {{ Number(quote.change_pct || 0) >= 0 ? "+" : "" }}{{ Number(quote.change_pct || 0).toFixed(2) }}%
          </span>
          <span class="terminal-meta-pill">
            現價 {{ quote.price == null ? "—" : Number(quote.price).toLocaleString() }}
          </span>
          <span class="terminal-meta-pill">
            抽屜 {{ rightCollapsed ? "收合" : normalizedDrawerTab === "journal" ? "快速日誌" : "警報中心" }}
          </span>
        </div>
      </div>

      <div class="terminal-commandbar-actions">
        <button class="terminal-action" type="button" @click="$emit('toggle-left')">
          {{ leftCollapsed ? "☰ 觀察池" : "✕ 觀察池" }}
        </button>
        <button class="terminal-action" type="button" aria-label="警報與分鐘資料" @click="openDrawer('alerts')">
          🔔 警報／資料
        </button>
        <button class="terminal-action" type="button" @click="openDrawer('journal')">
          ✎ 日誌
        </button>
        <button class="terminal-action mobile-book-toggle" type="button" aria-haspopup="dialog" @click="bookDialog?.showModal()">
          五檔
        </button>
        <button class="terminal-action emphasis" type="button" @click="$emit('toggle-fullscreen')">
          {{ chartFullscreen ? "✕⛶" : "⛶ Zen" }}
        </button>
      </div>
    </div>

    <div class="terminal-stage">
      <TerminalTickerRail
        v-if="!chartFullscreen && !leftCollapsed"
        :items="watchlist"
        :groups="groups"
        :active-group-id="activeGroupId"
        :active-ticker="currentTicker"
        @select-ticker="$emit('select-ticker', $event)"
        @open-overview="$emit('open-overview')"
      />

      <div class="terminal-chart-shell">
        <div
          v-if="futoptRefreshStatus === 'running'"
          class="terminal-background-status"
          role="status"
        >
          背景更新期貨 K 線中
        </div>
        <div
          v-else-if="futoptDataStale && ['failed', 'timeout'].includes(futoptRefreshStatus)"
          class="terminal-background-status is-warning"
          role="status"
        >
          即時來源暫時無法更新，顯示資料庫 K 線
        </div>
        <ChartWorkspace
          :current-ticker="currentTicker"
          :current-name="currentName"
          :timeframe-options="timeframeOptions"
          :current-period="currentPeriod"
          :current-interval="currentInterval"
          :quote="quote"
          :active-tool="activeTool"
          :active-panels="activePanels"
          :kline-display-mode="klineDisplayMode"
          :engine-mode="chartEngineMode"
          :clean-chart-mode="cleanChartMode"
          :chart-layout="chartLayout"
          :loading="chartLoading"
          :loading-message="loadingMessage"
          :crosshair="crosshair"
          :ohlc-data="ohlcData"
          :active-ind="activeInd"
          :indicator-settings="indicatorSettings"
          :drawings="drawings"
          :selected-drawing-id="selectedDrawingId"
          :workspace-presets="workspacePresets"
          :active-workspace-preset-id="activeWorkspacePresetId"
          :syncing-current="syncingCurrent"
          :compare-series="compareSeries"
          :comparison-mode="comparisonMode"
          :institutional-overlay="institutionalOverlay"
          :ticker-events="tickerEvents"
          :macro-summary="macroSummary"
          :is-fullscreen="chartFullscreen"
          @set-tool="$emit('set-tool', $event)"
          @add-signal="$emit('add-signal', $event)"
          @clear-drawings="$emit('clear-drawings')"
          @remove-last-drawing="$emit('remove-last-drawing')"
          @sync-current="$emit('sync-current')"
          @add-horizontal-line="$emit('add-horizontal-line', $event)"
          @add-drawing="$emit('add-drawing', $event)"
          @select-drawing="$emit('select-drawing', $event)"
          @remove-drawing="$emit('remove-drawing', $event)"
          @update-drawing="$emit('update-drawing', $event)"
          @toggle-drawing-visibility="$emit('toggle-drawing-visibility', $event)"
          @toggle-drawing-lock="$emit('toggle-drawing-lock', $event)"
          @save-workspace="$emit('save-workspace', $event)"
          @load-workspace="$emit('load-workspace', $event)"
          @delete-workspace="$emit('delete-workspace', $event)"
          @update-crosshair="$emit('update-crosshair', $event)"
          @hide-crosshair="$emit('hide-crosshair')"
          @add-compare="$emit('add-compare', $event)"
          @remove-compare="$emit('remove-compare', $event)"
          @clear-compare="$emit('clear-compare')"
          @set-compare-mode="$emit('set-compare-mode', $event)"
          @set-timeframe="$emit('set-timeframe', $event)"
          @set-kline-display-mode="$emit('set-kline-display-mode', $event)"
          @set-engine-mode="$emit('set-chart-engine-mode', $event)"
          @toggle-indicator="$emit('toggle-indicator', $event)"
          @toggle-panel="$emit('toggle-panel', $event)"
          @apply-indicator-preset="$emit('apply-indicator-preset', $event)"
          @set-chart-layout="$emit('set-chart-layout', $event)"
          @clear-indicators="$emit('clear-indicators')"
          @open-journal-entry="$emit('open-journal-entry', $event)"
          @toggle-fullscreen="$emit('toggle-fullscreen')"
        />
      </div>

      <aside v-if="!chartFullscreen" class="terminal-book-shell">
        <BidAskPanel :quote="quote" :ticker="currentTicker" />
      </aside>
      <dialog v-if="!chartFullscreen" ref="bookDialog" class="mobile-book-dialog" aria-label="五檔報價" @keydown.esc.stop.prevent="bookDialog?.close()">
        <form method="dialog" class="mobile-book-close">
          <button class="terminal-action" type="submit" autofocus>關閉五檔</button>
        </form>
        <BidAskPanel :quote="quote" :ticker="currentTicker" />
      </dialog>

      <button
        v-if="!chartFullscreen && rightCollapsed"
        class="terminal-collapsed-toggle right"
        type="button"
        @click="openDrawer('alerts')"
      >
        工具抽屜
      </button>

      <TerminalUtilityDrawer
        v-if="!chartFullscreen && !rightCollapsed"
        :right-tab="normalizedDrawerTab"
        :current-ticker="currentTicker"
        :alerts="alerts"
        :alert-trigger-logs="alertTriggerLogs"
        :alert-log-loading="alertLogLoading"
        :expanded-alert-log-id="expandedAlertLogId"
        :journal-form="journalForm"
        :journal-loading="journalLoading"
        @close="$emit('toggle-right')"
        @set-right-tab="$emit('set-right-tab', $event)"
        @open-watch-group="$emit('open-watch-group', $event)"
        @toggle-alert-active="$emit('toggle-alert-active', $event)"
        @toggle-alert-log="$emit('toggle-alert-log', $event)"
        @delete-alert="$emit('delete-alert', $event)"
        @open-alert-modal="$emit('open-alert-modal')"
        @update-journal-field="$emit('update-journal-field', $event)"
        @add-journal-attachment="$emit('add-journal-attachment')"
        @remove-journal-attachment="$emit('remove-journal-attachment', $event)"
        @save-journal-entry="$emit('save-journal-entry')"
        @reset-journal-form="$emit('reset-journal-form')"
        @delete-journal-entry="$emit('delete-journal-entry', $event)"
      />
    </div>
  </section>
</template>

<script setup>
import { computed, defineAsyncComponent, nextTick, onMounted, ref } from "vue";

import ChartWorkspace from "../ChartWorkspace.vue";
import BidAskPanel from "../terminal/BidAskPanel.vue";
import { markQuantVisionPerformance, QV_PERFORMANCE_MARKS } from "../../utils/performanceMarks";

const TerminalTickerRail = defineAsyncComponent(() => import("./TerminalTickerRail.vue"));
const TerminalUtilityDrawer = defineAsyncComponent(() => import("./TerminalUtilityDrawer.vue"));

const props = defineProps({
  groups: { type: Array, default: () => [] },
  activeGroupId: { type: Number, default: null },
  watchlist: { type: Array, default: () => [] },
  timeframeOptions: { type: Array, default: () => [] },
  currentTicker: { type: String, required: true },
  currentName: { type: String, required: true },
  currentPeriod: { type: String, default: "1y" },
  currentInterval: { type: String, default: "1d" },
  quote: { type: Object, required: true },
  activeTool: { type: String, required: true },
  activePanels: { type: Object, required: true },
  klineDisplayMode: { type: String, required: true },
  chartEngineMode: { type: String, default: "legacy" },
  cleanChartMode: { type: Boolean, required: true },
  chartLayout: { type: String, required: true },
  chartLoading: { type: Boolean, required: true },
  loadingMessage: { type: String, required: true },
  futoptRefreshStatus: { type: String, default: "idle" },
  futoptDataStale: { type: Boolean, default: false },
  crosshair: { type: Object, required: true },
  ohlcData: { type: Array, default: () => [] },
  activeInd: { type: Object, required: true },
  indicatorSettings: { type: Object, required: true },
  drawings: { type: Array, default: () => [] },
  selectedDrawingId: { type: [String, Number], default: null },
  workspacePresets: { type: Array, default: () => [] },
  activeWorkspacePresetId: { type: [String, Number], default: null },
  syncingCurrent: { type: Boolean, required: true },
  compareSeries: { type: Array, default: () => [] },
  comparisonMode: { type: String, required: true },
  institutionalOverlay: { type: Object, default: null },
  tickerEvents: { type: Array, default: () => [] },
  macroSummary: { type: Object, default: null },
  alerts: { type: Array, default: () => [] },
  alertTriggerLogs: { type: Object, default: () => ({}) },
  alertLogLoading: { type: Object, default: () => ({}) },
  expandedAlertLogId: { type: [String, Number], default: null },
  journalForm: { type: Object, required: true },
  journalLoading: { type: Boolean, required: true },
  rightTab: { type: String, default: "alerts" },
  leftCollapsed: { type: Boolean, required: true },
  rightCollapsed: { type: Boolean, required: true },
  chartFullscreen: { type: Boolean, required: true },
});

const emit = defineEmits([
  "open-overview",
  "toggle-left",
  "toggle-right",
  "select-ticker",
  "set-right-tab",
  "toggle-fullscreen",
  "open-watch-group",
  "toggle-alert-active",
  "toggle-alert-log",
  "delete-alert",
  "open-alert-modal",
  "update-journal-field",
  "add-journal-attachment",
  "remove-journal-attachment",
  "save-journal-entry",
  "reset-journal-form",
  "delete-journal-entry",
  "set-tool",
  "add-signal",
  "clear-drawings",
  "remove-last-drawing",
  "sync-current",
  "add-horizontal-line",
  "add-drawing",
  "select-drawing",
  "remove-drawing",
  "update-drawing",
  "toggle-drawing-visibility",
  "toggle-drawing-lock",
  "save-workspace",
  "load-workspace",
  "delete-workspace",
  "update-crosshair",
  "hide-crosshair",
  "add-compare",
  "remove-compare",
  "clear-compare",
  "set-compare-mode",
  "set-timeframe",
  "set-kline-display-mode",
  "set-chart-engine-mode",
  "toggle-indicator",
  "toggle-panel",
  "apply-indicator-preset",
  "set-chart-layout",
  "clear-indicators",
  "open-journal-entry",
]);

const normalizedDrawerTab = computed(() => (props.rightTab === "journal" ? "journal" : "alerts"));
const bookDialog = ref(null);

onMounted(async () => {
  await nextTick();
  markQuantVisionPerformance(QV_PERFORMANCE_MARKS.terminalVisible, {
    ticker: props.currentTicker,
  });
});

function openDrawer(tab) {
  emit("set-right-tab", tab);
  if (props.rightCollapsed) {
    emit("toggle-right");
  }
}
</script>

<style scoped>
.terminal-page {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  flex: 1;
  background:
    radial-gradient(circle at top left, rgba(59, 139, 255, 0.08), transparent 24%),
    linear-gradient(180deg, rgba(7, 12, 19, 0.98), rgba(8, 13, 21, 0.98));
}

.terminal-page.is-chart-fullscreen {
  overflow: hidden;
}

.terminal-commandbar {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 18px;
  padding: 16px 18px 12px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.06);
  background: rgba(9, 14, 23, 0.88);
  backdrop-filter: blur(16px);
}

.terminal-kicker {
  font-size: 10px;
  letter-spacing: 0.12em;
  text-transform: uppercase;
  color: var(--text3);
}

.terminal-title-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-top: 6px;
}

.terminal-title-row h1 {
  font-family: "Syne", sans-serif;
  font-size: 30px;
  line-height: 1;
}

.terminal-name {
  color: var(--text3);
  font-size: 12px;
}

.terminal-meta-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 10px;
}

.terminal-meta-pill {
  padding: 6px 9px;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.08);
  background: rgba(255, 255, 255, 0.03);
  color: var(--text2);
  font-size: 10px;
}

.terminal-meta-pill.up {
  color: var(--green);
}

.terminal-meta-pill.dn {
  color: var(--red);
}

.terminal-commandbar-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
}

.terminal-action {
  padding: 9px 12px;
  border: 1px solid rgba(255, 255, 255, 0.08);
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.03);
  color: var(--text2);
  cursor: pointer;
  font-size: 11px;
}

.terminal-action.emphasis {
  border-color: rgba(123, 231, 255, 0.26);
  background: rgba(123, 231, 255, 0.12);
  color: #d7fbff;
}

.mobile-book-toggle {
  display: none;
}

.mobile-book-dialog {
  box-sizing: border-box;
  width: min(440px, calc(100vw - 20px));
  max-height: calc(100dvh - 28px);
  inset: auto 0 10px;
  margin: auto;
  overflow: auto;
  padding: 10px;
  border: 1px solid #385478;
  border-radius: 12px;
  background: #101927;
  color: #e3effc;
}

.mobile-book-dialog::backdrop {
  background: rgba(3, 8, 16, 0.7);
}

.mobile-book-close {
  display: flex;
  justify-content: flex-end;
}

.terminal-stage {
  display: flex;
  flex: 1;
  min-width: 0;
  min-height: 0;
  position: relative;
}

.terminal-chart-shell {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  position: relative;
}

.terminal-background-status {
  position: absolute;
  top: 8px;
  right: 12px;
  z-index: 8;
  flex: none;
  min-width: 0;
  min-height: 0;
  padding: 6px 10px;
  border: 1px solid rgba(123, 231, 255, 0.24);
  border-radius: 999px;
  background: rgba(7, 24, 32, 0.9);
  color: #b9f5ff;
  font-size: 10px;
  pointer-events: none;
}

.terminal-background-status.is-warning {
  border-color: rgba(255, 174, 77, 0.3);
  background: rgba(42, 27, 10, 0.92);
  color: #ffd39a;
}

.terminal-chart-shell > * {
  flex: 1;
  min-width: 0;
  min-height: 0;
}

.terminal-book-shell {
  width: 252px;
  min-width: 252px;
  border-left: 1px solid rgba(255, 255, 255, 0.06);
  background: rgba(7, 12, 19, 0.94);
  overflow: auto;
}

.terminal-collapsed-toggle {
  position: absolute;
  top: 18px;
  z-index: 9;
  padding: 10px 12px;
  border: 1px solid rgba(255, 255, 255, 0.08);
  border-radius: 999px;
  background: rgba(7, 12, 19, 0.9);
  color: var(--text2);
  cursor: pointer;
  font-size: 10px;
  backdrop-filter: blur(14px);
}

.terminal-collapsed-toggle.right {
  right: 18px;
}

@media (max-width: 1320px) {
  .terminal-book-shell {
    width: 224px;
    min-width: 224px;
  }
}

@media (max-width: 1200px) {
  .terminal-commandbar {
    flex-direction: column;
  }

  .terminal-commandbar-actions {
    justify-content: flex-start;
  }
}

@media (max-width: 1080px) {
  .terminal-book-shell {
    display: none;
  }

  .mobile-book-toggle {
    display: inline-flex;
  }
}

@media (max-width: 960px) {
  .terminal-title-row h1 {
    font-size: 24px;
  }

  .terminal-commandbar {
    padding: 4px 8px;
    gap: 0;
  }

  .terminal-commandbar-main,
  .terminal-collapsed-toggle.right {
    display: none;
  }

  .terminal-commandbar-actions {
    width: 100%;
    gap: 4px;
    flex-wrap: nowrap;
    justify-content: space-between;
  }

  .terminal-action {
    min-height: 38px;
    padding: 6px 8px;
    align-items: center;
    white-space: nowrap;
  }
}
</style>
