<template>
  <details class="inspector"><summary>逐檔缺漏診斷與來源驗證</summary><p>選定日期 {{ day }} · 09:00–13:25，排除收盤集合競價。讀取診斷不會發送行情請求。</p>
    <div class="tools"><label>完整代碼<input v-model="ticker" placeholder="2330.TW" aria-label="診斷標的"></label><button :disabled="busy || !ticker" @click="inspect">讀取缺漏</button><label>來源驗證方式<select v-model="method"><option value="dense">一般密集分鐘比對</option><option value="sparse_v1">ETN／REIT 稀疏比對</option></select></label><button :disabled="busy || !ticker" @click="verify">驗證來源契約</button></div>
    <p class="note">來源驗證優先沿用已封存回應；沒有封存時最多取得 1 分與 5 分資料各一次，遵守既有共用限速。稀疏契約需要三個不同完成日期，不會補造缺棒。</p>
    <div class="tools">
      <button :disabled="busy || !ticker" @click="inspectSourceGaps(false)">讀取來源缺口診斷</button>
      <button :disabled="busy || !ticker" @click="inspectSourceGaps(true)">比對本機逐筆封存</button>
    </div>
    <div v-if="gapAudit" class="result"><strong>來源與本機缺口比對</strong><p>{{ gapAudit.notice }}</p><p v-if="gapAudit.reason_code">{{ researchReason(gapAudit.reason_code) }}</p><ul><li v-for="(count,reason) in gapAudit.counts" :key="reason">{{ researchReason(reason) }}：{{ count }} 分鐘</li></ul><p v-if="gapAudit.status==='checked' && !gapAudit.issues?.length">本次本機品質檢查沒有未解決分鐘。</p><ul><li v-for="r in gapAudit.issues?.slice(0,25)" :key="r.start">{{ r.start.slice(11,16) }} · {{ researchReason(r.reason_code) }}</li></ul><p v-if="gapAudit.issues?.length>25">僅顯示前25筆；完整結果包含 {{ gapAudit.issues.length }} 個未解決分鐘。</p><p>本機缺漏且來源有棒：使用下方單檔修復。來源缺棒或聚合衝突：需核對券商成交範圍或獨立成交證據，重複下載不代表能補齊。</p></div>
    <div v-if="gapAudit?.stream_evidence" class="result" role="status">
      <strong>本機逐筆與累計行情</strong>
      <p v-if="gapAudit.stream_evidence.status==='not_needed'">目前沒有需要比對串流的缺漏分鐘。</p>
      <p v-else-if="gapAudit.stream_evidence.status==='ticker_not_archived'">這檔當日沒有相符的串流封存。</p>
      <p v-else-if="gapAudit.stream_evidence.status==='checked'">
        找到成交 {{ gapAudit.stream_evidence.counts?.trade_observed ?? 0 }} 分鐘，累計量額相同待核對 {{ gapAudit.stream_evidence.counts?.flat_cumulative_candidate ?? 0 }} 分鐘，
        證據互相衝突 {{ gapAudit.stream_evidence.counts?.conflicting_stream_evidence ?? 0 }} 分鐘，仍缺證據 {{ gapAudit.stream_evidence.unresolved_minutes }} 分鐘。
      </p>
      <p v-else>本機封存無法完成比對，請查看交易日與檔案狀態。</p>
      <p>{{ gapAudit.stream_evidence.notice }}</p>
    </div>
    <div class="tools"><label><span>歷史缺口修復</span><span><input v-model="refreshSource" type="checkbox">重新向來源核對（每日每檔日期最多一次）</span></label><button :disabled="busy || !ticker" @click="previewRepair">預覽單檔修復</button></div>
    <div v-if="repairPreview" class="result"><p>修復 {{ repairPreview.ticker }} · {{ repairPreview.date }}；預估 {{ repairPreview.estimated_requests }} 次請求。{{ repairPreview.notice }}</p><p v-if="repairPreview.availability">歷史來源開放檢查時間 {{ repairPreview.availability.available_at }}；{{ repairPreview.availability.ready ? '已到更新時間，完整性仍須驗證' : researchReason(repairPreview.availability.reason_code) }}</p><button :disabled="busy || !repairPreview.contract_verified || repairPreview.can_execute===false" @click="executeRepair">執行這一檔修復</button><p v-if="!repairPreview.contract_verified">先完成來源契約驗證，才可修復。</p></div>
    <div v-if="repairResult" class="result"><strong>單檔修復比對結果</strong><p>已補回 {{ repairResult.counts?.repaired ?? 0 }} 分鐘 · 來源仍未提供 {{ repairResult.counts?.source_not_returned ?? 0 }} · 衝突 {{ repairResult.counts?.conflict ?? 0 }}</p><p>{{ repairResult.notice }}</p><p>完整性：{{ repairResult.after?.status==='complete' ? '本次分鐘範圍完整' : '仍有待解釋缺口' }}；不改寫過去資料截止時間。</p></div>
    <details><summary>ETN／REIT 三個歷史交易日驗證</summary><p>可使用過去日期，不必等待三個新的交易日；最多六次請求，封存可重用。</p><div class="tools"><label v-for="(_,i) in historyDates" :key="i">日期 {{ i+1 }}<input v-model="historyDates[i]" type="date"></label><button :disabled="busy || !ticker || historyDates.some(d=>!d)" @click="previewHistory">預覽跨日驗證</button></div><p v-if="historyPreview">預估 {{ historyPreview.estimated_requests }} 次請求。<button :disabled="busy" @click="executeHistory">執行三日驗證</button></p><p v-if="historyResult" role="status">{{ historyResult.status==='verified' ? '三日契約已驗證並啟用' : '跨日證據不足或保護條件阻擋' }} · 本次 {{ historyResult.requests }} 次請求。{{ historyResult.reason ? researchReason(historyResult.reason) : '缺少的分鐘仍須逐檔查核。' }}</p></details>
    <p v-if="error" role="alert">{{ error }}</p>
    <div v-if="diagnostic" class="result"><strong>{{ diagnostic.ticker }} · {{ diagnostic.date }}</strong><p>有效 {{ diagnostic.counts?.valid_bar ?? 0 }} 分鐘 · 缺漏 {{ diagnostic.counts?.missing ?? 0 }} · 衝突 {{ diagnostic.counts?.conflict ?? 0 }} · 未知 {{ diagnostic.counts?.unknown ?? 0 }}</p><p>{{ diagnostic.notice }}</p><button :disabled="busy" @click="$emit('repair',diagnostic.repair_preview)">帶入此檔日期，預覽回補</button><ul><li v-for="r in problems.slice(0,25)" :key="r.start">{{ r.start.slice(11,16) }} · {{ state(r.status) }}</li></ul><p v-if="problems.length>25">顯示前 25 分鐘問題，共 {{ problems.length }} 分鐘。</p></div>
    <div v-if="contract" class="result"><strong>{{ contract.verified ? '來源契約已通過' : '證據尚未足夠，保持未驗證' }}</strong><p>{{ contract.ticker }} · {{ contract.date }}；合格日期 {{ contract.qualified_dates?.join('、') || '尚無跨日合格證據' }}</p><p>時間標記：{{ ({start:'區間起點',end:'區間終點',unknown:'無法唯一判定'})[contract.timestamp_label] || '未知' }}。本次來源請求 {{ contract.requests ?? '未知' }} 次。</p><p>通過來源契約不代表當日分鐘完整，缺少的分鐘仍需獨立查核。</p></div>
  </details>
