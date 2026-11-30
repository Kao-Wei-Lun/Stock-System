<template>
  <header class="app-navbar" :class="{ 'asset-mode': workspacePage === 'assets' }">
    <div class="brand-block">
      <div class="brand-kicker">Workflow Trading OS</div>
      <button class="brand-mark" type="button" @click="$emit('navigate', 'overview')">
        Quant<span>Vision</span>
      </button>
    </div>

    <nav class="workspace-nav" aria-label="工作區導覽">
      <button
        v-for="item in navItems"
        :key="item.key"
        class="workspace-nav-btn"
        :class="{ active: workspacePage === item.key }"
        :aria-current="workspacePage === item.key ? 'page' : undefined"
        type="button"
        :title="`${item.label} · ${item.shortcut}`"
        @click="$emit('navigate', item.key)"
      >
        <span class="workspace-nav-label">{{ item.label }}</span>
        <span class="workspace-nav-hint">{{ item.hint }}</span>
      </button>
    </nav>

    <div class="navbar-tools">
      <div ref="rootRef" class="search-wrap">
        <span class="search-icon" aria-hidden="true">⌕</span>
        <input
          ref="searchInputRef"
          :value="searchQuery"
          type="text"
          placeholder="搜尋代號或名稱..."
          autocomplete="off"
          role="combobox"
          aria-label="搜尋代號或名稱"
          aria-autocomplete="list"
          aria-controls="navbar-symbol-results"
          :aria-expanded="searchOpen"
          :aria-activedescendant="searchOpen && activeResult >= 0 ? searchOptionId(activeResult) : undefined"
          @input="onSearchInput"
          @keydown="onSearchKey"
        >
        <button
          class="search-command-badge"
          type="button"
          title="Ctrl/Cmd + K"
          aria-label="開啟命令選單"
          @click="$emit('open-command-palette')"
        >
          ⌘K
        </button>

        <div id="navbar-symbol-results" class="search-dropdown" :class="{ open: searchOpen }" role="listbox" aria-label="標的搜尋結果">
          <button
            v-for="(result, index) in searchResults"
            :key="result.ticker"
            :id="searchOptionId(index)"
            class="search-item"
            type="button"
            role="option"
            tabindex="-1"
            :aria-selected="activeResult === index"
            @mousedown.prevent
            @click="$emit('select-search-result', result)"
          >
            <div class="search-item-main">
              <span class="st">{{ result.ticker }}</span>
              <span class="sn">{{ formatSearchMeta(result) }}</span>
            </div>
            <span v-if="searchResultTag(result)" class="search-tag">{{ searchResultTag(result) }}</span>
          </button>
        </div>
      </div>

      <div v-if="workspacePage === 'terminal'" class="tf-btns">
        <button
          v-for="timeframe in timeframeOptions"
          :key="timeframe.label"
          class="tf-btn"
          :class="{ active: currentPeriod === timeframe.tf && currentInterval === timeframe.iv }"
          type="button"
          @click="$emit('set-timeframe', timeframe)"
        >
          {{ timeframe.label }}
        </button>
      </div>

      <button class="heatmap-link" type="button" @click="$emit('open-heatmap')">
        Heatmap
      </button>

      <div class="market-pills" aria-label="市場例行交易時段">
        <div v-for="market in marketSessions" :key="market.name" class="mpill" :title="market.description">
          <span class="dot" :class="market.open ? 'live' : 'closed'" aria-hidden="true"></span>
          <span :aria-label="market.description">{{ market.name }}</span>
        </div>
      </div>

      <div class="fubon-badge" :class="fubonStatusClass" :title="fubonStatusTitle">
        <span class="fubon-badge-dot"></span>
        <span>{{ fubonStatusLabel }}</span>
      </div>

      <div class="quote-badge" :class="quoteStatusClass" :title="quoteDescription">
        <span class="quote-badge-dot"></span>
        <span>{{ quoteStatusLabel }}</span>
        <time v-if="quoteTime" :datetime="quoteTime">{{ quoteClockLabel }}</time>
      </div>

      <details class="mobile-market-context">
        <summary>行情狀態</summary>
        <div class="mobile-context-panel">
          <p>{{ fubonStatusLabel }} · {{ wsConnected ? '應用行情連線正常' : '應用行情連線中斷' }}</p>
          <p>{{ quoteDescription }}</p>
          <p>市場例行交易時段（依當地時區，國定假日以交易所公告為準）</p>
          <ul>
            <li v-for="market in marketSessions" :key="market.name">{{ market.description }}</li>
          </ul>
          <button class="heatmap-link" type="button" @click="openMobileHeatmap">熱力圖</button>
          <button class="heatmap-link" type="button" @click="openMobileAlert">新增警報</button>
        </div>
      </details>

      <div v-if="workspacePage === 'review'" class="review-switch">
        <button
          class="review-switch-btn"
          :class="{ active: reviewTab === 'journal' }"
          type="button"
          @click="$emit('set-review-tab', 'journal')"
        >
          交易日誌
        </button>
        <button
          class="review-switch-btn"
          :class="{ active: reviewTab === 'backtest' }"
          type="button"
          @click="$emit('set-review-tab', 'backtest')"
        >
          系統回測
        </button>
      </div>

      <div class="nav-actions">
        <button class="action-btn" type="button" title="新增警報" @click="$emit('open-alert-modal')">
          🔔
        </button>
        <div class="action-btn status" :class="wsConnected ? 'live' : 'warn'" title="WebSocket 狀態" role="img" :aria-label="wsConnected ? '應用行情連線正常' : '應用行情連線中斷'">
          📡
        </div>
      </div>
    </div>
  </header>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { quoteDisplayState } from "../utils/realtimeQuote";

