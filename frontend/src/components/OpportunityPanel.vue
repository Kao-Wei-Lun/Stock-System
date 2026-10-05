<template>
  <section class="opportunities" aria-label="盤中機會追蹤">
    <div class="head"><strong>盤中機會追蹤</strong><button @click="load" :disabled="loading">重新整理</button></div>
    <p>沿用盤後凍結計畫；價格觸發不是成交或獲利保證。</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="!snapshot.items?.length">{{ snapshot.notice || '尚無可追蹤計畫，等待盤後產生條件完整的股票名單。' }}</p>
    <p v-if="snapshot.as_of">更新：{{ formatTime(snapshot.as_of) }}<span v-if="stale"> · 追蹤快照已超過 3 分鐘，請勿當成即時訊號</span></p>
    <p v-if="snapshot.omitted_plans">另有 {{ snapshot.omitted_plans }} 個計畫超過本輪追蹤上限。</p>
    <article v-for="item in snapshot.items || []" :key="item.plan_id">
      <div class="head"><strong>{{ item.ticker }}</strong><span>{{ item.status_label || item.execution_status }}</span></div>
      <p>{{ strategyName(item.strategy_id) }} · {{ item.signal_date }} 的計畫</p>
      <dl><dt>觸發價</dt><dd>{{ price(item.entry_trigger) }}</dd><dt>追價上限</dt><dd>{{ price(item.max_entry_price) }}</dd><dt>失效價</dt><dd>{{ price(item.stop_price) }}</dd></dl>
      <p>資料：{{ qualityName(item.quality) }} · {{ formatTime(item.last_bar_time) }}</p>
      <p v-for="reason in item.reasons || []" :key="reason">{{ reason }}</p>
    </article>
    <details v-if="snapshot.events?.length"><summary>今日狀態變化（{{ snapshot.events.length }}）</summary>
      <p v-for="event in snapshot.events" :key="event.event_id">{{ event.ticker }} · {{ event.label }} · {{ formatTime(event.bar_time) }}<br>{{ event.reason }}<span v-if="event.delayed_observation">（回補辨識）</span></p>
    </details>
    <p>同時段量比、族群與個人部位資料不足時不推估風險額度。</p>
  </section>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue';
const snapshot = ref({ items: [], events: [] });
const loading = ref(false);
const error = ref('');
const clock = ref(Date.now());
let timer, controller;
const stale = computed(() => snapshot.value.as_of && clock.value - Date.parse(snapshot.value.as_of) > 180000);
const price = value => value == null ? '—' : Number(value).toFixed(2);
const formatTime = value => value ? new Date(value).toLocaleString('zh-TW', { timeZone: 'Asia/Taipei', hour12: false }) : '未取得';
const strategyName = value => ({ stock_compression_breakout: '收斂突破', stock_trend_pullback: '趨勢拉回再轉強' }[value] || '研究計畫');
const qualityName = value => ({ current: '已更新', gap: '缺棒，停止判定', stale: '資料過期', unavailable: '未取得', revised: '歷史資料異動，停止判定' }[value] || '未驗證');
async function load() {
  if (loading.value) return;
  loading.value = true; error.value = ''; controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 10000);
  try {
    const response = await fetch('/api/opportunities', { signal: controller.signal });
    if (!response.ok) throw new Error('盤中追蹤暫時不可用');
    snapshot.value = await response.json(); clock.value = Date.now();
  } catch (err) { error.value = '無法更新盤中追蹤，保留的紀錄可能已過期。'; }
  finally { clearTimeout(timeout); loading.value = false; }
}
onMounted(() => { load(); timer = setInterval(() => { clock.value = Date.now(); if (!document.hidden) load(); }, 60000); });
onUnmounted(() => { clearInterval(timer); controller?.abort(); });
</script>

<style scoped>
.opportunities { margin-bottom: 18px; padding: 12px; border: 1px solid var(--border, #555); border-radius: 8px; color: var(--text1, inherit); }
.head { display: flex; justify-content: space-between; gap: 8px; align-items: center; }
p { font-size: 12px; line-height: 1.6; color: var(--text2, inherit); }
article { border-top: 1px solid var(--border, #555); padding-top: 10px; margin-top: 10px; }
dl { display: grid; grid-template-columns: 1fr 1fr; gap: 5px; font-size: 12px; }
dd { margin: 0; text-align: right; font-variant-numeric: tabular-nums; }
button, summary { cursor: pointer; }
button { color: var(--text1, #e5f5ff); background: transparent; border: 1px solid var(--border, #415565); border-radius: 5px; padding: 4px 8px; }
button:disabled { opacity: .6; cursor: wait; }
</style>
