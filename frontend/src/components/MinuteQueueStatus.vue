<template><section class="queue-status" aria-label="分鐘收集狀態">
  <header><strong>收集與儲存狀態</strong><button :disabled="busy" @click="load">更新工作狀態</button></header>
  <p v-if="error" role="alert">{{ error }}</p>
  <div class="stats"><span>收集：{{ health.settings?.minute_collection === false ? '已停用' : names[health.runtime?.state] || '待查核' }}</span><span>最近成功日：{{ health.jobs?.last_succeeded_date || '尚無' }}</span><span>共用速率：{{ health.quota?.factor ?? '未知' }} 倍</span></div>
  <p v-if="health.runtime?.reason_code">{{ researchReason(health.runtime.reason_code) }} · {{ health.runtime.at || '未提供檢查時間' }}</p>
  <p v-if="health.storage">已用 {{ gib(health.storage.used_bytes + health.storage.database_bytes) }} / {{ gib(health.storage.budget_bytes) }} GiB · 磁碟剩餘 {{ gib(health.storage.free_bytes) }} GiB。{{ health.storage.warning ? '容量超過 80%，請安排備份與容量調整。' : '不會自動刪除研究證據。' }}</p>
  <p v-if="health.source_contracts && !Object.values(health.source_contracts).some(v=>v.verified)">來源單位與時間契約尚未驗證，背景下載會保留阻擋原因。</p>
  <div><button :disabled="busy" @click="previewResume">預覽已解除契約阻擋的工作</button><p v-if="resumePreview">{{ resumePreview.date }} 可恢復 {{ resumePreview.eligible_count }} 筆（每批最多20筆）。保留嘗試次數，盤後由原排程派送。<button v-if="resumePreview.eligible_count" :disabled="busy" @click="applyResume">恢復這批盤後工作</button></p><p v-if="resumeResult" role="status">已恢復 {{ resumeResult.resumed }} 筆；仍有 {{ resumeResult.blocked?.length ?? 0 }} 筆歸屬待確認。沒有立即發送行情請求。</p></div>
  <label>工作狀態<select v-model="filter" @change="cursor=0;load()"><option value="">全部</option><option v-for="s in states" :key="s" :value="s">{{ names[s] }}</option></select></label>
  <p v-if="!busy && !jobs.length">這個日期與篩選條件尚無工作。</p>
  <article v-for="j in jobs" :key="j.job_key"><strong>{{ j.ticker }} · {{ names[j.state] || j.state }}</strong><span>嘗試 {{ j.attempts }} 次 · {{ reasons[j.last_result?.reason_code] || j.last_result?.reason_code || '等待派送' }}</span><span v-if="j.next_retry_at">下次重試 {{ j.next_retry_at }}</span><div><button v-if="['queued','retry_wait','running','blocked','partial'].includes(j.state)" :disabled="busy" @click="act(j,'cancel')">停止後續工作</button><button v-if="['blocked','partial','cancelled'].includes(j.state)" :disabled="busy" @click="act(j,'resume')">重新排入</button></div></article>
  <footer><button :disabled="!cursor || busy" @click="cursor=Math.max(0,cursor-20);load()">上一頁</button><span>第 {{ Math.floor(cursor/20)+1 }} 頁</span><button :disabled="next===null || busy" @click="cursor=next;load()">下一頁</button></footer>
</section></template>
<script setup>
import {ref,watch,onUnmounted} from 'vue';
import {secureFetch} from '../utils/lanAccess';
import {researchReason} from '../utils/researchReasons';
const props=defineProps({day:String});const health=ref({}),jobs=ref([]),filter=ref(''),cursor=ref(0),next=ref(null),busy=ref(false),error=ref('');
const resumePreview=ref(null),resumeResult=ref(null);
const names={idle:'目前無可派送工作',not_started:'尚未啟動',disabled:'已停用',waiting:'等待來源',queued:'排隊中',running:'執行中',retry_wait:'等待重試',blocked:'需要處理',partial:'部分完成',succeeded:'完成',cancelled:'已停止',cancel_requested:'等待目前請求結束'};
const states=['queued','running','retry_wait','blocked','partial','succeeded','cancelled'];
const reasons={source_unchanged_unresolved:'來源回應相同，停止無效重試；缺口仍待確認',source_contract_unverified:'來源契約未驗證',request_lifecycle_unknown:'前次請求歸屬尚未確認',capacity_reached:'儲存容量不足',pending_coverage_check:'仍有缺漏',rate_limited:'來源限流，保持原速',provider_timeout:'來源逾時'};
const gib=v=>((v || 0)/1024**3).toFixed(2);let serial=0,controller;
async function get(url,options={}){const r=await secureFetch(url,options);if(!r.ok)throw Error(r.status===409?'前次請求歸屬尚未確認，無法重新派送。':'狀態讀取或操作失敗。');return r.json();}
async function load(){controller?.abort();controller=new AbortController();const n=++serial;busy.value=true;error.value='';try{const q=new URLSearchParams({date:props.day,cursor:String(cursor.value),limit:'20'});if(filter.value)q.set('state',filter.value);const [h,j]=await Promise.all([get('/api/market-data/minutes/health',{signal:controller.signal}),get(`/api/market-data/minutes/jobs?${q}`,{signal:controller.signal})]);if(n===serial){health.value=h;jobs.value=j.items || [];next.value=j.next_cursor ?? null;}}catch(e){if(n===serial && e.name!=='AbortError')error.value=e.message;}finally{if(n===serial)busy.value=false;}}
async function act(job,action){busy.value=true;try{await get(`/api/market-data/minutes/jobs/${job.job_key}/${action}`,{method:'POST'});await load();}catch(e){error.value=e.message;}finally{busy.value=false;}}
async function previewResume(){const day=props.day;busy.value=true;error.value='';resumeResult.value=null;try{const result=await get('/api/market-data/minutes/resume-verified',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({date:day,dry_run:true})});if(day===props.day)resumePreview.value=result;}catch{error.value='無法預覽；請選已完成的歷史交易日，並確認來源契約已通過。';}finally{busy.value=false;}}
async function applyResume(){if(!resumePreview.value || resumePreview.value.date!==props.day)return;busy.value=true;error.value='';try{resumeResult.value=await get('/api/market-data/minutes/resume-verified',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({date:props.day,dry_run:false})});resumePreview.value=null;await load();}catch(e){error.value=e.message;}finally{busy.value=false;}}
watch(()=>props.day,()=>{resumePreview.value=null;resumeResult.value=null;});
watch(()=>props.day,()=>{cursor.value=0;load();},{immediate:true});onUnmounted(()=>{serial++;controller?.abort();});
</script>
<style scoped>.queue-status{margin:20px 0;padding:16px;background:#132437;border:1px solid #39556e;border-radius:12px}header,.stats,footer{display:flex;gap:12px;align-items:center;justify-content:space-between;flex-wrap:wrap}p,span,label{font-size:12px;line-height:1.7;color:#b9cde0}article{display:grid;gap:8px;padding:12px 0;border-top:1px solid #30465c}button,select{background:#223b52;color:#e4f3ff;border:1px solid #52738d;border-radius:8px;padding:7px;margin:4px}button:disabled{opacity:.45}button:focus-visible,select:focus-visible{outline:2px solid #8bdde0}label{display:flex;align-items:center;gap:8px}[role=alert]{color:#ffc095}</style>
