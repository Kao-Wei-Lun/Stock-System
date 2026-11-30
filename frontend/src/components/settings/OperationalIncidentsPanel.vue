<template>
  <section class="incident-panel" aria-label="故障偵測與復原">
    <header class="incident-head">
      <h3>故障偵測與復原</h3>
      <span v-if="!unavailable && active.length" class="incident-pill warning">{{ active.length }} 件待處理</span>
      <span v-else-if="!unavailable && isMonitoring" class="incident-pill healthy">無未結案事件</span>
    </header>

    <p v-if="unavailable" class="incident-note warning" role="status">
      {{ hasStatus ? "暫時無法更新故障紀錄，以下為上次結果。" : "暫時無法讀取故障紀錄，請確認服務連線。" }}
    </p>
    <p v-else-if="loading && !hasStatus" class="incident-note" role="status">正在讀取故障紀錄</p>
    <p v-else-if="!hasStatus" class="incident-note">目前後端未提供故障監控紀錄。</p>

    <template v-if="hasStatus">
      <div class="monitor-grid">
        <article class="monitor-card">
          <div class="monitor-head">
            <h4>獨立監管</h4>
            <span class="incident-pill" :class="watchdogTone">{{ watchdogLabel }}</span>
          </div>
          <p v-if="watchdog?.message" class="incident-note">{{ watchdog.message }}</p>
          <dl>
            <div><dt>最後回報</dt><dd>{{ formatTime(watchdog?.checked_at) }}</dd></div>
            <div><dt>最近偵測</dt><dd>{{ formatTime(watchdog?.last_detected_at) }}</dd></div>
            <div><dt>最近恢復</dt><dd>{{ formatTime(watchdog?.last_recovered_at) }}</dd></div>
          </dl>
        </article>
        <article class="monitor-card">
          <div class="monitor-head">
            <h4>應用程式監測</h4>
            <span class="incident-pill" :class="{ healthy: isMonitoring }">{{ applicationLabel }}</span>
          </div>
          <dl><div><dt>最後檢查</dt><dd>{{ formatTime(incidents?.checked_at) }}</dd></div></dl>
        </article>
      </div>

      <section v-if="active.length" aria-label="待處理事件">
        <h4>待處理事件</h4>
        <ul class="incident-list">
          <li v-for="item in active" :key="item.id" class="monitor-card" :class="{ 'incident-error': item.level === 'error' }">
            <div class="monitor-head">
              <strong>{{ item.title || "系統事件" }}</strong>
              <span class="incident-pill" :class="item.action === 'manual' ? 'warning' : 'idle'">{{ actionLabel(item.action) }}</span>
            </div>
            <p v-if="item.message" class="incident-note">{{ item.message }}</p>
            <p v-if="item.action_detail" class="incident-action">{{ item.action_detail }}</p>
            <dl>
              <div><dt>首次偵測</dt><dd>{{ formatTime(item.first_seen_at) }}</dd></div>
              <div><dt>最近確認</dt><dd>{{ formatTime(item.last_seen_at) }}</dd></div>
            </dl>
          </li>
        </ul>
      </section>

      <details v-if="recent.length" class="incident-history">
        <summary>最近恢復紀錄（{{ recent.length }} 件）</summary>
        <ul class="incident-list">
          <li v-for="item in recent" :key="`${item.id}:${item.recovered_at}`" class="monitor-card">
            <div class="monitor-head">
              <strong>{{ item.title || "系統事件" }}</strong>
              <span class="incident-pill healthy">已恢復</span>
            </div>
            <dl>
              <div><dt>首次偵測</dt><dd>{{ formatTime(item.first_seen_at) }}</dd></div>
              <div><dt>確認恢復</dt><dd>{{ formatTime(item.recovered_at) }}</dd></div>
            </dl>
          </li>
        </ul>
      </details>
    </template>
  </section>
</template>

<script setup>
import { computed } from "vue";

const props = defineProps({
  operations: { type: Object, default: null },
  loading: Boolean,
  unavailable: Boolean,
});

const watchdog = computed(() => props.operations?.watchdog);
const incidents = computed(() => props.operations?.incidents);
const hasStatus = computed(() => Boolean(watchdog.value || incidents.value));
const active = computed(() => Array.isArray(incidents.value?.active) ? incidents.value.active : []);
const recent = computed(() => Array.isArray(incidents.value?.recent) ? incidents.value.recent : []);
const isMonitoring = computed(() => incidents.value?.status === "monitoring" && Boolean(incidents.value.checked_at));
const applicationLabel = computed(() => {
  if (isMonitoring.value) return "監測中";
  return incidents.value?.status === "unavailable" ? "狀態無法確認" : "尚無檢查紀錄";
});

const watchdogStates = {
  healthy: { label: "監管正常", tone: "healthy" },
  watching: { label: "持續確認", tone: "warning" },
  recovering: { label: "自動復原中", tone: "warning" },
  action_required: { label: "需人工處理", tone: "error" },
  paused: { label: "已暫停", tone: "idle" },
  unconfigured: { label: "未啟用", tone: "idle" },
  unavailable: { label: "狀態無法確認", tone: "warning" },
};
const watchdogState = computed(() => watchdogStates[watchdog.value?.status]);
const watchdogLabel = computed(() => watchdogState.value?.label || "尚無監管資訊");
const watchdogTone = computed(() => watchdogState.value?.tone || "idle");

function actionLabel(action) {
  return { automatic: "自動處理", manual: "需人工處理" }[action] || "待確認";
}

const taipeiTime = new Intl.DateTimeFormat("zh-TW", {
  timeZone: "Asia/Taipei",
  dateStyle: "short",
  timeStyle: "medium",
  hour12: false,
});

function formatTime(value) {
  if (!value) return "—";
  const stamp = new Date(value);
  return Number.isNaN(stamp.getTime()) ? "—" : taipeiTime.format(stamp);
}
</script>

<style scoped>
.incident-panel, .monitor-card {
  min-width: 0;
  padding: 14px;
  border: 1px solid var(--border2);
  border-radius: 8px;
  background: rgba(13, 20, 32, 0.92);
}
.incident-panel, .monitor-card, .monitor-grid, .incident-list {
  display: grid;
  gap: 10px;
}
.incident-head, .monitor-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px 10px;
}
.incident-head h3 { font-size: 15px; }
.monitor-head h4, .incident-panel h4, .monitor-head strong { font-size: 13px; }
.monitor-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.monitor-card { background: rgba(8, 14, 24, 0.7); }
.incident-list { padding: 0; margin: 8px 0 0; list-style: none; }
.incident-error { border-color: rgba(255, 91, 120, 0.4); }
.incident-pill {
  border: 1px solid currentColor;
  border-radius: 999px;
  padding: 3px 8px;
  font-size: 11px;
  color: var(--text2);
}
.incident-pill.healthy { color: var(--green); }
.incident-pill.warning, .incident-note.warning { color: var(--amber); }
.incident-pill.error { color: var(--red); }
.incident-note, .incident-action { font-size: 12px; line-height: 1.6; overflow-wrap: anywhere; }
.incident-note { color: var(--text2); }
.incident-action { color: var(--cyan); }
.incident-history summary { cursor: pointer; font-size: 12px; }
dl { display: flex; flex-wrap: wrap; gap: 6px 14px; font-size: 11px; }
dl div { display: flex; flex-wrap: wrap; gap: 2px 6px; }
dt { color: var(--text3); }
dd { margin: 0; color: var(--text2); }
@media (max-width: 720px) {
  .monitor-grid { grid-template-columns: 1fr; }
}
</style>