const props = defineProps({
  workspacePage: { type: String, required: true },
  reviewTab: { type: String, default: "journal" },
  searchQuery: { type: String, required: true },
  searchResults: { type: Array, required: true },
  searchOpen: { type: Boolean, required: true },
  timeframeOptions: { type: Array, required: true },
  currentPeriod: { type: String, required: true },
  currentInterval: { type: String, required: true },
  marketStatus: { type: Object, required: true },
  wsConnected: { type: Boolean, required: true },
  fubonStatus: { type: String, default: "unconfigured" },
  fubonProgress: {
    type: Object,
    default: () => ({ connected: 0, configured: 0 }),
  },
  activeQuote: { type: Object, default: () => ({}) },
});

const emit = defineEmits([
  "navigate",
  "set-review-tab",
  "search-change",
  "submit-search",
  "select-search-result",
  "close-search",
  "set-timeframe",
  "open-heatmap",
  "open-alert-modal",
  "open-command-palette",
]);

const navItems = [
  { key: "overview", label: "總覽", hint: "盤前觀察", shortcut: "Alt+1" },
  { key: "terminal", label: "終端", hint: "盤中決策", shortcut: "Alt+2" },
  { key: "institutional", label: "籌碼", hint: "盤後研究", shortcut: "Alt+3" },
  { key: "review", label: "復盤", hint: "日誌回測", shortcut: "Alt+4" },
  { key: "assets", label: "資產", hint: "個人資產", shortcut: "Alt+5" },
  { key: "paper-trading", label: "模擬", hint: "TMF 練習", shortcut: "Alt+6" },
  { key: "settings", label: "設定", hint: "帳號連線", shortcut: "Alt+7" },
];

const rootRef = ref(null);
const searchInputRef = ref(null);
const activeResult = ref(-1);
const now = ref(Date.now());
let statusTimer;

