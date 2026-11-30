<template>
  <section ref="heatmapRoot" class="tw-heatmap-container" :data-layout-version="chartEpoch" :aria-label="mode==='stocks' ? '台股成交熱度' : 'ETF 與其他商品成交熱度'">
    <HeatmapReviewControls />
    <div class="mode-switch" role="group" aria-label="顯示模式">
      <button v-for="option in modes" :key="option.id" :aria-pressed="displayMode===option.id" :class="{selected:displayMode===option.id}" @click="displayMode=option.id">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path :d="option.icon" /></svg>
        <span><strong>{{ option.label }}</strong><small>{{ option.hint }}</small></span>
      </button>
    </div>
    <div class="flow-controls">
      <div class="period-control" role="group" aria-label="成交額區間">
        <span class="control-caption">觀察區間</span>
        <div class="period-buttons"><button v-for="period in periods" :key="period.value" :aria-pressed="windowMinutes===period.value" @click="windowMinutes=period.value">{{ period.label }}</button></div>
      </div>
      <label v-if="displayMode!=='size'" class="amount-control">最低成交額 <select v-model.number="minimumAmount" aria-label="最低成交額"><option :value="1000000">100 萬元</option><option :value="5000000">500 萬元</option><option :value="10000000">1,000 萬元</option></select></label>
      <button class="refresh-button" :disabled="loading" aria-label="更新熱力圖" @click="fetchHeatmapData">
        <svg viewBox="0 0 24 24" :class="{spinning:loading}" aria-hidden="true"><path d="M20 7v5h-5M4 17v-5h5M6 7a7 7 0 0 1 11-1l3 6M4 12l3 6a7 7 0 0 0 11-1" /></svg>
      </button>
    </div>
    <div class="flow-status" aria-live="polite">
      <span class="status-badge" :class="statusTone"><i></i>{{ statusLabel }}</span>
      <span class="source-time">{{ cutoff ? '來源 '+cutoff : '等待市場快照' }}</span>
      <span v-if="loading && marketData.length" class="refresh-note">更新中</span>
    </div>
    <div class="heatmap-metrics">
      <div><span>篩選後標的</span><strong>{{ loading && !marketData.length ? '—' : visibleData.length.toLocaleString() }}<small>檔</small></strong><p>來源 {{ marketData.length.toLocaleString() }} 檔有成交資料</p></div>
      <div><span>{{ metricLabel }}</span><strong :class="{accent:availableCount>0}">{{ loading && !marketData.length ? '—' : availableCount.toLocaleString() }}<small>檔</small></strong><p>{{ metricHint }}</p></div>
      <div><span>{{ displayMode==='activity' ? '異常活躍' : '篩選區間成交額' }}</span><strong :class="{violet:displayMode==='activity' && activityCandidates.length}">{{ loading && !marketData.length ? '—' : displayMode==='activity' ? activityCandidates.length : formatNumber(totalAmount) }}<small v-if="displayMode==='activity'">檔</small></strong><p>{{ displayMode==='activity' ? '同時段至少 2 倍' : '同商品篩選範圍，非淨流入' }}</p></div>
    </div>
    <div v-if="error && marketData.length" class="update-warning" role="alert">{{ error }} <button @click="fetchHeatmapData">重新整理</button></div>
    <p v-if="sourceNote" class="update-warning" role="status">{{ sourceNote }}</p>
    <details v-if="qualityNotes.length" class="quality-details"><summary>資料品質與未納入原因</summary><p v-for="note in qualityNotes" :key="note">{{ note }}</p></details>
    <section v-if="displayMode==='pressure'" class="pressure-summary" aria-label="買賣力道涵蓋與重點標的">
      <p v-if="streamError" class="pressure-message">{{ streamError }}</p>
      <p v-if="stream.as_of">{{ pressureCountsText }} · {{ formatSourceTime(stream.as_of) }}</p>
      <p v-else-if="stream.reason">{{ stream.reason }}</p>
      <p v-else-if="!streamError">{{ review.mode==='review' ? '正在查詢歷史側別。' : '等待串流快照。' }}</p>
      <p v-if="review.mode==='review' && stream.as_of">{{ stream.basis==='as_observed' ? '當時封存的判讀' : '依已封存成交事後重建' }} · 查詢截止 {{ formatSourceTime(review.cutoff) }}</p>
      <p v-if="mode==='indices' && stream.as_of && !pressureRows.length && review.mode==='live'">此版面尚無已具側別證據的訂閱。成交額可在「成交規模」查看。</p>
      <details v-if="pressureRows.length" open>
        <summary>重點標的</summary>
        <label>排序 <select v-model="pressureSort" aria-label="買賣力道排序"><option value="strength">力道絕對值</option><option value="buy">偏買優先</option><option value="sell">偏賣優先</option><option value="ticker">代碼</option></select></label>
        <ul>
          <li v-for="row in pressureRows" :key="row.ticker">
            <button @click="emit('select-ticker',{ticker:row.ticker,name:row.name})">{{ row.ticker }} {{ row.name }}</button>
            <span>{{ row.reason }}<template v-if="row.basis"> · {{ row.basis }}</template><template v-if="row.classified!=null"> · 分類 {{ row.classified.toFixed(1) }}%</template><template v-if="row.end"> · 截止 {{ formatSourceTime(row.end) }}</template><template v-if="row.filtered"> · 未通過畫面篩選</template></span>
          </li>
        </ul>
      </details>
    </section>
    <div class="flow-legend">
      <span class="area-label">{{ displayMode==='activity' ? '面積 · 活躍倍數' : '面積 · 成交額' }}</span>
      <span v-for="entry in legend" :key="entry.label" class="legend-entry"><i :style="{background:entry.color}"></i>{{ entry.label }}</span>
      <details class="method-help"><summary>判讀說明</summary><p>{{ modeExplanation }}</p></details>
    </div>
    <div class="chart-stage" :class="{'has-chart':showChart}" :aria-busy="loading">
      <div v-if="loading && !marketData.length" class="heatmap-loading" role="status"><span class="loading-orbit"></span><strong>正在取得市場快照</strong><p>整理區間成交額與可比歷史樣本</p></div>
      <div v-else-if="!showChart" class="heatmap-empty" role="status">
        <div class="empty-symbol" :class="{amber:stale && marketData.length}"><svg viewBox="0 0 40 40" aria-hidden="true"><path d="M8 29V21M16 29V15M24 29V9M32 29V18M6 33H34" /></svg></div>
        <span class="empty-kicker">{{ emptyState.kicker }}</span><h4>{{ emptyState.title }}</h4><p>{{ emptyState.description }}</p>
        <div v-if="emptyState.progress" class="history-progress" aria-label="歷史樣本累積進度"><i v-for="n in 5" :key="n" :class="{filled:n<=historyDays}"></i><span>最多 {{ historyDays }} / 5 個可比日</span></div>
        <button v-if="displayMode!=='size' && marketData.length" class="primary-action" @click="displayMode='size'">{{ stale ? '查看歷史成交規模' : '先看成交規模' }} <span aria-hidden="true">→</span></button>
        <button v-else class="primary-action" :disabled="loading" @click="fetchHeatmapData">重新取得資料 <span aria-hidden="true">↻</span></button>
      </div>
      <template v-else>
        <div class="chart-context"><span>{{ activeSector || '全部產業' }}<small>{{ windowMinutes==='day' ? '當日累積' : '近 '+windowMinutes+' 分鐘' }}</small></span><button v-if="activeSector" class="heatmap-back-btn" @click="clearSector">← 返回全部產業</button><span v-else class="chart-tip">點選產業放大 · 點選個股查看</span></div>
        <v-chart :key="chartEpoch" ref="chartRef" class="echarts-heatmap" :option="chartOption" aria-hidden="true" autoresize @click="handleChartClick" />
        <details class="heatmap-symbol-list">
          <summary>用清單找標的</summary>
          <label>標的代號或名稱 <input v-model.trim="symbolQuery" type="search" autocomplete="off"></label>
          <p v-if="symbolMatches.length > 20">顯示成交額前 20 檔，可再依代號或名稱篩選。</p>
          <p v-if="!symbolMatches.length">此視圖沒有符合的標的。</p>
          <ul>
            <li v-for="row in symbolMatches.slice(0, 20)" :key="row.ticker">
              <button type="button" @click="emit('select-ticker', { ticker: row.ticker, name: row.name })">
                {{ row.ticker }} {{ row.name }} · {{ formatNumber(row.trade_value) }}
              </button>
            </li>
          </ul>
        </details>
      </template>
    </div>
    <section v-if="displayMode==='activity'" class="activity-ranking" aria-label="異常活躍榜">
      <div class="ranking-header"><h4><span class="ranking-mark"></span>異常活躍榜 <span class="count-badge">{{ activityCandidates.length }}</span></h4><span>依同時段倍數排序</span></div>
      <div v-if="!activityLeaders.length" class="ranking-empty"><span class="empty-dash">—</span><div><strong>{{ stale && marketData.length ? '歷史快照暫停異常排名' : comparableCount===0 ? '等待可比基準' : '目前沒有符合條件的標的' }}</strong><p>{{ stale && marketData.length ? '更新後才會以新鮮資料重新判讀。' : '至少 5 個可比日、歷史中位數 20 萬元及區間成交額門檻。' }}</p></div></div>
      <div v-else class="ranking-list">
        <button v-for="(r,index) in activityLeaders.slice(0,expandedRanking?10:3)" :key="r.ticker" class="ranking-row" @click="emit('select-ticker',{ticker:r.ticker,name:r.name})">
          <span class="rank-number">{{ String(index+1).padStart(2,'0') }}</span><span class="rank-stock"><strong>{{ r.name }}</strong><small>{{ r.ticker }} · {{ r.sector }}</small></span>
          <span class="rank-ratio">{{ Number(r.same_time_history.ratio).toFixed(2) }}<small>倍</small></span>
          <span class="rank-amount"><small>超額成交額</small>{{ formatNumber(r.same_time_history.excess_amount) }}</span><span class="rank-change" :class="{positive:r.change_pct>0,negative:r.change_pct<0}">{{ formatChange(r.change_pct) }}</span><span class="rank-arrow" aria-hidden="true">↗</span>
        </button>
      </div>
      <button v-if="activityLeaders.length>3" class="expand-ranking" @click="expandedRanking=!expandedRanking">{{ expandedRanking ? '收合排行' : '查看前 '+activityLeaders.length+' 名' }}</button>
    </section>
    <AfterhoursReviewPanel :mode="mode" @select-ticker="emit('select-ticker',$event)" />
    <footer class="heatmap-footer"><span>成交額 ≠ 淨流入</span><span>僅供觀察，不保證獲利</span></footer>
  </section>
