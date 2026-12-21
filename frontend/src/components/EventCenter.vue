<template>
  <div class="intel-shell">
    <header class="market-header"><div><span class="eyebrow">MARKET INTELLIGENCE</span><h2>全市場事件中心</h2><p>先掌握市場，再查看與標的的關聯</p></div><div class="header-actions"><button class="intel-btn secondary" @click="$emit('create-alert',buildTickerEventAlert())">標的事件提醒</button><button class="intel-btn primary" :disabled="health?.refreshing" @click="refresh(filters, activeSection)">{{ health?.refreshing ? '來源更新中…' : '更新市場來源' }}</button></div></header>
    <div class="health-strip" role="status"><span class="health-dot" :class="health?.status"></span><strong>{{ statusLabel(health?.status || 'not_synced') }}</strong><span>{{ health?.healthy_sources ?? '—' }} / {{ health?.source_count ?? '—' }} 個來源正常</span><span class="health-time">台北時間 · {{ formatTime(health?.checked_at) }}</span></div>
    <p v-if="refreshError" class="panel-error" role="alert">{{ refreshError }}</p>
    <details class="source-panel">
      <summary>來源健康與涵蓋範圍 <span>更新時間、失敗原因及未涵蓋項目</span></summary>
      <div class="source-grid">
        <div v-for="source in health?.sources || []" :key="source.source" class="source-card">
          <div>
            <strong>{{ source.label }}</strong>
            <span :class="{failure:['failed','stale'].includes(source.status)}">{{ statusLabel(source.status) }}</span>
          </div>
          <small>最近成功 {{ formatTime(source.last_success_at) }}</small>
          <p>{{ source.coverage }}</p>
          <small v-if="source.counts">最近一次取得 {{ source.counts.fetched }}／新增 {{ source.counts.new }}／修訂 {{ source.counts.updated }}</small>
          <p v-if="source.fallback_used && !source.error">目前使用官方網頁備援，原始 ICS 尚待確認。</p>
          <p v-if="source.error_detail?.stage" class="failure">{{ failureStage(source.error_detail.stage) }}<span v-if="source.error_detail.attempts"> · 已嘗試 {{ source.error_detail.attempts }} 次</span></p>
          <p v-if="source.error" class="failure">
            {{ source.error }}
            <span v-if="source.next_scheduled_check_at"> · 排程最早於 {{ formatTime(source.next_scheduled_check_at) }} 再查</span>
            <span v-else-if="source.retry_at"> · 重試不早於 {{ formatTime(source.retry_at) }}</span>
          </p>
          <template v-if="source.calendar_alternatives">
            <p v-if="!source.calendar_alternatives.length" class="failure">目前缺少可核對的官方替代日程。</p>
            <section v-for="provider in source.calendar_alternatives" :key="provider.source" class="calendar-backup">
              <strong>{{ sourceLabels[provider.source] || provider.source }}</strong>
              <p>{{ provider.coverage }}</p>
              <ul v-if="provider.upcoming.length">
                <li v-for="item in provider.upcoming" :key="item.series">
                  {{ releaseLabels[item.series] }} · {{ item.time ? formatTime(item.time) + '（台北）' : item.date + '（美東預定日期）' }}
                </li>
              </ul>
              <small v-else>上次取得 {{ provider.fetched }} 筆，未來日程請查看事件清單。</small>
            </section>
          </template>
          <p v-else-if="source.alternative_sources?.length && source.error">其他可用發布者有 {{ source.alternative_sources.map(s=>sourceLabels[s] || s).join("、") }}。</p>
        </div>
      </div>
      <p>{{ health?.notice || '尚未取得來源狀態，無法判斷新聞或事件是否齊全。' }}</p>
      <ul><li v-for="gap in health?.coverage_gaps || []" :key="gap">{{ gap }}</li></ul>
    </details>
    <div class="filter-bar"><div class="scope-tabs" aria-label="資訊範圍"><button :class="{active:!related}" @click="related=false">全市場</button><button :class="{active:related}" @click="related=true">與 {{ currentName || currentTicker }} 相關</button></div><div class="filter-grid">
      <label>市場<select v-model="market"><option value="">全部市場</option><option value="TW">台灣</option><option value="US">美國</option><option value="GLOBAL">全球／宏觀</option><option value="HK">香港（未接專屬來源）</option><option value="CN">中國（未接專屬來源）</option></select></label>
      <label>商品種類<select v-model="instrument"><option value="">全部種類</option><option v-for="(label,key) in instrumentLabels" :key="key" :value="key">{{ label }}</option></select></label>
      <label>產業<input v-model.lazy="sector" placeholder="輸入完整產業名稱" list="market-sectors"><datalist id="market-sectors"><option v-for="name in sectors" :key="name" :value="name" /></datalist></label>
      <label>重要度<select v-model="importance"><option value="">全部重要度</option><option value="high">高</option><option value="medium">中</option><option value="low">低</option><option value="unrated">無評級</option></select></label>
      <label>評估狀態<select v-model="assessmentStatus" aria-label="評估狀態"><option value="">全部狀態</option><option value="assessed">已評估</option><option value="preliminary">初步判讀</option><option value="insufficient_evidence">證據不足</option><option value="not_assessed">尚未評估</option></select></label>
      <label>近期資訊<select v-model="days"><option :value="1">近 24 小時</option><option :value="7">近 7 日</option><option :value="30">近 30 日</option></select></label>
      <label>未來日程<select v-model="futureDays"><option :value="7">未來 7 日</option><option :value="30">未來 30 日</option></select></label>
    </div></div>
    <div class="section-tabs" aria-label="資訊類型"><button v-for="section in sections" :key="section.key" :class="{active:activeSection===section.key}" :aria-pressed="activeSection===section.key" @click="activeSection=section.key"><span>{{ section.label }}</span><strong>{{ panels[section.key].loaded ? panels[section.key].total : '—' }}</strong></button></div>
    <section v-for="section in sections.filter(s=>s.key===activeSection)" :key="section.key" class="content-panel" :aria-busy="panels[section.key].loading"><div class="section-heading"><div><h3>{{ section.label }}</h3><p>{{ section.hint }}</p></div><button class="intel-btn" @click="load(filters, activeSection)">重讀快取</button></div>
      <p v-if="panels[section.key].loaded" class="assessment-summary">此範圍：已評估 {{ panels[section.key].assessment_counts.assessed || 0 }} · 初步判讀 {{ panels[section.key].assessment_counts.preliminary || 0 }} · 證據不足 {{ panels[section.key].assessment_counts.insufficient_evidence || 0 }} · 尚未評估 {{ panels[section.key].assessment_counts.not_assessed || 0 }}。重要度是注意優先程度，不代表買賣方向。</p>
      <p v-if="panels[section.key].error" class="panel-error" role="alert">{{ panels[section.key].error }}{{ panels[section.key].items.length ? '；保留上次資料，尚未確認更新。' : '' }}</p>
      <div v-if="panels[section.key].loading && !panels[section.key].items.length" class="skeleton-grid" aria-label="正在讀取資料"><div v-for="n in 3" :key="n" class="skeleton" /></div>
      <div v-else-if="panels[section.key].items.length" class="news-grid"><MarketNewsCard v-for="item in panels[section.key].items" :key="item.item_id" :item="item" :source-label="sourceLabels[item.source]" @open-ticker="$emit('open-ticker',$event)" @create-alert="eventAlert" /></div>
      <div v-else class="empty-state"><div class="empty-icon">◎</div><h4>此範圍尚無可顯示的資料</h4><p>可能尚未同步、來源不支援、暫時失敗，或篩選後無符合項目。請先查看來源健康，不代表市場沒有事件。</p><button class="intel-btn" @click="resetFilters">查看全市場</button></div>
      <button v-if="panels[section.key].next_cursor != null" class="intel-btn more" :disabled="panels[section.key].loading" @click="more(section.key)">載入更多</button>
    </section>
    <footer class="research-note"><strong>事件 → 價量確認 → 觀察 → 後續驗證</strong><p>點選公司名稱進入既有標的頁及觀察流程。新聞情緒與重要度不代表買賣訊號；請搭配風險控管及 1／3／5／10 日驗證。</p></footer>
    <details v-if="calendarEvents.length || tickerNews.length" class="legacy-cache"><summary>既有個股快取（{{ currentTicker }}；非全市場涵蓋證據）</summary><button v-for="item in calendarEvents" :key="item.title+item.event_date" class="event-row" @click="item.ticker && $emit('open-ticker',item.ticker)">{{ item.title }} · {{ item.event_date }}</button><p v-for="item in tickerNews" :key="item.title">{{ item.title }}</p></details>
  </div>