const quoteTime = computed(() => {
  const value = props.activeQuote?.quote_timestamp || props.activeQuote?.synced_at;
  if (!value) return "";
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? date.toISOString() : "";
});
const quoteClockLabel = computed(() => quoteTime.value ? new Date(quoteTime.value).toLocaleTimeString("zh-TW", { timeZone: "Asia/Taipei", hour12: false }) : "");
const quoteStatusLabel = computed(() => {
  const state = quoteDisplayState(props.activeQuote, Math.max(now.value, Date.now()));
  return {
    missing: "報價待確認", degraded: "來源退避", stale: "報價較舊",
    closed: "休市快照", live: "即時報價", delayed: "延遲報價", snapshot: "報價快照",
  }[state];
});

const quoteStatusClass = computed(() => ({
  live: quoteStatusLabel.value === "即時報價",
  delayed: quoteStatusLabel.value !== "即時報價",
}));
const quoteDescription = computed(() => {
  const time = quoteTime.value ? new Date(quoteTime.value).toLocaleString("zh-TW", { timeZone: "Asia/Taipei", hour12: false }) : "未取得";
  const qualifier = props.activeQuote?.quote_timestamp ? "報價時間" : "同步時間";
  const source = props.activeQuote?.source;
  return [quoteStatusLabel.value, `${qualifier} ${time}${quoteTime.value ? "（台北）" : ""}`, source ? `來源 ${source}` : ""].filter(Boolean).join(" · ");
});
const marketSessions = computed(() => [
  { name: "NYSE", open: props.marketStatus.nyseOpen },
  { name: "NASDAQ", open: props.marketStatus.nasdaqOpen },
  { name: "TSE", open: props.marketStatus.tseOpen },
].map(market => ({ ...market, description: `${market.name} 例行時段${market.open ? "內" : "外"}` })));

const fubonStatusLabel = computed(() => ({
  connected: "富邦已連線",
  connecting: props.fubonProgress?.configured > 0
    ? `連線中 ${props.fubonProgress.connected || 0}/${props.fubonProgress.configured}`
    : "連線中",
  error: "連線錯誤",
  disconnected: "富邦待命",
  unconfigured: "未設定",
}[props.fubonStatus] || "未設定"));

const fubonStatusClass = computed(() => ({
  connected: props.fubonStatus === "connected",
  connecting: props.fubonStatus === "connecting",
  error: props.fubonStatus === "error",
  disconnected: props.fubonStatus === "disconnected",
  unconfigured: props.fubonStatus === "unconfigured",
}));

const fubonStatusTitle = computed(() => `富邦連線狀態：${fubonStatusLabel.value}`);

function searchResultTag(result) {
  if (result?.asset_class === "futopt") {
    return result?.instrument_type === "option" ? "選擇權" : "期貨";
  }
  if (result?.market === "TW") return "台股";
  if (result?.market === "HK") return "港股";
  if (result?.market === "INDEX") return "指數";
  return "";
}

function formatSearchMeta(result) {
  const name = String(result?.name || result?.ticker || "");
  const exchange = String(result?.exchange || "");
  return exchange && exchange !== name ? `${name} · ${exchange}` : name;
}

function handleDocumentClick(event) {
  if (!rootRef.value?.contains(event.target)) {
    emit("close-search");
  }
}

function searchOptionId(index) {
  return `navbar-symbol-option-${index}`;
}

function onSearchInput(event) {
  activeResult.value = -1;
  emit("search-change", event.target.value);
}

function onSearchKey(event) {
  if (event.isComposing) return;
  if (event.key === "Escape" && (props.searchOpen || props.searchQuery)) {
    event.preventDefault();
    event.stopPropagation();
    emit("close-search");
    return;
  }
  if (event.key === "Enter") {
    event.preventDefault();
    const selected = props.searchOpen && props.searchResults[activeResult.value];
    if (selected) emit("select-search-result", selected);
    else emit("submit-search");
    return;
  }
  if (!props.searchOpen || !props.searchResults.length || !["ArrowDown", "ArrowUp"].includes(event.key)) return;
  event.preventDefault();
  const length = props.searchResults.length;
  const start = activeResult.value;
  activeResult.value = event.key === "ArrowDown" ? (start + 1) % length : (start <= 0 ? length - 1 : start - 1);
  nextTick(() => document.getElementById(searchOptionId(activeResult.value))?.scrollIntoView?.({ block: "nearest" }));
}