</template>

<script setup>
import { ref, onMounted, onUnmounted, watch, computed, provide } from "vue";
import { use } from "echarts/core";
import { CanvasRenderer } from "echarts/renderers";
import { TreemapChart } from "echarts/charts";
import { TooltipComponent } from "echarts/components";
import VChart, { THEME_KEY } from "vue-echarts";
import { secureFetch } from "../../utils/lanAccess";
import { activityView, exclusionText, freshAt, pressureReason, pressureView } from '../../utils/flowPresentation';
import HeatmapReviewControls from '../HeatmapReviewControls.vue';
import AfterhoursReviewPanel from '../AfterhoursReviewPanel.vue';
import {heatmapReview as review} from '../../composables/useHeatmapReview';

use([CanvasRenderer, TreemapChart, TooltipComponent]);

provide(THEME_KEY, "dark");

const props = defineProps({
  mode: {
    type: String,
    default: "stocks" // "stocks" or "indices"
  }
});

const emit = defineEmits(["select-ticker"]);

const loading = ref(true);
const error = ref(null);
const marketData = ref([]);
const chartRef = ref(null);
const heatmapRoot=ref(null),chartEpoch=ref(0);
let resizeObserver,resizeTimer;
const activeSector = ref(null);
const symbolQuery = ref("");
const windowMinutes = ref('5');
const displayMode = ref('activity');
const minimumAmount = ref(1000000);
const expandedRanking=ref(false),sourceStatus=ref(''),loadedContext=ref('');
const modes=[
  {id:'activity',label:'異常活躍度',hint:'相較平常有多熱',icon:'M3 17l5-5 4 3 8-11M14 4h6v6'},
  {id:'size',label:'成交規模',hint:'市場交易集中處',icon:'M4 20V13h3v7M10 20V8h3v12M16 20V3h3v17'},
  {id:'pressure',label:'買賣力道',hint:'成交側別的傾向',icon:'M7 20V4m-4 4 4-4 4 4M17 4v16m-4-4 4 4 4-4'},
  {id:'rotation',label:'產業輪動',hint:'族群占比的變化',icon:'M20 7v5h-5M4 17v-5h5M6 7a7 7 0 0 1 11-1l3 6M4 12l3 6a7 7 0 0 0 11-1'},
];
const periods=computed(()=>[
  {value:'1',label:'1 分鐘'},{value:'5',label:'5 分鐘'},
  ...(displayMode.value==='pressure'?[]:[{value:'15',label:'15 分鐘'}]),
  ...(displayMode.value==='size' && review.mode==='live'?[{value:'day',label:'當日'}]:[]),
]);
const sourceReason=ref(''),sourceNote=ref(''),marketWindows=ref({});
const auctionArchive=ref(false);
const sourceAsOf = ref(null), sourceStale = ref(false), clock = ref(Date.now());
const sectorData=ref([]), stream=ref({}), streamError=ref('');
const pressureSort=ref('strength');
const pressureClock=computed(()=>review.mode==='review' ? Date.parse(stream.value.as_of) : clock.value);
const streamItems=computed(()=>Object.fromEntries((stream.value.items || []).map(r=>[r.ticker,r])));
let streamController, streamTimer;
const stale = computed(()=>sourceStale.value || !freshAt(sourceAsOf.value,clock.value,180));
const historicalMetricsBlocked=computed(()=>stale.value && !auctionArchive.value);
const visibleData = computed(()=>marketData.value.filter(r=>displayMode.value==='size' || r.trade_value>=minimumAmount.value));
const symbolMatches = computed(() => {
  const term = symbolQuery.value.toUpperCase();
  return visibleData.value
    .filter(row => (!activeSector.value || (row.sector || "其他") === activeSector.value)
      && `${row.ticker} ${row.name || ""}`.toUpperCase().includes(term))
    .sort((left, right) => right.trade_value - left.trade_value);
});
const pressureRows=computed(()=>{
  if(displayMode.value!=='pressure')return [];
  const market=new Map(marketData.value.map(row=>[row.ticker,row]));
  const shown=new Set(visibleData.value.map(row=>row.ticker));
  return (stream.value.items || []).filter(row=>{
    const type=row.instrument_type || market.get(row.ticker)?.instrument_type || 'stock';
    return props.mode==='stocks' ? type==='stock' : ['etf','etn','fund','reit'].includes(type);
  }).map(row=>{
    const interval=row.windows?.[windowMinutes.value];
    const pressure=pressureView(row,windowMinutes.value,stream.value.as_of,pressureClock.value);
    return {ticker:row.ticker,name:market.get(row.ticker)?.name || '',known:pressure.known,basis:pressure.basis,
      value:interval?.pressure?.imbalance_pct,end:interval?.end,
      classified:interval?.classified_pct!=null && Number.isFinite(Number(interval.classified_pct)) ? Number(interval.classified_pct) : null,
      observed:Boolean(row.last_market_observation_at || Object.values(row.windows || {}).some(w=>w.end)),
      filtered:pressure.known && !shown.has(row.ticker),reason:pressureReason(row,windowMinutes.value,stream.value.as_of,pressureClock.value)};
  }).sort((a,b)=>{
    if(pressureSort.value==='ticker')return a.ticker.localeCompare(b.ticker);
    const direction=pressureSort.value;
    const magnitude=direction==='strength' ? Math.abs(b.value)-Math.abs(a.value) : direction==='buy' ? b.value-a.value : a.value-b.value;
    return Number(b.known)-Number(a.known) || (a.known && b.known ? magnitude : 0) || a.ticker.localeCompare(b.ticker);
  });
});
const pressureCountsText=computed(()=>{
  const rows=pressureRows.value;
  const confirmed=stream.value.health?.subscriptions?.confirmed_tickers;
  const scope=review.mode==='review' ? '封存' : '追蹤';
  const subscribed=Array.isArray(confirmed) ? `（已訂閱 ${rows.filter(row=>confirmed.includes(row.ticker)).length} 檔）` : '';
  return `${scope} ${rows.length} 檔${subscribed} · 已收行情 ${rows.filter(row=>row.observed).length} 檔 · 區間可判讀 ${rows.filter(row=>row.known).length} 檔 · 通過畫面篩選 ${rows.filter(row=>row.known && !row.filtered).length} 檔`;
});
const comparableCount = computed(()=>visibleData.value.filter(r=>activityView(r,historicalMetricsBlocked.value).known).length);
const activityCandidates = computed(()=>visibleData.value.filter(r=>activityView(r,historicalMetricsBlocked.value).known && r.same_time_history.ratio>=2).sort((a,b)=>b.same_time_history.ratio-a.same_time_history.ratio || b.trade_value-a.trade_value));
const activityLeaders=computed(()=>activityCandidates.value.slice(0,10));
const totalAmount=computed(()=>visibleData.value.reduce((sum,r)=>sum+Number(r.trade_value || 0),0));
const historyDays=computed(()=>Math.min(5,Math.max(0,...visibleData.value.map(r=>Number(r.same_time_history?.sample_count) || 0))));
const availableCount=computed(()=>displayMode.value==='activity' ? comparableCount.value : displayMode.value==='pressure' ? pressureRows.value.filter(row=>row.known && !row.filtered).length : displayMode.value==='rotation' ? historicalMetricsBlocked.value ? 0 : visibleData.value.filter(r=>sectorData.value.some(s=>s.sector===r.source_sector && s.instrument_type===kind(r) && s.matched_share_change_pp!=null)).length : visibleData.value.filter(r=>r.change_pct!=null).length);
const metricLabel=computed(()=>({activity:'可比較基準',pressure:'側別可判讀',rotation:'輪動可比較',size:'提供價格漲跌'})[displayMode.value]);
const metricHint=computed(()=>({activity:'至少 5 個有效歷史日',pressure:'僅部分股票有側別',rotation:'同商品可比交集',size:'價格變化與成交規模分開'})[displayMode.value]);
const statusLabel=computed(()=>error.value ? '更新失敗' : sourceStatus.value==='preparing' ? '正在重建' : !sourceAsOf.value ? loading.value ? '正在載入' : '等待資料' : stale.value ? '歷史快照' : sourceStatus.value==='available' ? '資料已更新' : '部分可用');
const statusTone=computed(()=>error.value ? 'danger' : !sourceAsOf.value ? 'neutral' : stale.value ? 'warning' : 'fresh');
const legend=computed(()=>({activity:[['低於 1 倍','#294257'],['1–2 倍','#3979a8'],['2–4 倍','#6e58c7'],['4 倍以上','#a65bef']],pressure:[['買方偏高','#b44d61'],['混合','#59677d'],['賣方偏高','#218879']],rotation:[['占比增加','#8059c2'],['占比減少','#3979a8']],size:[['上漲','#f23645'],['下跌','#089981'],['平盤','#2a2e39']]}[displayMode.value].concat([['未知','#454b59']]).map(([label,color])=>({label,color}))));
const modeExplanation=computed(()=>({activity:'以本股歷史同時段成交額中位數比較。至少 5 天，歷史中位數至少 20 萬元；面積最多以 8 倍呈現，完整數值可在提示中查看。',pressure:'僅部分股票有側別，提供 1／5 分鐘。來源內外盤量與逐筆成交額估計分開標示；分類不足或資料過期時不判斷方向。'+(streamError.value || ''),rotation:'與前一區間同商品可比交集比較；家數與成交額涵蓋皆須至少 90%。占比變化不代表資金淨流入。',size:'面積代表成交額，紅綠代表區間漲跌；當日模式顯示日累計成交額與當日漲跌。成交額增加並不等於買方淨流入。'})[displayMode.value]);
// Explicit empty states prevent an all-grey or zero-size chart being mistaken
// for a quiet market. Source freshness and evidence thresholds stay unchanged.
const showChart=computed(()=>visibleData.value.length>0 && (displayMode.value==='size' || availableCount.value>0) && !(error.value && !marketData.value.length));
const reasonLabels={trial:'試撮資料（品質排除）',snapshot_gap:'快照中間缺口',missing_start:'尚未取得區間起點',missing_boundary:'固定邊界缺少真實快照',duration_mismatch:'實際區間長度不一致',source_time_mismatch:'歷史來源時間不一致',missing_archive:'缺少歷史封存',gap_or_unavailable:'歷史區間缺口',classification_changed:'商品或產業分類變更',missing_ticker:'歷史缺少此標的',invalid_archive:'封存格式異常',zero_baseline:'歷史成交額中位數為零'};
const qualityNotes=computed(()=>{
  const notes=[];
  for(const [market,part] of Object.entries(marketWindows.value)){
    const reasons=Object.entries(part.reason_counts || {}).map(([k,n])=>`${reasonLabels[k] || k} ${n} 檔`);
    if(part.reason_code)reasons.push(reasonLabels[part.reason_code] || part.reason || part.reason_code);
    if(reasons.length)notes.push(`${{TSE:'上市',OTC:'上櫃'}[market] || market}：${reasons.join('；')}`);
    if(part.actual_seconds)notes.push(`${{TSE:'上市',OTC:'上櫃'}[market] || market}實際觀察 ${part.actual_seconds} 秒；以來源時間為準。`);
  }
  if(displayMode.value==='activity' && marketData.value.length){
    const states={},excluded={};
    for(const row of marketData.value){const h=row.same_time_history || {};states[h.status || 'unknown']=(states[h.status || 'unknown'] || 0)+1;for(const [k,n] of Object.entries(h.excluded_days || {}))excluded[k]=(excluded[k] || 0)+n;}
    notes.push(`來源標的基準：可用 ${states.available || 0} 檔、樣本不足 ${states.insufficient_evidence || 0} 檔、零成交基準 ${states.zero_baseline || 0} 檔、未知 ${states.unknown || 0} 檔。可用仍須通過成交額門檻。`);
    const reasons=Object.entries(excluded).sort((a,b)=>b[1]-a[1]).slice(0,3).map(([k,n])=>`${reasonLabels[k] || k} ${n} 檔日`);
    if(reasons.length)notes.push('歷史排除原因：'+reasons.join('；')+'。檔日為逐檔逐日計數，不是不重複天數。');
  }
  return notes;
});
const emptyState=computed(()=>{
  if(error.value)return {kicker:'來源狀態',title:'暫時無法更新行情',description:error.value};
  if(['reconstruction_preparing','reconstruction_busy'].includes(sourceReason.value))return {kicker:'事後重建',title:'正在整理原始快照',description:'只使用本機真實資料，完成後會自動更新；不補造缺少的區間。'};
  if(sourceReason.value==='snapshot_gap' || sourceReason.value==='reconstruction_gap')return {kicker:'區間缺口',title:'區間中有缺少的觀察',description:'缺少連續快照或固定邊界，不能以零成交補齊。可切換較短區間，或在事後重建檢查既有原始資料。'};
  if(!marketData.value.length)return {kicker:'等待資料',title:'目前沒有可呈現的區間資料',description:'可能尚未累積完整區間，或來源沒有可用成交額。可稍後更新，或切換其他觀察區間。'};
  if(!visibleData.value.length)return {kicker:'篩選結果',title:'目前篩選沒有標的',description:`來源有 ${marketData.value.length} 檔成交資料；可降低最低成交額，或切換成交規模查看。`};
  if(historicalMetricsBlocked.value && displayMode.value!=='pressure')return {kicker:'資料時效',title:'這是一份歷史快照',description:'來源已超過即時判讀期限，暫停活躍度與輪動判斷。你仍可查看當時的成交規模。'};
  if(displayMode.value==='activity')return {kicker:'歷史基準',title:historyDays.value<5?'同時段基準累積中':'尚無符合門檻的可比基準',description:'需至少 5 個可比歷史日，且歷史區間中位數達 20 萬元，才會顯示熱度倍數。資料不足不代表沒有交易機會。',progress:historyDays.value<5};
  if(displayMode.value==='pressure')return {kicker:'成交側別',title:'尚無可判讀的買賣力道',description:stream.value.reason || '重點名單須有完整成交區間與足夠的側別分類。'};
  return {kicker:'產業比較',title:'等待可比較的產業樣本',description:'兩市場時間與產業成員須可比，涵蓋率達門檻後才顯示占比變化。'};
});
const cutoff = ref('');
let refreshTimer, controller, reconstructionTimer;
function kind(item) {
  if (item.instrument_type) return item.instrument_type;
  const symbol=String(item.symbol || item.ticker || '').split('.')[0];
  if (symbol.startsWith('00')) return 'etf';
  if (/^\d{4}$/.test(symbol)) return 'stock';
  return 'other';
}

