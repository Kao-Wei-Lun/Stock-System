<template>
  <details class="inspector"><summary>逐檔缺漏診斷與來源驗證</summary><p>選定日期 {{ day }} · 09:00–13:25，排除收盤集合競價。讀取診斷不會發送行情請求。</p>
    <div class="tools"><label>完整代碼<input v-model="ticker" placeholder="2330.TW" aria-label="診斷標的"></label><button :disabled="busy || !ticker" @click="inspect">讀取缺漏</button><label>來源驗證方式<select v-model="method"><option value="dense">一般密集分鐘比對</option><option value="sparse_v1">ETN／REIT 稀疏比對</option></select></label><button :disabled="busy || !ticker" @click="verify">驗證來源契約</button></div>
    <p class="note">來源驗證優先沿用已封存回應；沒有封存時最多取得 1 分與 5 分資料各一次，遵守既有共用限速。稀疏契約需要三個不同完成日期，不會補造缺棒。</p>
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
const problems=computed(()=>diagnostic.value?.minutes?.filter(r=>['missing','unknown','conflict'].includes(r.status)) || []);
const state=v=>({missing:'缺少分鐘',unknown:'來源契約未確認',conflict:'版本衝突'})[v] || v;
let serial=0,controller;
watch([()=>props.day,ticker,method],()=>{serial++;controller?.abort();busy.value=false;diagnostic.value=null;contract.value=null;error.value='';});
async function request(url,options={}){controller?.abort();controller=new AbortController();const id=++serial;busy.value=true;error.value='';const timer=setTimeout(()=>controller.abort(),30000);try{const r=await secureFetch(url,{...options,signal:controller.signal});const value=await r.json();if(!r.ok)throw Error(typeof value.detail==='string'?researchReason(value.detail):'資料檢查未通過');return id===serial?value:null;}catch(e){if(id===serial)error.value=e.name==='AbortError'?'請求逾時，請稍後查核既有結果。':e.message;return null;}finally{clearTimeout(timer);if(id===serial)busy.value=false;}}
async function inspect(){diagnostic.value=null;const q=new URLSearchParams({ticker:ticker.value.trim(),date:props.day,cutoff:new Date().toISOString()});const value=await request(`/api/market-data/minutes/diagnostics?${q}`);if(value)diagnostic.value=value;}
async function verify(){contract.value=null;const value=await request('/api/market-data/minutes/verify-source',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ticker:ticker.value.trim(),date:props.day,method:method.value})});if(value)contract.value=value;}
onUnmounted(()=>{serial++;controller?.abort();});
</script>
<style scoped>
.inspector{margin:16px 0;border:1px solid #3a5264;padding:16px;border-radius:12px;background:#10202c}summary{cursor:pointer;color:#c3e3e5;font-weight:600}.tools{display:flex;align-items:end;gap:12px;flex-wrap:wrap}label{display:grid;gap:6px;font-size:12px}input,select,button{background:#1f3444;border:1px solid #54717e;border-radius:7px;color:#dfedf5;padding:9px;max-width:100%}button{cursor:pointer}button:disabled{opacity:.5}p{font-size:12px;line-height:1.8;color:#a6bfce}.note{color:#c9ba9f}.result{padding:16px;margin-top:14px;border-radius:9px;background:#192c3b}.result strong{color:#c6e5ec}.result ul{display:flex;flex-wrap:wrap;gap:8px;list-style:none;padding:0;font-size:11px;color:#e0bd8f}.result li{padding:6px;background:#263340;border-radius:5px}[role=alert]{color:#ffbf9c}
</style>
