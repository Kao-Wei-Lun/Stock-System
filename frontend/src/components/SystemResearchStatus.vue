<template>
  <section class="evidence-status" aria-label="服務與研究進度" :aria-busy="busy">
    <header><div><span class="eyebrow">SYSTEM · DATA · RESEARCH</span><h2>從資料到觀察機會</h2><p>服務就緒、資料完整與策略有效，分別核對。</p></div><button :disabled="busy" @click="load">{{ busy ? '更新中…' : '更新狀態' }}</button></header>
    <p v-if="errors.length" role="alert">部分狀態無法取得：{{ errors.join('、') }}。請勿將未取得資料視為正常。</p>
    <p v-if="jobs.data_health?.warnings?.length" role="alert">{{ jobs.data_health.warnings.join('；') }}</p>
    <p v-for="note in jobs.data_health?.notes || []" :key="note">{{ note }}</p>
    <div class="status-grid">
      <article><span>01 / 系統運作</span><h3 :class="{good:healthy}">{{ healthy ? '服務與排程就緒' : '尚待確認' }}</h3><p>排程 {{ jobs.active_count ?? '—' }} / {{ jobs.task_count ?? '—' }}；失敗 {{ jobs.failed_count ?? '—' }}</p><small>啟動 {{ stamp(ops.process_started_at) }}</small><small>載入版本 {{ ops.code_revision?.slice(0,10) || '未知' }}</small></article>
      <article><span>02 / 市場採樣</span><h3>以最後採樣為準</h3><p>{{ stamp(ops.last_market_sample_at) }}</p><small>盤中涵蓋率見下方。歷史採樣不代表目前即時；資料完整性獨立驗收。</small></article>
      <article><span>03 / 次日研究</span><h3>{{ pipeline.status==='ready' ? '已有凍結觀察計畫' : '等待條件與證據' }}</h3><p>已凍結 {{ pipeline.counts?.frozen ?? '—' }} · 待補證據 {{ pipeline.counts?.blocked ?? '—' }}</p><small>{{ researchReason(pipeline.reason) }}</small><small>目標日 {{ pipeline.target_session || '尚未確認' }} · 檢查 {{ stamp(pipeline.checked_at) }}</small></article>
    </div>
    <details><summary>研究準備明細與服務紀錄</summary><p>固定策略只建立觀察計畫。仍需成熟樣本、成本與樣本外驗證，不能以草稿數推定勝率。</p><p v-if="pipeline.research_reason">研究進度：{{ researchReason(pipeline.research_reason) }}</p>
      <div class="table-wrap"><table v-if="pipeline.items?.length"><thead><tr><th>標的</th><th>策略</th><th>進度</th><th>待處理原因</th></tr></thead><tbody><tr v-for="(r,i) in pipeline.items" :key="i"><td>{{ r.name && r.name!==r.ticker ? r.name : '' }} {{ r.ticker }}</td><td>{{ ruleName(r.strategy_id) }}</td><td>{{ ({frozen:'已凍結',blocked:'待補證據',cancelled:'已取消'})[r.status] || '待確認' }}</td><td>{{ (r.reasons?.length ? r.reasons : [r.reason]).filter(Boolean).map(researchReason).join('；') || '已通過準備檢查，仍須盤中確認' }}</td></tr></tbody></table></div>
      <p v-if="!ops.events?.length">尚無新版服務事件紀錄；不能據此判斷先前中斷原因。</p><ul v-else><li v-for="(e,i) in [...ops.events].reverse().slice(0,5)" :key="i">{{ stamp(e.at) }} · {{ eventName(e.event) }}{{ e.exit_code != null ? `（退出碼 ${e.exit_code}）` : '' }}</li></ul>
    </details>
  </section>
