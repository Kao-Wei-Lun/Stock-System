<template>
  <section class="opportunities" aria-label="盤中機會追蹤">
    <div class="head"><strong>盤中機會追蹤</strong><button @click="load()" :disabled="loading">重新整理</button></div>
    <p>追蹤盤後計畫與當日新增觀察；價格觸發不是成交或獲利保證。新研究候選僅供觀察。</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="displayNotice" role="status">{{ displayNotice }}</p>
    <p v-else-if="snapshot.market_session && snapshot.market_session.status !== 'open'" role="status">{{ snapshot.notice }}</p>
    <p v-else-if="!error && !snapshot.items?.length">{{ snapshot.notice || '尚無可追蹤計畫，等待盤後產生條件完整的股票名單。' }}</p>
    <p v-if="snapshot.as_of">更新：{{ formatTime(snapshot.as_of) }}<span v-if="stale && !displayNotice"> · 追蹤快照已超過 3 分鐘，請勿當成即時訊號</span></p>
    <div v-if="snapshot.previous_session" class="head">
      <p>{{ snapshot.previous_session.date }} 已封存 {{ snapshot.previous_session.plan_count }} 項計畫、{{ snapshot.previous_session.discovery_count }} 項市場觀察。</p>
      <button @click="load(snapshot.previous_session.date)" :disabled="loading">查閱上一交易日</button>
    </div>
    <button v-if="selectedDay" @click="load(null)" :disabled="loading">回到今日</button>
    <p v-if="snapshot.omitted_plans">另有 {{ snapshot.omitted_plans }} 個計畫超過本輪追蹤上限。</p>
    <details v-if="snapshot.pipeline?.evaluation"><summary>掃描時效與候選佇列</summary>
      <p>確認耗時 {{ snapshot.pipeline.evaluation.duration_seconds }} 秒；有效 {{ snapshot.pipeline.evaluation.current_count }}／{{ snapshot.pipeline.evaluation.tracked_stocks }} 檔。</p>
      <p>全市場更新：{{ formatTime(snapshot.pipeline.market?.as_of) }}；分鐘採集：{{ formatTime(snapshot.pipeline.minutes?.completed_at) }}；採集失敗 {{ snapshot.pipeline.minutes?.failures?.length ?? '未知' }} 檔。</p>
      <p v-for="row in snapshot.queue || []" :key="row.plan_id">{{ row.ticker }}：{{ row.reason }}<span v-if="row.created_at"> · 首次建立 {{ formatTime(row.created_at) }}</span></p>
    </details>
    <div aria-label="股票市場與產業廣度" class="market-breadth">
      <strong>股票市場與產業廣度</strong>
      <template v-if="snapshot.market_breadth?.markets?.length">
        <p>{{ breadthStatus(snapshot.market_breadth.status) }} · 資料截止：{{ formatTime(snapshot.market_breadth.data_cutoff) }}<span v-if="breadthStale"> · 歷史快照，請勿當成即時訊號</span></p>
        <p>涵蓋率以資料庫股票名冊為分母；上漲占比以有效報價樣本為分母。</p>
        <div v-for="market in snapshot.market_breadth.markets" :key="market.market">
          <p><strong>{{ market.market === 'TSE' ? '上市' : '上櫃' }}</strong> · {{ breadthStatus(market.status) }}<br>
            有效 {{ market.valid_count }}／名冊 {{ market.universe_count }} 檔 · 涵蓋率 {{ percent(market.coverage_pct) }}<br>
            漲 {{ market.up }}／跌 {{ market.down }}／平 {{ market.unchanged }} · 缺資料 {{ market.unavailable }}<br>
            有效樣本上漲占比 {{ percent(market.observed_up_pct) }}</p>
          <details><summary>來源日期與缺資料原因</summary>
            <p>行情日期：{{ market.snapshot_date || '未取得' }}；名冊行情日期：{{ market.universe_dates?.join('、') || '未取得' }}<br>未納入名冊的股票樣本：{{ market.unregistered_stock_count }} 檔</p>
            <p v-if="market.reason">{{ market.reason }}</p>
            <p v-for="reason in market.exclusions || []" :key="reason.code">{{ reason.reason }}：{{ reason.count }} 檔</p>
          </details>
        </div>
        <details v-if="snapshot.market_breadth.sectors?.length"><summary>產業廣度（{{ snapshot.market_breadth.sectors.length }} 類）</summary>
          <p v-for="sector in snapshot.market_breadth.sectors" :key="sector.sector">{{ sector.sector }}：有效 {{ sector.valid_count }}／{{ sector.universe_count }} 檔 · 漲 {{ sector.up }}／跌 {{ sector.down }}／平 {{ sector.unchanged }} · 上漲占比 {{ percent(sector.observed_up_pct) }} · 缺資料 {{ sector.unavailable }}</p>
        </details>
        <p>{{ snapshot.market_breadth.notice }}</p>
      </template>
      <p v-else>尚無新版市場廣度快照，等待交易時段更新；不能以觀察名單推定全市場漲跌。</p>
    </div>
    <div v-if="snapshot.watchlist_breadth" aria-label="觀察名單廣度">
      <strong>追蹤股票名單廣度（非全市場）</strong>
      <p>可用 {{ snapshot.watchlist_breadth.valid_count }}／{{ snapshot.watchlist_breadth.total_count }} 檔 · 漲 {{ snapshot.watchlist_breadth.up }}／跌 {{ snapshot.watchlist_breadth.down }}／平 {{ snapshot.watchlist_breadth.unchanged }} · 缺資料 {{ snapshot.watchlist_breadth.unavailable }}</p>
      <details v-if="snapshot.watchlist_breadth.sectors?.length"><summary>名單內產業分布</summary>
        <p v-for="sector in snapshot.watchlist_breadth.sectors" :key="sector.sector">{{ sector.sector }}：漲 {{ sector.up }}／跌 {{ sector.down }}／平 {{ sector.unchanged }} · 缺資料 {{ sector.unavailable }}</p>
      </details>
      <p>{{ snapshot.watchlist_breadth.notice }}</p>
    </div>
    <CapitalFlowPanel />
    <PortfolioBudgetPanel :snapshot-as-of="snapshot.as_of" />
    <CalendarMonitorPanel />
    <MinuteDataHealthPanel />
    <ObservationPlanCard />
    <ResearchResultsPanel />
    <details v-if="snapshot.market_discovery" aria-label="全市場觀察候選"><summary>全市場觀察候選（{{ snapshot.market_discovery.items?.length || 0 }}）</summary>
      <p>{{ snapshot.market_discovery.notice }}</p>
      <p>多日特徵可用 {{ snapshot.market_discovery.feature_coverage ?? '未提供' }} 檔；盤中抗跌基準為有效樣本中位數，非加權指數。</p>
      <p>有效來源樣本 {{ snapshot.market_discovery.valid_sample_count }} 檔；時間 {{ formatTime(snapshot.market_discovery.as_of) }}。歷史對照 {{ snapshot.market_discovery.historical_sample_dates?.length || 0 }} 天。</p>
      <p v-for="row in snapshot.market_discovery.items || []" :key="row.ticker">{{ row.ticker }} {{ row.name }} · {{ row.sector }}<br>{{ row.price }} · {{ row.change_pct }}% · 來源成交量 {{ row.volume }}<br>{{ row.research_labels?.map(researchName).join('、') || '快照觀察' }}<br>僅觀察；前五次入選 {{ row.previous_seen_dates?.length || 0 }} 次</p>
    </details>
    <article v-for="item in snapshot.items || []" :key="item.plan_id">
      <div class="head"><strong>{{ item.ticker }}</strong><span>{{ item.status_label || item.execution_status }}</span></div>
      <p>{{ strategyName(item.strategy_id) }} · {{ item.signal_date }} 的計畫</p>
      <p v-if="item.created_at">當日候選建立：{{ formatTime(item.created_at) }}；只確認建立後的完成棒。{{ item.research_only ? '新規則尚在研究，不列為可執行訊號。' : '' }}</p>
      <p v-if="item.research_labels?.length">觀察型態：{{ item.research_labels.map(researchName).join('、') }}</p>
      <p v-if="item.opening_retest">開盤區間回測研究：{{ item.opening_retest.reason }}</p>
      <dl><dt>觸發價</dt><dd>{{ price(item.entry_trigger) }}</dd><dt>追價上限</dt><dd>{{ price(item.max_entry_price) }}</dd><dt>失效價</dt><dd>{{ price(item.stop_price) }}</dd></dl>
      <p>資料：{{ qualityName(item.quality) }} · {{ formatTime(item.last_bar_time) }}</p>
      <details v-if="item.minute_coverage"><summary>分鐘缺口與修復</summary><p>缺少 {{ item.minute_coverage.missing_minutes }} 分鐘；無成交證據 {{ item.minute_coverage.verified_no_trade_minutes ?? 0 }} 分鐘。</p><p v-for="(gap,i) in item.minute_coverage.ranges || []" :key="i">{{ gap.start }} ～ {{ gap.end }}</p><p v-if="item.repair">修復 {{ item.repair.coverage_status }}；嘗試 {{ item.repair.attempts }} 次；下次 {{ item.repair.next_retry_at || '等待人工檢查' }}</p></details>
      <p v-if="item.flow_research">成交動向研究：{{ item.flow_research.reason }}；{{ item.flow_research.notice }}</p>
      <p v-if="item.same_time_volume?.status === 'available'">同時段累積量比：{{ price(item.same_time_volume.ratio) }} 倍 · {{ item.same_time_volume.sample_count }} 天完整歷史<br>截至 {{ formatTime(item.same_time_volume.cutoff) }}<br>樣本：{{ item.same_time_volume.sample_dates?.join('、') }}</p>
      <p v-else>同時段累積量比：未提供 · {{ item.same_time_volume?.reason || '舊快照未提供，等待更新' }}</p>
      <details v-if="item.same_time_volume?.excluded_dates?.length"><summary>未採用的歷史日期</summary>
        <p v-for="day in item.same_time_volume.excluded_dates" :key="day.date">{{ day.date }}：{{ day.reason }}</p>
      </details>
      <p v-if="item.price_context?.status === 'available'">相對 {{ item.price_context.previous_date }} 收盤：{{ price(item.price_context.change_pct) }}%（未校正除權息）</p>
      <p v-for="reason in item.reasons || []" :key="reason">{{ reason }}</p>
    </article>
    <details v-if="snapshot.events?.length"><summary>今日狀態變化（{{ snapshot.events.length }}）</summary>
      <p v-for="event in snapshot.events" :key="event.event_id">{{ event.ticker }} · {{ event.label }} · {{ formatTime(event.bar_time) }}<br>{{ event.reason }}<span v-if="event.delayed_observation">（回補辨識）</span></p>
    </details>
    <p>量比僅比較同來源完整分鐘；名單廣度不代表全市場。兩者是觀察資料，未驗證能提高勝率。個人持倉未知時不推估風險額度。</p>
  </section>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue';