function openMobileHeatmap(event) {
  event.target.closest("details").open = false;
  emit("open-heatmap");
}

function openMobileAlert(event) {
  event.target.closest("details").open = false;
  emit("open-alert-modal");
}

watch(() => [props.searchOpen, props.searchResults], () => { activeResult.value = -1; });

function focusSearchInput() {
  searchInputRef.value?.focus();
  searchInputRef.value?.select?.();
}

defineExpose({
  focusSearchInput,
});

onMounted(() => {
  window.addEventListener("click", handleDocumentClick);
  statusTimer = window.setInterval(() => { now.value = Date.now(); }, 15_000);
});

onBeforeUnmount(() => {
  window.removeEventListener("click", handleDocumentClick);
  window.clearInterval(statusTimer);
});
</script>

<style scoped>
.app-navbar {
  display: grid;
  grid-template-areas: "brand nav tools";
  grid-template-columns: auto minmax(680px, 1.15fr) minmax(520px, max-content);
  gap: 18px;
  align-items: center;
  padding: 14px 20px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
  background: linear-gradient(180deg, rgba(8, 12, 19, 0.98), rgba(10, 15, 24, 0.96));
}

.brand-block {
  grid-area: brand;
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 250px;
}

.brand-kicker {
  font-size: 11px;
  letter-spacing: 0.16em;
  text-transform: uppercase;
  color: rgba(144, 222, 255, 0.68);
}

.brand-mark {
  border: 0;
  background: transparent;
  color: #f5fbff;
  font-size: 28px;
  font-weight: 700;
  cursor: pointer;
  padding: 0;
  text-align: left;
}

.brand-mark span {
  color: #90deff;
}

.workspace-nav {
  grid-area: nav;
  display: grid;
  grid-template-columns: repeat(7, minmax(88px, 1fr));
  gap: 10px;
  width: 100%;
  min-width: 0;
}

.workspace-nav-btn {
  min-width: 0;
  min-height: 66px;
  border: 1px solid rgba(255, 255, 255, 0.08);
  border-radius: 14px;
  background: rgba(255, 255, 255, 0.03);
  color: rgba(230, 241, 255, 0.78);
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  justify-content: center;
  gap: 4px;
  cursor: pointer;
  overflow: hidden;
}

.workspace-nav-btn.active {
  border-color: rgba(144, 222, 255, 0.5);
  background: linear-gradient(135deg, rgba(38, 74, 112, 0.42), rgba(17, 35, 52, 0.88));
  color: #f5fbff;
}

.workspace-nav-label {
  font-weight: 700;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.workspace-nav-hint {
  font-size: 11px;
  color: rgba(196, 211, 226, 0.72);
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.navbar-tools {
  grid-area: tools;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 12px;
  min-width: 0;
  flex-wrap: wrap;
  justify-self: end;
}

.search-wrap {
  position: relative;
  display: block;
  flex: 1 1 280px;
  min-width: min(280px, 100%);
  max-width: 340px;
  width: min(340px, 100%);
  height: auto;
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
}

.search-wrap input {
  width: 100%;
  border: 1px solid rgba(255, 255, 255, 0.08);
  border-radius: 14px;
  background: rgba(255, 255, 255, 0.04);
  color: #f5fbff;
  padding: 12px 78px 12px 34px;
  outline: none;
}

.search-icon {
  position: absolute;
  left: 12px;
  top: 50%;
  transform: translateY(-50%);
  color: rgba(196, 211, 226, 0.7);
}

.search-command-badge {
  position: absolute;
  right: 8px;
  top: 50%;
  transform: translateY(-50%);
  border: 1px solid rgba(255, 255, 255, 0.08);
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.04);
  color: rgba(230, 241, 255, 0.82);
  padding: 4px 8px;
  cursor: pointer;
}

.search-dropdown {
  position: absolute;
  left: 0;
  right: 0;
  top: calc(100% + 8px);
  display: none;
  flex-direction: column;
  gap: 6px;
  padding: 8px;
  border-radius: 14px;
  border: 1px solid rgba(255, 255, 255, 0.08);
  background: rgba(11, 17, 26, 0.98);
  box-shadow: 0 14px 30px rgba(0, 0, 0, 0.28);
  z-index: 20;
  max-height: min(400px, 55dvh);
  overflow-y: auto;
}

.search-dropdown.open {
  display: flex;
}

.search-item {
  border: 0;
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.03);
  color: #f5fbff;
  padding: 10px 12px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  cursor: pointer;
}