</template>
<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { createMarketNews } from '../composables/useMarketNews';
import MarketNewsCard from './MarketNewsCard.vue';
const props=defineProps({currentTicker:{type:String,required:true},currentName:{type:String,default:''},calendarEvents:{type:Array,default:()=>[]},tickerEvents:{type:Array,default:()=>[]},tickerNews:{type:Array,default:()=>[]}});
const emit=defineEmits(['refresh-events','refresh-news','open-ticker','create-alert']);
const {panels,health,refreshError,load,more,refresh,dispose}=createMarketNews();
const related=ref(false),market=ref(''),instrument=ref(''),sector=ref(''),importance=ref(''),assessmentStatus=ref(''),days=ref(7),futureDays=ref(30),activeSection=ref('news');
const filters=computed(()=>({market:market.value,instrument_type:instrument.value,sector:sector.value,importance:importance.value,assessment_status:assessmentStatus.value,days:days.value,future_days:futureDays.value,ticker:related.value?props.currentTicker:''}));
const instrumentLabels={stock:'股票',etf:'ETF',etn:'ETN',fund:'基金',reit:'REIT',future:'期貨',index:'指數'};
const sections=[{key:'news',label:'市場新聞',hint:'已列來源的近期新聞，保留發布時間與原文連結。'},{key:'announcement',label:'官方公告',hint:'重大訊息、法說活動公告與官方政策發布。'},{key:'release',label:'已公布資料',hint:'營收月份與發布時間分開；未知發布時刻不推算。'},{key:'event',label:'未來日程',hint:'依事件日期排序；僅有日期的資料顯示時刻未定。'}];
const sourceLabels=computed(()=>Object.fromEntries((health.value?.sources||[]).map(s=>[s.source,s.label])));
const releaseLabels = {employment: '就業報告', cpi: 'CPI', ppi: 'PPI'};
const sectors=computed(()=>[...new Set(Object.values(panels).flatMap(p=>p.items.flatMap(i=>(i.entities||[]).map(e=>e.sector).filter(Boolean))))].sort());
function failureStage(value){return {connect_timeout:'建立連線逾時',read_timeout:'讀取來源逾時',total_timeout:'來源回應總等待逾時',access_denied:'來源拒絕存取',rate_limited:'來源限制請求頻率',connection_error:'連線中斷',http_error:'來源回應錯誤'}[value] || '來源處理失敗';}
function statusLabel(value){return {available:'來源正常',partial:'部分來源異常',failed:'來源失敗',stale:'資料過期',not_synced:'尚未同步',refreshing:'更新中',no_results:'已檢查，無符合資料',unsupported:'未支援'}[value]||value;}
function formatTime(value){return value?new Date(value).toLocaleString('zh-TW',{timeZone:'Asia/Taipei',hour12:false}):'尚未成功';}
function resetFilters(){related.value=false;market.value='';instrument.value='';sector.value='';importance.value='';assessmentStatus.value='';}
function buildTickerEventAlert(){const item=props.tickerEvents.find(i=>i.event_date);return {ticker:props.currentTicker,type:'event',condition:'within_days',value:'7',event_type:item?.event_type||'',event_title:item?.title||'',importance:item?.importance||'',event_scope:'ticker',target_label:props.currentName||props.currentTicker,context_tags:['事件提醒',props.currentName||props.currentTicker]};}
function eventAlert(item){const entity=item.entities?.[0];emit('create-alert',{ticker:entity?.ticker||'MARKET',type:'event',condition:'within_days',value:'7',event_type:item.event_type||'',event_title:item.title,importance:item.importance,event_scope:entity?'ticker':'market',target_label:entity?.name||'全市場'});}
let timer;
watch(filters, () => load(filters.value, activeSection.value));
watch(activeSection, (kind) => load(filters.value, kind, { cached: true }));
onMounted(() => {
  load(filters.value, activeSection.value);
  timer = setInterval(() => {
    if (document.visibilityState !== 'hidden') load(filters.value, activeSection.value);
  }, 15000);
});
onUnmounted(()=>{clearInterval(timer);dispose();});
</script>
<style scoped>
.calendar-backup{margin-top:12px;padding-top:10px;border-top:1px solid #354b5b}
.calendar-backup ul{padding-left:15px;margin:4px 0;color:#c1dae5}
.assessment-summary{font-size:12px;color:#a5becf;line-height:1.8;padding:10px 12px;border:1px solid #2c4658;border-radius:8px;margin:0 0 14px}
.intel-shell{padding:24px;display:flex;flex-direction:column;gap:18px;min-width:0;background:linear-gradient(140deg,#0a1520,#080e15);border-radius:18px;color:#dce8f1}.market-header,.header-actions,.section-heading{display:flex;align-items:center;justify-content:space-between;gap:12px}.eyebrow{font-size:10px;letter-spacing:2px;color:#72b5cb}.market-header h2{font-size:24px;margin:7px 0}.market-header p,.section-heading p{margin:5px 0;font-size:12px;color:#9db4c6}.intel-btn{border:1px solid #354b5b;color:#c8dce9;background:#152432;padding:9px 14px;border-radius:8px;cursor:pointer;font-size:12px;white-space:nowrap}.intel-btn:hover{border-color:#76bdd3}.intel-btn.primary{background:#143f43;color:#91ecda;border-color:#28665f}.intel-btn:disabled{opacity:.55;cursor:wait}.health-strip{display:flex;align-items:center;gap:12px;padding:12px 15px;background:#111f2a;border:1px solid #283b4b;border-radius:10px;font-size:12px;color:#b4c7d6;flex-wrap:wrap}.health-dot{height:8px;width:8px;border-radius:50%;background:#d0ad68}.health-dot.available{background:#6ddcba}.health-time{margin-left:auto;color:#95aebf;font-size:11px}.source-panel{border:1px solid #283b4b;border-radius:10px;padding:14px;font-size:12px;color:#b5cad9}.source-panel summary{cursor:pointer;font-weight:600}.source-panel summary span{font-weight:400;color:#8eaabd;margin-left:12px}.source-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:10px;margin-top:16px}.source-card{background:#12222e;padding:12px;border-radius:8px;line-height:1.6}.source-card>div{display:flex;justify-content:space-between;gap:8px}.source-card small,.source-card p{color:#9eb6c7;font-size:11px;margin:6px 0 0}.source-card .failure,.failure{color:#f3b5a4}.source-panel li{line-height:1.8}.filter-bar{display:flex;flex-direction:column;gap:14px}.scope-tabs{display:flex;gap:5px;background:#0e1a25;padding:5px;border:1px solid #273b4b;border-radius:10px;align-self:flex-start;flex-wrap:wrap}.scope-tabs button,.section-tabs button{border:0;background:transparent;color:#a5bed0;padding:9px 14px;border-radius:7px;font-size:12px;cursor:pointer}.scope-tabs .active{background:#224454;color:#bcecff}.filter-grid{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:10px}.filter-grid label{font-size:11px;color:#9db7ca;display:flex;flex-direction:column;gap:6px}.filter-grid select,.filter-grid input{width:100%;box-sizing:border-box;color:#d6e4ee;background:#132330;border:1px solid #31495c;padding:9px;border-radius:7px;min-width:0;font:inherit;font-size:12px}.section-tabs{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}.section-tabs button{display:flex;justify-content:space-between;align-items:center;background:#111f2c;border:1px solid #263c4e;padding:15px}.section-tabs button.active{background:#19384a;border-color:#5793aa;color:#dbf5ff}.section-tabs strong{font-size:20px;font-weight:500}.content-panel{min-height:280px}.section-heading{margin-bottom:18px}.section-heading h3{margin:0;font-size:17px}.news-grid,.skeleton-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,300px),1fr));gap:14px}.skeleton{height:210px;border-radius:14px;background:linear-gradient(100deg,#142430,#203545,#142430)}.panel-error{padding:12px;background:#392731;border:1px solid #70414c;border-radius:8px;color:#ffced2;font-size:12px}.empty-state{text-align:center;padding:32px 20px;border:1px dashed #344b5d;border-radius:14px;color:#a7c0d3}.empty-state h4{font-size:16px;color:#d1e3f0;margin:12px}.empty-state p{font-size:12px;line-height:1.8;max-width:560px;margin:12px auto}.empty-icon{font-size:30px;color:#6b9db7}.more{display:block;margin:18px auto}.research-note{border-top:1px solid #293c4c;padding-top:16px;color:#90b2c8;font-size:12px;line-height:1.8}.research-note strong{color:#b1d8e5}.research-note p{margin:4px 0}.legacy-cache{font-size:11px;color:#8da9bd}.legacy-cache summary{cursor:pointer}.event-row{display:block;background:none;border:0;color:#a4cde2;padding:8px;cursor:pointer}@media(max-width:1000px){.filter-grid{grid-template-columns:repeat(3,minmax(0,1fr))}.header-actions{flex-wrap:wrap}}@media(max-width:600px){.intel-shell{padding:14px;gap:14px}.market-header{align-items:flex-start;flex-direction:column}.market-header h2{font-size:21px}.filter-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.section-tabs{grid-template-columns:repeat(2,1fr);gap:7px}.section-tabs button{padding:11px}.health-time{margin-left:0;width:100%}.source-panel summary span{display:block;margin:6px 0 0}.section-heading{align-items:flex-start}.source-grid{grid-template-columns:1fr}}
</style>