</template>
<script setup>
import {computed,ref,watch,onUnmounted} from 'vue';
import {secureFetch} from '../utils/lanAccess';
import {researchReason} from '../utils/researchReasons';
const props=defineProps({day:{type:String,required:true}});defineEmits(['repair']);
const ticker=ref(''),method=ref('dense'),busy=ref(false),error=ref(''),diagnostic=ref(null),contract=ref(null);
const gapAudit=ref(null);
const refreshSource=ref(false),repairPreview=ref(null),repairResult=ref(null),historyDates=ref(['','','']),historyPreview=ref(null),historyResult=ref(null);
const problems=computed(()=>diagnostic.value?.minutes?.filter(r=>['missing','unknown','conflict'].includes(r.status)) || []);
const state=v=>({missing:'缺少分鐘',unknown:'來源契約未確認',conflict:'版本衝突'})[v] || v;
let serial=0,controller;
watch([()=>props.day,ticker,method,refreshSource,()=>historyDates.value.join(',')],()=>{serial++;controller?.abort();busy.value=false;diagnostic.value=null;contract.value=null;gapAudit.value=null;error.value='';repairPreview.value=null;repairResult.value=null;historyPreview.value=null;historyResult.value=null;});
async function request(url,options={}){controller?.abort();controller=new AbortController();const id=++serial;busy.value=true;error.value='';const timer=setTimeout(()=>controller.abort(),30000);try{const r=await secureFetch(url,{...options,signal:controller.signal});const value=await r.json();if(!r.ok)throw Error(typeof value.detail==='string'?researchReason(value.detail):'資料檢查未通過');return id===serial?value:null;}catch(e){if(id===serial)error.value=e.name==='AbortError'?'請求逾時，請稍後查核既有結果。':e.message;return null;}finally{clearTimeout(timer);if(id===serial)busy.value=false;}}
async function inspect(){diagnostic.value=null;const q=new URLSearchParams({ticker:ticker.value.trim(),date:props.day,cutoff:new Date().toISOString()});const value=await request(`/api/market-data/minutes/diagnostics?${q}`);if(value)diagnostic.value=value;}
async function inspectSourceGaps(includeStream=false){gapAudit.value=null;const q=new URLSearchParams({ticker:ticker.value.trim(),date:props.day});if(includeStream)q.set('include_stream','true');const value=await request(`/api/market-data/minutes/source-gaps?${q}`);if(value)gapAudit.value=value;}
async function verify(){contract.value=null;const value=await request('/api/market-data/minutes/verify-source',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ticker:ticker.value.trim(),date:props.day,method:method.value})});if(value)contract.value=value;}
function post(url,value){return request('/api/market-data/minutes/'+url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(value)});}
async function previewRepair(){repairResult.value=null;const v=await post('repair-check',{ticker:ticker.value.trim(),date:props.day,dry_run:true,refresh_source:refreshSource.value});if(v)repairPreview.value=v;}
async function executeRepair(){if(!repairPreview.value)return;const v=await post('repair-check',{ticker:repairPreview.value.ticker,date:repairPreview.value.date,dry_run:false,refresh_source:refreshSource.value});if(v){repairResult.value=v;repairPreview.value=null;}}
async function previewHistory(){historyResult.value=null;const v=await post('verify-source-history',{ticker:ticker.value.trim(),dates:historyDates.value,dry_run:true});if(v)historyPreview.value=v;}
async function executeHistory(){if(!historyPreview.value)return;const v=await post('verify-source-history',{ticker:historyPreview.value.ticker,dates:historyPreview.value.dates,dry_run:false});if(v){historyResult.value=v;historyPreview.value=null;}}
onUnmounted(()=>{serial++;controller?.abort();});
</script>
<style scoped>
.inspector{margin:16px 0;border:1px solid #3a5264;padding:16px;border-radius:12px;background:#10202c}summary{cursor:pointer;color:#c3e3e5;font-weight:600}.tools{display:flex;align-items:end;gap:12px;flex-wrap:wrap}label{display:grid;gap:6px;font-size:12px}input,select,button{background:#1f3444;border:1px solid #54717e;border-radius:7px;color:#dfedf5;padding:9px;max-width:100%}button{cursor:pointer}button:disabled{opacity:.5}p{font-size:12px;line-height:1.8;color:#a6bfce}.note{color:#c9ba9f}.result{padding:16px;margin-top:14px;border-radius:9px;background:#192c3b}.result strong{color:#c6e5ec}.result ul{display:flex;flex-wrap:wrap;gap:8px;list-style:none;padding:0;font-size:11px;color:#e0bd8f}.result li{padding:6px;background:#263340;border-radius:5px}[role=alert]{color:#ffbf9c}
</style>