.search-item[aria-selected="true"] {
  background: #1b3b52;
  outline: 1px solid #75c9e6;
  outline-offset: -1px;
}

.search-wrap input:focus-visible {
  border-color: #75c9e6;
}

.search-item-main {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.st {
  font-weight: 700;
}

.sn {
  font-size: 12px;
  color: rgba(196, 211, 226, 0.72);
}

.search-tag {
  font-size: 11px;
  color: #90deff;
}

.tf-btns,
.market-pills,
.review-switch,
.nav-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.tf-btn,
.heatmap-link,
.review-switch-btn,
.action-btn {
  border: 1px solid rgba(255, 255, 255, 0.08);
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.04);
  color: rgba(230, 241, 255, 0.82);
  padding: 8px 10px;
  cursor: pointer;
  flex: 0 0 auto;
  white-space: nowrap;
}

.tf-btn.active,
.review-switch-btn.active {
  border-color: rgba(144, 222, 255, 0.5);
  color: #f5fbff;
  background: rgba(56, 119, 179, 0.18);
}

.mpill,
.fubon-badge,
.quote-badge {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.04);
  color: rgba(230, 241, 255, 0.82);
  border: 1px solid rgba(255, 255, 255, 0.08);
  font-size: 12px;
}

.dot,
.fubon-badge-dot,
.quote-badge-dot {
  width: 8px;
  height: 8px;
  border-radius: 999px;
  background: #6b7d91;
}

.dot.live,
.fubon-badge.connected .fubon-badge-dot,
.quote-badge.live .quote-badge-dot,
.action-btn.status.live {
  background: #5dd39e;
}

.dot.closed,
.quote-badge.delayed .quote-badge-dot,
.action-btn.status.warn {
  background: #ff8c42;
}

.fubon-badge.error .fubon-badge-dot {
  background: #ff5a5f;
}

.action-btn.status {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 38px;
  height: 38px;
}

.mobile-market-context {
  display: none;
}

@media (max-width: 1500px) {
  .app-navbar {
    grid-template-areas: "brand tools" "nav nav";
    grid-template-columns: auto minmax(0, 1fr);
    gap: 8px 14px;
    padding: 10px 14px;
  }

  .brand-block {
    min-width: 0;
  }

  .workspace-nav-btn {
    min-height: 52px;
    padding: 6px 10px;
  }
}

.app-navbar.asset-mode {
  grid-template-areas: "brand nav tools";
  grid-template-columns: auto minmax(420px, 1fr) minmax(360px, max-content);
  gap: 12px;
  padding: 10px 16px;
}

.app-navbar.asset-mode .brand-block {
  min-width: 170px;
  gap: 2px;
}

.app-navbar.asset-mode .brand-kicker {
  display: none;
}

.app-navbar.asset-mode .brand-mark {
  font-size: 22px;
}

.app-navbar.asset-mode .workspace-nav {
  grid-template-columns: repeat(7, minmax(48px, 1fr));
  gap: 6px;
}

.app-navbar.asset-mode .workspace-nav-btn {
  min-height: 44px;
  padding: 6px 8px;
  border-radius: 10px;
  align-items: center;
}