import PortfolioBudgetPanel from './PortfolioBudgetPanel.vue';
import CalendarMonitorPanel from './CalendarMonitorPanel.vue';
import CapitalFlowPanel from './CapitalFlowPanel.vue';
import MinuteDataHealthPanel from './MinuteDataHealthPanel.vue';
import ObservationPlanCard from './ObservationPlanCard.vue';
import ResearchResultsPanel from './ResearchResultsPanel.vue';
const snapshot = ref({ items: [], events: [] });
const loading = ref(false);
const error = ref('');
const selectedDay = ref(null);
const clock = ref(Date.now());
let timer, controller;
const stale = computed(() => snapshot.value.as_of && clock.value - Date.parse(snapshot.value.as_of) > 180000);
const displayNotice = computed(() => ({
  preopen: '今日尚未開盤，等待首批行情。',
  warming_up: '開盤資料採集中，09:15 後進行完整追蹤判定。',
  after_close: '今日已收盤，畫面顯示留存紀錄。',
  historical: `正在查閱 ${snapshot.value.date} 的歷史紀錄。`,
  archive_missing: '該交易日沒有留存追蹤紀錄。',
  awaiting_data: '今日快照尚未取得，請查看採集狀態。',
  stale: '今日快照已超過 3 分鐘，請查看採集狀態。',
  no_plans: '今日已取得快照，尚無符合條件的追蹤計畫。',
}[snapshot.value.display_state]));
const breadthStale = computed(() => !snapshot.value.market_breadth?.as_of || clock.value - Date.parse(snapshot.value.market_breadth.as_of) > 180000 || (snapshot.value.market_session && snapshot.value.market_session.status !== 'open'));
const breadthStatus = value => ({ available: '名冊樣本資料可用', partial: '部分資料可用', unavailable: '資料不足' }[value] || '未驗證');
const percent = value => value == null ? '未提供' : `${Number(value).toFixed(2)}%`;
const price = value => value == null ? '—' : Number(value).toFixed(2);
const formatTime = value => value ? new Date(value).toLocaleString('zh-TW', { timeZone: 'Asia/Taipei', hour12: false }) : '未取得';
const strategyName = value => ({ stock_compression_breakout: '收斂突破', stock_trend_pullback: '趨勢拉回再轉強', snapshot_followthrough: '盤中強勢延續觀察' }[value] || '研究計畫');
const qualityName = value => ({ current: '已更新', gap: '缺棒，停止判定', stale: '資料過期', unavailable: '未取得', revised: '歷史資料異動，停止判定' }[value] || '未驗證');
const researchName = value => ({snapshot_momentum:'盤中動能',intraday_resilience:'盤中逆勢抗跌',relative_sector_strength:'多日相對強勢與產業同步'}[value] || value);
async function load(day = selectedDay.value) {
  if (loading.value) return;
  loading.value = true; error.value = ''; controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 10000);
  try {
    const query = day ? `?${new URLSearchParams({ report_date: day })}` : '';
    const response = await fetch(`/api/opportunities${query}`, { signal: controller.signal });
    if (!response.ok) throw new Error('盤中追蹤暫時不可用');
    snapshot.value = await response.json(); selectedDay.value = day; clock.value = Date.now();
  } catch (err) { error.value = '無法更新盤中追蹤，保留的紀錄可能已過期。'; }
  finally { clearTimeout(timeout); loading.value = false; }
}
onMounted(() => { load(); timer = setInterval(() => { clock.value = Date.now(); if (!document.hidden && !selectedDay.value) load(); }, 60000); });
onUnmounted(() => { clearInterval(timer); controller?.abort(); });
</script>

<style scoped>
.opportunities { margin-bottom: 18px; padding: 12px; border: 1px solid var(--border, #555); border-radius: 8px; color: var(--text1, inherit); }
.head { display: flex; justify-content: space-between; gap: 8px; align-items: center; }
p { font-size: 12px; line-height: 1.6; color: var(--text2, inherit); }
article { border-top: 1px solid var(--border, #555); padding-top: 10px; margin-top: 10px; }
.market-breadth { border-top: 1px solid var(--border, #555); border-bottom: 1px solid var(--border, #555); padding: 12px 0; margin: 10px 0; }
dl { display: grid; grid-template-columns: 1fr 1fr; gap: 5px; font-size: 12px; }
dd { margin: 0; text-align: right; font-variant-numeric: tabular-nums; }
button, summary { cursor: pointer; }
button { color: var(--text1, #e5f5ff); background: transparent; border: 1px solid var(--border, #415565); border-radius: 5px; padding: 4px 8px; }
button:disabled { opacity: .6; cursor: wait; }
</style>