function clearSector() {
  activeSector.value = null;
}
const TOOLTIP_SURFACE = "rgba(12, 16, 24, 0.96)";
const TOOLTIP_BORDER = "rgba(139, 149, 167, 0.26)";

function formatNumber(num) {
  if(num==null)return '未提供';
  const value = Number(num);
  if(!Number.isFinite(value))return '未提供';
  if (!value) return "0";
  if (Math.abs(value) >= 100000000) return (value / 100000000).toFixed(2) + " 億";
  if (Math.abs(value) >= 10000) return (value / 10000).toFixed(2) + " 萬";
  return value.toLocaleString();
}

function formatPrice(price) {
  const value = Number(price);
  if (!Number.isFinite(value)) return "--";
  const digits = value >= 1000 ? 0 : 2;
  return value.toLocaleString("zh-TW", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function formatChange(changePct) {
  const pct = Number.parseFloat(changePct);
  if(!Number.isFinite(pct))return '漲跌未提供';
  return `${pct > 0 ? "+" : ""}${pct.toFixed(2)}%`;
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function getColor(changePct) {
  const pct = Number.parseFloat(changePct);
  if (!Number.isFinite(pct) || pct === 0) return "#2a2e39"; // 平盤
  if (pct >= 3) return "#f23645"; // 強漲（台股紅漲）
  if (pct > 0) return "#f7525f"; // 微漲
  if (pct <= -3) return "#089981"; // 強跌（台股綠跌）
  return "#22ab94"; // 微跌
}

const chartOption = computed(() => {
  const sectorGroups = {};

  visibleData.value.forEach((item) => {
    const sector = item.sector || "未分類";
    const tradeValue = Number(item.trade_value || 0);
    const activity = activityView(item,historicalMetricsBlocked.value);
    const pressure = displayMode.value==='pressure' ? pressureView(streamItems.value[item.ticker],windowMinutes.value,stream.value.as_of,pressureClock.value) : {label:'切換買賣力道模式查看',known:false};
    const rotation=sectorData.value.find(s=>s.sector===item.source_sector && s.instrument_type===kind(item)) || {};
    const rotationChange=historicalMetricsBlocked.value ? null : rotation.matched_share_change_pp;
    const sizeValue = displayMode.value==='activity' ? activity.size : tradeValue > 0 ? tradeValue : 1;
    const change = item.change_pct == null ? null : Number(item.change_pct);
    const symbolName = item.name || item.ticker || "未命名";

    if (!sectorGroups[sector]) {
      sectorGroups[sector] = {
        name: sector,
        value: 0,
        children: [],
      };
    }

    sectorGroups[sector].value += sizeValue;
    sectorGroups[sector].children.push({
      name: symbolName,
      value: sizeValue,
      ticker: item.ticker,
      symbolName,
      sectorName: sector,
      changePct: change,
      price: item.price,
      tradeValue,
      history: item.same_time_history || {},
      activityLabel: activity.label,
      pressure, rotation,
      modeLabel: displayMode.value==='pressure' ? pressure.label : displayMode.value==='rotation' ? rotationChange==null ? '輪動未知' : `${rotationChange.toFixed(2)} 百分點` : activity.label,
      itemStyle: {
        color: displayMode.value==='activity' ? activity.color : displayMode.value==='pressure' ? pressure.color : displayMode.value==='rotation' ? rotationChange==null ? '#454b59' : rotationChange>0 ? '#8059c2' : rotationChange<0 ? '#3979a8' : '#59677d' : getColor(change),
      },
    });
  });

  let treemapData = Object.values(sectorGroups);
  
  if (activeSector.value && sectorGroups[activeSector.value]) {
    treemapData = [sectorGroups[activeSector.value]];
  }

  return {
    backgroundColor: "transparent",
    tooltip: {
      formatter: function (info) {
        const data = info.data;
        if (!data || !data.ticker) return "";

        const color = getColor(data.changePct);
        const details=displayMode.value==='activity' ? [
          `同時段：${data.activityLabel}（${data.history.sample_count ?? 0} 天）`,
          `歷史中位數：${formatNumber(data.history.median_amount)}`,
          `超額成交額：${formatNumber(data.history.excess_amount)}`,
          `歷史分位：${data.history.percentile == null ? '未提供' : Number(data.history.percentile).toFixed(1)+'%'}`,
          `同市場占比相對倍數：${data.history.relative_market_ratio == null ? '未提供' : Number(data.history.relative_market_ratio).toFixed(2)}`,
          exclusionText(data.history.excluded_days),
        ] : displayMode.value==='pressure' ? [
          `買賣力道：${data.pressure.known ? data.pressure.label : pressureReason(streamItems.value[data.ticker],windowMinutes.value,stream.value.as_of,pressureClock.value)}`,
          data.pressure.basis || '沒有有效側別',
        ] : displayMode.value==='rotation' ? [
          `產業占比變化：${data.modeLabel}`,
          `交集涵蓋：${data.rotation.matched_coverage_pct == null ? '未知' : Number(data.rotation.matched_coverage_pct).toFixed(1)+'%'}`,
          `產業上漲：${data.rotation.rising_members ?? '未知'} / ${data.rotation.members ?? '未知'}`,
          `最大單股占比：${data.rotation.top1_pct == null ? '未知' : Number(data.rotation.top1_pct).toFixed(1)+'%'}`,
        ] : [windowMinutes.value==='day' ? '當日累積成交額與當日漲跌' : `近 ${windowMinutes.value} 分鐘的成交額與漲跌`];

        return `
          <div style="width: 255px; max-width: 68vw; white-space: normal; line-height: 1.5; padding: 12px 14px;">
            <div style="margin-bottom: 8px; color: #8b95a7; font-size: 10px; letter-spacing: 0.12em; text-transform: uppercase;">
              ${escapeHtml(data.sectorName || "台股熱力圖")}
            </div>
            <div style="display: flex; align-items: baseline; justify-content: space-between; gap: 12px; margin-bottom: 10px;">
              <div style="font-size: 15px; font-weight: 700; color: #f5f7fa;">
                ${escapeHtml(data.symbolName)}
              </div>
              <div style="font-size: 12px; color: #8b95a7;">
                ${escapeHtml(data.ticker)}
              </div>
            </div>
            <div style="display: grid; gap: 6px; color: #d1d4dc; font-size: 12px;">
              <div style="display: flex; justify-content: space-between; gap: 12px;">
                <span>股價</span>
                <strong style="color: #f5f7fa;">${escapeHtml(formatPrice(data.price))}</strong>
              </div>
              <div style="display: flex; justify-content: space-between; gap: 12px;">
                <span>漲跌</span>
                <strong style="color: ${color};">${escapeHtml(formatChange(data.changePct))}</strong>
              </div>
              <div style="display: flex; justify-content: space-between; gap: 12px;">
                <span>成交值</span>
                <strong style="color: #f5f7fa;">${escapeHtml(formatNumber(data.tradeValue))}</strong>
              </div>
              ${details.map(line=>`<div>${escapeHtml(line)}</div>`).join('')}
              <div style="color:#93a3b8;border-top:1px solid #344356;padding-top:7px">成交額與超額成交額皆非淨流入</div>
            </div>
          </div>
        `.trim();
      },
      confine: true,
      backgroundColor: TOOLTIP_SURFACE,
      borderColor: TOOLTIP_BORDER,
      borderWidth: 1,
      textStyle: { color: "#d1d4dc" },
      padding: 0,
      extraCssText: "border-radius: 14px; box-shadow: 0 20px 48px rgba(0, 0, 0, 0.35); overflow: hidden; backdrop-filter: blur(8px);",
    },
    series: [
      {
        type: "treemap",
        left: 0,
        top: 0,
        width: "100%",
        height: "100%",
        roam: true,
        nodeClick: false, // Disabling automatic zoom; will manually dispatch action
        sort: "desc",
        animationDurationUpdate: 220,
        breadcrumb: {
          show: false, // Use our custom Vue back button instead
        },
        levels: [
          {
            itemStyle: {
              color: "transparent",
              borderColor: "transparent",
              borderWidth: 0,
              gapWidth: 2,
            },
          },
          {
            upperLabel: {
              show: true,
              height: 24,
              formatter: ({ name }) => `${name}`,
              color: "#a3a6af",
              backgroundColor: "#131722",
              padding: [0, 8],
              fontWeight: 600,
              fontSize: 12,
              lineHeight: 24,
              align: 'left',
              overflow: "truncate",
            },
            itemStyle: {
              color: "transparent",
              borderColor: "#1e222d",
              borderWidth: 1,
              gapWidth: 2,
            }
          },
          {
            label: {
              show: true,
              formatter: ({ data }) => `${data.symbolName}\n${displayMode.value==='size' ? formatChange(data.changePct) : data.modeLabel}`,
              color: "#ffffff",
              fontSize: 11,
              fontWeight: 500,
              lineHeight: 16,
              overflow: "truncate",
              minMargin: 3,
            },
            itemStyle: {
              borderColor: "#131722",
              borderWidth: 1,
              gapWidth: 0
            }
          }
        ],
        data: treemapData,
      },
    ],
  };
});

async function fetchHeatmapData() {
  clearTimeout(reconstructionTimer);
  controller?.abort(); controller = new AbortController();
  const requestController=controller, signal=requestController.signal;
  const requestWindow=windowMinutes.value, context=`${props.mode}:${requestWindow}:${review.mode}:${review.day}:${review.cutoff}:${review.basis}`;
  // A failed interval switch must never relabel the previous interval's data.
  if(loadedContext.value!==context){
    marketData.value=[];sectorData.value=[];sourceAsOf.value=null;
    sourceStale.value=false;sourceStatus.value='';cutoff.value='';activeSector.value=null;sourceReason.value='';sourceNote.value='';marketWindows.value={};auctionArchive.value=false;
  }
  const timeout=setTimeout(()=>requestController.abort(),10000);
  try {
    loading.value = true;
    error.value = null;

    let data = [];
    if(requestWindow !== 'day') {
      if(review.mode==='review' && !review.cutoff){loading.value=false;return;}
      const query=new URLSearchParams(review.mode==='review'
        ? {mode:'review',report_date:review.day,cutoff:review.cutoff,basis:review.basis}
        : {heatmap_group:props.mode,heatmap_window:requestWindow});
      const response=await secureFetch('/api/capital-flow?'+query,{signal});
      if(!response.ok) throw Error('flow unavailable');
      const result=await response.json(),part=result.windows?.[requestWindow];
      if(signal.aborted)return;
      sourceReason.value=part?.reason_code || result.reason || '';
      const wasAuctionArchive=auctionArchive.value;
      auctionArchive.value=result.heatmap_fallback?.reason==='closing_auction';
      sourceNote.value=auctionArchive.value
        ? `收盤試撮使最新區間無法比較，顯示 ${formatSourceTime(result.as_of)} 的盤中封存。`
        : result.basis==='research_reconstructed' ? (result.notice || '')+(result.reconstructed_at ? ' 重建於 '+formatSourceTime(result.reconstructed_at) : '') : '';
      marketWindows.value=part?.market_windows || {};
      if(result.status==='preparing'){
        sourceStatus.value='preparing';sourceStale.value=true;
        reconstructionTimer=setTimeout(fetchHeatmapData,5000);return;
      }
      if(result.reason==='reconstruction_failed')throw Error(result.notice || '本機重建失敗，請查看原始資料與儲存狀態。');
      if(!Array.isArray(part?.items)) throw Error('區間樣本尚未齊全');
      const failedMarkets=(result.source_errors || []).map(m=>({TSE:'上市',OTC:'上櫃'})[m] || m);
      if(failedMarkets.length && !part.items.length) throw Error(`${failedMarkets.join('、')}行情來源暫時不可用，尚未取得新的區間資料。`);
      if(failedMarkets.length) error.value=`${failedMarkets.join('、')}行情來源暫時不可用；目前僅呈現可取得的市場資料。`;
      data=part.items.map(row=>({...row,trade_value:row.amount,change_pct:row.price_change_pct}));
      if(auctionArchive.value && !wasAuctionArchive && displayMode.value==='activity' &&
        !data.some(row=>(props.mode==='stocks' ? kind(row)==='stock' : ['etf','etn','fund','reit'].includes(kind(row))) &&
          row.trade_value>=minimumAmount.value && activityView(row,false).known)){
        displayMode.value='size';
        sourceNote.value+=' 同時段基準不足時，先顯示成交規模。';
      }
      if(signal.aborted)return;
      sourceAsOf.value=result.as_of;sourceStale.value=review.mode==='review' ? !result.review_valid : !!result.stale;
      clock.value=review.mode==='review' ? Date.parse(review.cutoff) : Date.now();
      sourceStatus.value=part.status || '';
      sectorData.value=part.sectors || [];
      cutoff.value=formatSourceTime(result.as_of);
    } else {
    const [tseRes, otcRes] = await Promise.all([
      secureFetch("/api/fubon/snapshot/TSE",{signal}).catch(()=>({ok:false})),
      secureFetch("/api/fubon/snapshot/OTC",{signal}).catch(()=>({ok:false}))
    ]);
    const responses=[tseRes,otcRes];
    if(responses.every(r=>!r.ok)) throw Error('上市、上櫃行情來源暫時不可用。');
    if(responses.some(r=>!r.ok)) error.value='部分市場來源暫時不可用；目前僅呈現可取得的市場資料。';
    const snapshots=await Promise.all(responses.filter(r=>r.ok).map(r=>r.json()));
    if(signal.aborted)return;
    data=snapshots.flatMap(snapshot=>snapshot.data || []);
    // Freshness comes from both exchanges' source clocks, never request time.
    const stamps=snapshots.map(snapshot=>{
      const time=String(snapshot.time || '').replaceAll(':','').padStart(6,'0');
      return snapshot.date && snapshot.time ? Date.parse(`${snapshot.date}T${time.slice(0,2)}:${time.slice(2,4)}:${time.slice(4,6)}+08:00`) : NaN;
    });
    sourceAsOf.value=stamps.every(Number.isFinite)?new Date(Math.min(...stamps)).toISOString():null;
    sourceStale.value=!sourceAsOf.value;sourceStatus.value=sourceAsOf.value?'available':'partial';
    clock.value=Date.now();cutoff.value=formatSourceTime(sourceAsOf.value);sectorData.value=[];
    }

    // Filter out inactive stocks
    data=data.map(item=>({...item,source_sector:item.sector || '未分類'}));
    data = data.filter(item => item.trade_value > 0);

    // Filter by mode
    if (props.mode === "stocks") {
      data = data.filter(item => kind(item)==='stock');
    } else if (props.mode === "indices") {
      data = data.filter(item => ['index','etf','etn','fund','reit'].includes(kind(item)));
      // Keep non-stock instrument categories visually separate.
      data.forEach(item => item.sector = ({etf:'ETF',etn:'ETN',fund:'基金',reit:'REIT',index:'指數'})[kind(item)] || '其他商品');
    }

    // Sort by trade value descending to ensure biggest boxes are top
    data.sort((a, b) => (b.trade_value || 0) - (a.trade_value || 0));

    if(!signal.aborted){marketData.value = data;loadedContext.value=context;}
  } catch (err) {
    if(controller===requestController) {
      sourceStale.value=true;
      error.value=err.name==='AbortError' ? '行情讀取逾時，保留上次快照；請查看資料時間。' : /[\u4e00-\u9fff]/.test(err.message || '') ? err.message : '行情來源不可用，保留上次快照；請查看資料時間。';
    }
  } finally {
    clearTimeout(timeout);
    if(controller===requestController) loading.value = false;
  }
}

function formatSourceTime(value){
  return value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString('zh-TW',{timeZone:'Asia/Taipei',hour12:false}) : '';
}

function handleChartClick(params) {
  if (params && params.data) {
    if (params.data.ticker) {
      // 點擊到底層個股：觸發選擇股票事件，開啟相關視窗
      emit("select-ticker", {
        ticker: params.data.ticker,
        name: params.data.symbolName,
      });
    } else if (params.treePathInfo && params.treePathInfo.length === 2 && !activeSector.value) {
      // 點擊到外層（產業板塊），設定 activeSector 來過濾資料
      activeSector.value = params.name;
    }
  }
}

async function loadStream() {
  if(streamController || document.hidden || displayMode.value!=='pressure')return;
  const historical=review.mode==='review';
  if(historical && (!review.day || !review.cutoff))return;
  const url=historical
    ? '/api/capital-flow/pressure-review?'+new URLSearchParams({report_date:review.day,cutoff:review.cutoff,basis:review.basis})
    : '/api/capital-flow/stream';
  const c=new AbortController();streamController=c;const timeout=setTimeout(()=>c.abort(),historical?20000:8000);
  try {
    const response=await secureFetch(url,{signal:c.signal});
    if(!response.ok)throw Error('stream');
    const value=await response.json();
    if(!c.signal.aborted){
      // The server stamps its view after the request was sent.
      if(!historical)clock.value=Date.now();
      stream.value=value;
      streamError.value='';
    }
  }catch{if(streamController===c)streamError.value=historical?'歷史側別暫時無法讀取。':'串流更新失敗；舊資料逾時顯示未知。';}
  finally{clearTimeout(timeout);if(streamController===c)streamController=null;}
}

onMounted(() => {
  // Treemap retains its roam transform across fullscreen resizes. Recreate
  // after dimensions settle so tiles do not remain outside the visible area.
  if(globalThis.ResizeObserver){
    let previous;
    resizeObserver=new ResizeObserver(([entry])=>{
      const size=`${Math.round(entry.contentRect.width)}:${Math.round(entry.contentRect.height)}`;
      if(previous && previous!==size){clearTimeout(resizeTimer);resizeTimer=setTimeout(()=>chartEpoch.value++,120);}
      previous=size;
    });resizeObserver.observe(heatmapRoot.value);
  }
  fetchHeatmapData();
  refreshTimer=setInterval(()=>{if(review.mode==='live'){clock.value=Date.now();if(!document.hidden && !loading.value)fetchHeatmapData();}},60000);
  streamTimer=setInterval(()=>{if(review.mode==='live'){clock.value=Date.now();loadStream();}},3000);
});
watch(displayMode,()=>{
  activeSector.value=null;expandedRanking.value=false;
  if((displayMode.value!=='size' && windowMinutes.value==='day') || (displayMode.value==='pressure' && windowMinutes.value==='15'))windowMinutes.value='5';
  loadStream();
});
watch([()=>props.mode,windowMinutes],fetchHeatmapData);
watch([()=>review.mode,()=>review.day,()=>review.cutoff,()=>review.basis],()=>{
  streamController?.abort();streamController=null;stream.value={};streamError.value='';
  if(review.mode==='review' && windowMinutes.value==='day')windowMinutes.value='5';
  fetchHeatmapData();
  loadStream();
});
onUnmounted(()=>{clearTimeout(reconstructionTimer);clearInterval(refreshTimer);clearInterval(streamTimer);clearTimeout(resizeTimer);resizeObserver?.disconnect();controller?.abort();streamController?.abort();});
</script>

<style scoped>
.heatmap-symbol-list {
  padding: 8px 12px;
  border-top: 1px solid #31475f;
  color: #d4e7ff;
  font-size: 12px;
}

.heatmap-symbol-list summary {
  min-height: 28px;
  padding: 4px;
  cursor: pointer;
}

.heatmap-symbol-list input,
.heatmap-symbol-list button {
  padding: 6px 8px;
  border: 1px solid #385478;
  border-radius: 6px;
  background: #142136;
  color: inherit;
}

.heatmap-symbol-list ul {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  list-style: none;
  padding: 0;
  margin: 6px 0;
}

.quality-details{margin:8px 16px;padding:10px 12px;border:1px solid #2a3c50;border-radius:10px;font-size:12px;color:#b0c4da;line-height:1.7}.quality-details summary{cursor:pointer;color:#9fdad9}
.pressure-summary{margin:0 18px 12px;padding:8px 12px;border:1px solid #2a3c50;border-radius:9px;color:#b0c4da;font-size:12px}.pressure-summary p{margin:4px 0}.pressure-summary summary{cursor:pointer;margin:6px 0}.pressure-summary ul{list-style:none;padding:0;margin:6px 0;max-height:170px;overflow:auto}.pressure-summary li{display:flex;flex-wrap:wrap;align-items:center;gap:4px 10px;border-top:1px solid #2a3c50;padding:5px 0}.pressure-summary button,.pressure-summary select{background:#162131;color:#cde3f1;border:1px solid #344356;border-radius:4px;padding:3px 6px}.pressure-message{color:#edbb92}
.tw-heatmap-container{--flow-border:rgba(148,163,184,.12);--flow-muted:#91a1b7;--flow-text:#e2ebf5;--flow-accent:#89e0df;container-type:inline-size;position:relative;display:flex;flex-direction:column;gap:0;width:100%;min-width:0;min-height:590px;flex:1;box-sizing:border-box;color:var(--flow-text);border:1px solid var(--flow-border);border-radius:16px;background:linear-gradient(145deg,#101a27 0%,#0e1622 45%,#0c131d 100%);font-family:"Segoe UI","Microsoft JhengHei",sans-serif;font-size:13px;overflow:hidden}
button,select{font:inherit}button{cursor:pointer}button:disabled{cursor:wait;opacity:.5}button:focus-visible,select:focus-visible,summary:focus-visible{outline:2px solid var(--flow-accent);outline-offset:3px}svg{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round;flex-shrink:0}
.mode-switch{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:5px;padding:8px;border-bottom:1px solid var(--flow-border);background:rgba(0,0,0,.13)}
.mode-switch button{display:flex;align-items:center;gap:9px;text-align:left;padding:12px 10px;min-width:0;border:1px solid transparent;border-radius:10px;color:var(--flow-muted);background:transparent;transition:background .15s,color .15s}
.mode-switch button:hover{background:#1b293b;color:#eff7ff}.mode-switch button.selected{background:linear-gradient(120deg,rgba(98,202,204,.14),rgba(98,202,204,.04));border-color:rgba(126,224,220,.25);color:#baf8ec;box-shadow:inset 0 1px rgba(255,255,255,.04)}
.mode-switch strong{font-size:13px;display:block;white-space:nowrap;font-weight:650}.mode-switch small{display:block;font-size:10px;color:var(--flow-muted);margin-top:4px;white-space:nowrap}.mode-switch svg{opacity:.9}
.flow-controls{display:flex;align-items:center;gap:14px;flex-wrap:wrap;padding:16px 18px 10px}.period-control{display:flex;gap:12px;align-items:center}.control-caption,.amount-control{font-size:11px;color:var(--flow-muted)}.period-buttons{display:flex;gap:3px;padding:3px;border:1px solid var(--flow-border);border-radius:9px;background:#0a121c}.period-buttons button{padding:6px 10px;background:transparent;border:0;border-radius:6px;font-size:12px;color:#96a9bd;white-space:nowrap}.period-buttons button[aria-pressed=true]{background:#26374a;color:#f0f7ff;box-shadow:0 1px 3px #0004}.period-buttons button:hover{color:#fff}
.amount-control{display:flex;align-items:center;gap:8px;margin-left:auto}.amount-control select{color:#d9e6f5;background:#111d2b;border:1px solid #344356;padding:8px 26px 8px 10px;border-radius:8px;appearance:none;background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' fill='none' stroke='%2391a1b7'%3E%3Cpath d='m3 4 3 3 3-3'/%3E%3C/svg%3E");background-repeat:no-repeat;background-position:right 8px center;font-size:12px}.refresh-button{display:grid;place-items:center;width:33px;height:33px;border:1px solid var(--flow-border);border-radius:8px;background:#172334;color:#a3bfd2}.refresh-button:hover{color:var(--flow-accent);border-color:#486876}.refresh-button svg{width:16px;height:16px}
.flow-status{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:0 18px 14px;font-size:11px}.status-badge{display:inline-flex;align-items:center;gap:6px;padding:4px 8px;border-radius:5px;font-weight:600}.status-badge i{width:5px;height:5px;border-radius:50%;background:currentColor}.fresh{background:#123036;color:#8be3d2}.warning{background:#382c1e;color:#eac487}.danger{background:#3b222c;color:#f0a3b4}.neutral{background:#243043;color:#bcc9db}.source-time,.refresh-note{color:var(--flow-muted);font-variant-numeric:tabular-nums}
.heatmap-metrics{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));margin:0 18px 16px;border:1px solid var(--flow-border);border-radius:10px;background:rgba(6,13,23,.45)}.heatmap-metrics>div{padding:12px 14px;min-width:0}.heatmap-metrics>div+div{border-left:1px solid var(--flow-border)}.heatmap-metrics>div>span{font-size:11px;color:var(--flow-muted)}.heatmap-metrics strong{display:block;font-size:26px;font-weight:600;line-height:1.3;margin:5px 0;font-variant-numeric:tabular-nums;letter-spacing:-.5px;overflow-wrap:anywhere}.heatmap-metrics strong small{font-size:11px;color:var(--flow-muted);font-weight:400;margin-left:5px;letter-spacing:0}.heatmap-metrics p{font-size:10px;color:var(--flow-muted);margin:0;line-height:1.5}.heatmap-metrics .accent{color:#8fe2d6}.heatmap-metrics .violet{color:#c3a6ff}
.flow-legend{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:0 18px 10px;font-size:10px;color:#a4b3c6}.area-label{color:#c4d0df;padding-right:10px;border-right:1px solid var(--flow-border)}.legend-entry{display:inline-flex;align-items:center;gap:4px;white-space:nowrap}.legend-entry i{width:8px;height:8px;border-radius:2px}.method-help{margin-left:auto}.method-help summary{cursor:pointer;color:#9fbfd0;text-underline-offset:3px;text-decoration:underline dotted}.method-help p{position:absolute;right:18px;left:18px;z-index:12;margin:8px 0;padding:14px 16px;color:#c3d0e1;background:#18283a;border:1px solid #3a526b;border-radius:10px;box-shadow:0 12px 28px #0006;font-size:12px;line-height:1.8}
.chart-stage{display:flex;flex-direction:column;position:relative;min-height:240px;flex:1;margin:0 12px 12px;border:1px solid var(--flow-border);border-radius:10px;overflow:hidden;background:radial-gradient(ellipse at 50% 50%,#1d293747,transparent 75%),#0c1420}.chart-stage.has-chart{min-height:290px}.chart-context{display:flex;align-items:center;justify-content:space-between;gap:8px;min-height:32px;padding:0 10px;background:#131f2e;font-size:11px;color:#c7d3e3}.chart-context small{font-size:10px;margin-left:10px;color:var(--flow-muted)}.chart-tip{color:#8397ad;font-size:10px}.echarts-heatmap{width:100%;min-height:255px;flex:1}.heatmap-back-btn{background:transparent;border:0;color:#9ed7d9;font-size:11px;padding:5px}
.heatmap-empty,.heatmap-loading{display:flex;flex:1;flex-direction:column;align-items:center;justify-content:center;text-align:center;padding:25px 24px;box-sizing:border-box}.empty-symbol{display:grid;place-items:center;width:46px;height:46px;background:linear-gradient(140deg,#27384c,#162333);color:#8faac7;border:1px solid #384b61;border-radius:13px;margin-bottom:12px;box-shadow:0 6px 24px #0003}.empty-symbol svg{width:29px;height:29px}.empty-symbol.amber{color:#e6c184;border-color:#604b30;background:linear-gradient(140deg,#392f23,#1c2027)}.empty-kicker{font-size:10px;letter-spacing:2px;color:#859bb3}.heatmap-empty h4{font-size:17px;font-weight:600;margin:7px 0 8px;color:#e2eaf5}.heatmap-empty p,.heatmap-loading p{max-width:390px;font-size:12px;line-height:1.8;margin:0;color:#92a4bb}.primary-action{display:flex;gap:18px;align-items:center;margin-top:16px;border:1px solid #3c626b;border-radius:7px;background:#173239;color:#b2e9e2;padding:8px 13px;font-size:12px}.primary-action:hover{background:#23464b}.history-progress{display:flex;align-items:center;gap:4px;margin-top:14px}.history-progress i{height:4px;width:19px;background:#29384b;border-radius:2px}.history-progress i.filled{background:#8d7acb}.history-progress span{font-size:10px;color:#9aa9bf;margin-left:7px}
.activity-ranking{margin:0 18px 14px}.ranking-header{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:10px}.ranking-header h4{display:flex;align-items:center;gap:7px;font-size:12px;font-weight:600;margin:0}.ranking-header>span{font-size:10px;color:#8395ac}.ranking-mark{width:3px;height:12px;border-radius:2px;background:#ad8ce6}.count-badge{border:1px solid #39445a;border-radius:4px;padding:1px 5px;font-size:10px;color:#acbcd2;font-variant-numeric:tabular-nums}.ranking-empty{display:flex;align-items:center;gap:12px;border:1px dashed #2b394b;border-radius:8px;background:#0e192580;padding:12px}.empty-dash{font-size:23px;color:#576c85}.ranking-empty strong{font-size:12px;color:#b1c0d2;font-weight:500}.ranking-empty p{font-size:10px;color:#8194ae;margin:5px 0 0;line-height:1.6}.ranking-list{display:flex;flex-direction:column;gap:5px;max-height:270px;overflow-y:auto}.ranking-row{display:grid;grid-template-columns:22px minmax(80px,1fr) 64px 95px 70px 12px;align-items:center;gap:8px;width:100%;padding:11px 12px;text-align:left;background:#162131;border:1px solid #25354b;border-radius:8px;color:#dae5f4}.ranking-row:hover{background:#1c2c40;border-color:#58738f}.rank-number{font-size:11px;color:#72869f;font-variant-numeric:tabular-nums}.rank-stock{min-width:0}.rank-stock strong{display:block;font-size:12px;white-space:nowrap;text-overflow:ellipsis;overflow:hidden}.rank-stock small{display:block;font-size:10px;color:#8195af;margin-top:4px;white-space:nowrap;text-overflow:ellipsis;overflow:hidden}.rank-ratio{font-size:20px;color:#c4a7fa;font-weight:600;font-variant-numeric:tabular-nums}.rank-ratio small{font-size:10px;margin-left:3px;font-weight:400}.rank-amount{font-size:11px;text-align:right;font-variant-numeric:tabular-nums}.rank-amount small{display:block;font-size:9px;color:#8195af;margin-bottom:4px}.rank-change{font-size:11px;text-align:right;color:#aebbcf;font-variant-numeric:tabular-nums}.positive{color:#f48f9b}.negative{color:#70d6b4}.rank-arrow{color:#718baa;font-size:14px}.expand-ranking{display:block;margin:8px auto 0;border:0;background:transparent;color:#9baecc;font-size:11px;padding:4px 12px}.heatmap-footer{display:flex;justify-content:space-between;gap:10px;padding:10px 18px;border-top:1px solid var(--flow-border);font-size:10px;color:#71869e;background:#070f184d;margin-top:auto}.heatmap-footer span:first-child{color:#9fadc1}.update-warning{padding:9px 12px;margin:0 18px 12px;border-radius:6px;background:#3a2924;color:#edbb92;font-size:11px;line-height:1.7}.update-warning button{color:inherit;background:transparent;border:0;text-decoration:underline}
.loading-orbit{width:26px;height:26px;border-radius:50%;border:2px solid #2a4158;border-top-color:#91d2d0;animation:spin 1s linear infinite;margin-bottom:18px}.heatmap-loading strong{margin-bottom:8px;font-weight:500}.spinning{animation:spin 1s linear infinite}@keyframes spin{to{transform:rotate(360deg)}}
@container (max-width:620px){.mode-switch small{display:none}.mode-switch button{justify-content:center;padding:11px 5px;gap:5px}.mode-switch svg{width:16px;height:16px}.mode-switch strong{font-size:12px}.flow-controls{gap:8px;padding:12px 12px 10px}.amount-control{font-size:10px}.period-control{gap:5px}.control-caption{display:none}.heatmap-metrics{margin:0 12px 12px}.heatmap-metrics>div{padding:10px}.heatmap-metrics strong{font-size:23px}.flow-status{margin:0 12px 12px}.flow-legend{margin:0 12px 10px;gap:7px}.activity-ranking{margin:0 12px 12px}.rank-amount{display:none}.ranking-row{grid-template-columns:20px minmax(60px,1fr) 62px 65px 10px;gap:6px}.chart-tip{display:none}}
@container (max-width:390px){.mode-switch button{flex-direction:column;gap:6px}.mode-switch strong{font-size:11px}.amount-control{margin-left:0}.refresh-button{margin-left:auto}.heatmap-metrics>div{padding:9px 7px}.heatmap-metrics strong{font-size:21px}.heatmap-metrics p{font-size:9px}.heatmap-empty{padding:22px 14px}.heatmap-empty h4{font-size:15px}.flow-status{gap:6px}.source-time{font-size:10px}.heatmap-footer{padding:10px 12px}.area-label{width:100%;border:0;padding:0;margin-bottom:3px}.rank-arrow{display:none}.ranking-row{grid-template-columns:18px minmax(55px,1fr) 55px 58px}.rank-ratio{font-size:18px}}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}}
</style>