.app-navbar.asset-mode .workspace-nav-hint {
  display: none;
}

.app-navbar.asset-mode .navbar-tools {
  flex-wrap: nowrap;
  gap: 8px;
}

.app-navbar.asset-mode .search-wrap {
  flex: 0 1 220px;
  min-width: 180px;
  max-width: 240px;
}

.app-navbar.asset-mode .market-pills {
  display: none;
}

@media (max-width: 1900px) and (min-width: 1501px) {
  .app-navbar {
    grid-template-areas:
      "brand tools"
      "nav nav";
    grid-template-columns: auto minmax(0, 1fr);
  }

  .navbar-tools {
    justify-self: end;
  }

  .workspace-nav {
    grid-template-columns: repeat(7, minmax(120px, 1fr));
  }
}

@media (max-width: 1100px) {
  .app-navbar.asset-mode {
    grid-template-areas:
      "brand tools"
      "nav nav";
    grid-template-columns: auto minmax(0, 1fr);
    align-items: center;
  }

  .app-navbar.asset-mode .navbar-tools {
    justify-self: end;
  }

  .app-navbar.asset-mode .workspace-nav-btn {
    min-height: 38px;
  }
}

@media (max-width: 980px) {
  .app-navbar,
  .app-navbar.asset-mode {
    grid-template-areas: "brand tools" "nav nav";
    grid-template-columns: auto minmax(0, 1fr);
    gap: 6px 8px;
    padding: 8px 10px;
    position: relative;
    z-index: 4;
  }

  .brand-block,
  .app-navbar.asset-mode .brand-block {
    min-width: 0;
  }

  .brand-kicker,
  .workspace-nav-hint {
    display: none;
  }

  .brand-mark,
  .app-navbar.asset-mode .brand-mark {
    font-size: 19px;
  }

  .navbar-tools,
  .app-navbar.asset-mode .navbar-tools {
    width: 100%;
    gap: 5px;
    flex-wrap: nowrap;
  }

  .search-wrap,
  .app-navbar.asset-mode .search-wrap {
    display: block;
    flex: 1 1 auto;
    min-width: 0;
    max-width: min(360px, 100%);
    width: auto;
  }

  .search-wrap input {
    font-size: 16px;
    min-height: 42px;
    border-radius: 8px;
    padding: 7px 7px 7px 24px;
  }

  .search-icon {
    left: 7px;
  }

  .search-command-badge,
  .tf-btns,
  .navbar-tools > .heatmap-link,
  .fubon-badge,
  .market-pills,
  .nav-actions,
  .review-switch,
  .quote-badge,
  .app-navbar.asset-mode .quote-badge {
    display: none;
  }

  .mobile-market-context {
    display: block;
    flex: 0 0 auto;
  }

  .mobile-market-context summary {
    display: flex;
    align-items: center;
    min-height: 42px;
    padding: 4px 7px;
    border: 1px solid rgba(255, 255, 255, 0.12);
    border-radius: 8px;
    color: #d4e7ff;
    font-size: 12px;
    cursor: pointer;
  }

  .mobile-context-panel {
    position: absolute;
    z-index: 22;
    inset: 53px 10px auto;
    padding: 12px;
    border: 1px solid #385478;
    border-radius: 10px;
    background: #142136;
    color: #e3effc;
    font-size: 13px;
    line-height: 1.6;
  }

  .mobile-context-panel ul {
    padding-inline-start: 1.35em;
    margin-block: 4px;
  }

  .workspace-nav,
  .app-navbar.asset-mode .workspace-nav {
    grid-template-columns: repeat(7, minmax(0, 1fr));
    gap: 4px;
  }

  .workspace-nav-btn,
  .app-navbar.asset-mode .workspace-nav-btn {
    min-height: 44px;
    padding: 4px;
    border-radius: 8px;
    align-items: center;
  }

  .workspace-nav-label,
  .app-navbar.asset-mode .workspace-nav-label {
    font-size: 12px;
  }
}
</style>