</template>
<script setup>
import {computed,onMounted,onUnmounted,ref} from 'vue';
import {secureFetch} from '../utils/lanAccess';
import {researchReason} from '../utils/researchReasons';
const ops=ref({}),ready=ref({}),jobs=ref({}),pipeline=ref({}),busy=ref(false),errors=ref([]);
const healthy=computed(()=>ready.value.ready && !ready.value.degraded && jobs.value.running && jobs.value.active_count===jobs.value.task_count && jobs.value.failed_count===0 && (jobs.value.business_failed_count ?? 0)===0 && jobs.value.data_health?.status!=='partial');
const stamp=v=>v && Number.isFinite(Date.parse(v)) ? new Date(v).toLocaleString('zh-TW',{timeZone:'Asia/Taipei',hour12:false}) : '尚無紀錄';
const ruleName=v=>({baseline_opening_retest:'原版開盤回測',heat_breakout_retest:'持續活躍突破',trend_pullback_recovery:'量縮回檔轉強',sector_broadening:'族群擴散'})[v] || '資料準備';
const eventName=v=>({started:'服務啟動',exited:'服務退出',restart_scheduled:'安排重啟',restart_breaker_open:'重啟保護已啟用',previous_session_unclosed:'上次未正常留下結束紀錄，原因待查'})[v] || '服務事件';
let alive=true,timer,controller;
async function load(){
  if(busy.value || document.hidden)return;busy.value=true;errors.value=[];controller=new AbortController();const timeout=setTimeout(()=>controller.abort(),10000);
  const entries=[['/api/system/operations',ops,'服務紀錄'],['/api/ready',ready,'就緒檢查'],['/api/scheduler/health',jobs,'排程'],['/api/research/pipeline',pipeline,'研究流程']];
  await Promise.all(entries.map(async([url,dest,label])=>{try{const r=await secureFetch(url,{signal:controller.signal});if(!r.ok)throw Error();const v=await r.json();if(alive)dest.value=v;}catch{if(alive){dest.value={};errors.value.push(label);}}}));
  clearTimeout(timeout);if(alive)busy.value=false;
}
onMounted(()=>{load();timer=setInterval(load,60000);});onUnmounted(()=>{alive=false;clearInterval(timer);controller?.abort();});
</script>
<style scoped>
.evidence-status{margin:20px 0;padding:24px;border:1px solid #304457;border-radius:18px;background:linear-gradient(115deg,#10242d,#111a29);color:#deebf4;font-family:'Segoe UI','Microsoft JhengHei',sans-serif}header{display:flex;justify-content:space-between;align-items:center;gap:16px}.eyebrow{font-size:10px;letter-spacing:2px;color:#89bcbf}h2{font-size:21px;margin:8px 0}p{font-size:13px;line-height:1.8;color:#acc1d2;margin:8px 0}button{border:1px solid #52747e;border-radius:9px;padding:10px 14px;background:#203d48;color:#d1f5f0;white-space:nowrap;cursor:pointer}button:disabled{opacity:.6}.status-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;margin:20px 0}.status-grid article{background:#101b29;border:1px solid #2a4356;border-radius:12px;padding:18px}.status-grid article>span{font-size:11px;color:#92b1c3}.status-grid h3{font-size:19px;margin:12px 0;color:#e6c59a}.status-grid h3.good{color:#8ddccb}small{display:block;font-size:11px;color:#9eb1c5;line-height:1.9;overflow-wrap:anywhere}summary{cursor:pointer;color:#9cd4d6;font-size:13px}details{border-top:1px solid #2d4558;padding-top:15px}ul{list-style:none;padding:0;font-size:12px;color:#9fb5c6;line-height:2}.table-wrap{overflow:auto}table{width:100%;min-width:570px;text-align:left;font-size:12px;border-collapse:collapse}td,th{padding:12px 10px;border-bottom:1px solid #2b4053}th{color:#91b3c5}[role=alert]{color:#f1c095}button:focus-visible,summary:focus-visible{outline:2px solid #94e7d5;outline-offset:3px}@media(max-width:800px){.status-grid{grid-template-columns:1fr}.evidence-status{padding:16px}header{align-items:flex-start}h2{font-size:19px}}
</style>
