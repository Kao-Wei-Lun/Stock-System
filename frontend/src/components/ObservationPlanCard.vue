<template>
  <details :open="!!seed" class="plan-workspace" @toggle="opened">
    <summary>次日觀察計畫 <span>版本紀錄 · 條件確認 · 資料品質</span></summary>
    <p>觀察條件由保存的行情計算，凍結後才追蹤。計畫不是交易指示，研究中不提供預測勝率。</p>
    <form @submit.prevent="create">
      <label>股票代碼<input v-model="draft.ticker" placeholder="2330.TW" required pattern="[0-9]{4,6}[A-Z]?\.TW(O)?" /></label>
      <label>研究規則<select v-model="draft.strategy_id"><option v-for="(label,key) in names" :value="key" :key="key">{{ label }}</option></select></label>
      <label>資料日期<input type="date" v-model="draft.report_date" required /></label>
      <label>目標交易日<input type="date" v-model="draft.target_session" required /></label>
      <label class="wide">分鐘資料集編號<input v-model="dataset" placeholder="使用分鐘資料健康頁建立的資料集編號" required /></label>
      <button :disabled="busy">{{ editing ? '另存新版本' : '建立草稿' }}</button><button v-if="editing" type="button" @click="editing=null">結束編修</button>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="!busy && !items.length">尚未建立計畫。缺少來源驗證時仍可保留草稿，不能凍結成已確認條件。</p>
    <article v-for="plan in items" :key="plan.plan_id">
      <header><strong>{{ plan.ticker }} · {{ names[plan.strategy_id] }}</strong><span>第 {{ plan.revision }} 版 · {{ status(plan) }}</span></header>
      <p>{{ plan.report_date }} → {{ plan.target_session }} · {{ plan.active_revision ? `追蹤第 ${plan.active_revision} 版` : '尚未啟用觀察' }}</p>
      <dl><dt>確認價位</dt><dd>{{ plan.conditions.reference_price ?? '09:15 後以完整開盤區間高點計算' }}</dd><dt>失效價位</dt><dd>{{ plan.conditions.invalidation_price ?? '開盤區間低點' }}</dd><dt>不追價上限</dt><dd>{{ plan.conditions.max_entry_price ?? '開盤高點 + 0.5 ATR' }}</dd></dl>
      <p v-if="plan.freeze_event">凍結時間 {{ plan.freeze_event.available_at }}<strong v-if="plan.freeze_event.late_plan"> · 開盤後加入，僅追蹤此後訊號</strong></p>
      <p v-if="plan.evidence_reasons?.length" class="limits">資料限制：{{ plan.evidence_reasons.map(reason).join('、') }}</p>
      <p v-if="plan.latest_event?.reason_code">最近狀態：{{ reason(plan.latest_event.reason_code) }} · {{ plan.latest_event.observed_at || plan.latest_event.available_at }}</p>
      <div class="actions"><button :disabled="busy || plan.evidence_status!=='verified' || plan.conditions.status!=='watch_only' || !!plan.freeze_event" @click="action(plan,'freeze')">凍結此版本</button><button :disabled="busy" @click="edit(plan)">修訂草稿</button><button :disabled="busy || !plan.active_revision" @click="action(plan,'cancel')">停止觀察</button><button @click="history(plan)">版本紀錄</button></div>
      <details v-if="histories[plan.plan_id]" open><summary>保存的修訂與事件</summary><p v-for="r in histories[plan.plan_id].revisions" :key="r.revision">第 {{ r.revision }} 版 · {{ r.created_at }} · {{ r.target_session }}</p><p v-for="e in histories[plan.plan_id].events" :key="e.event_id">{{ e.lifecycle_status }} · {{ e.observed_at || e.available_at }} · {{ reason(e.reason_code) }}</p></details>
    </article>
    <button v-if="cursor!==null" :disabled="busy" @click="load(true)">載入更多</button>
  </details>
</template>
<script setup>
import { ref, onUnmounted, watch } from 'vue';
const props=defineProps({seed:Object});
const names={baseline_opening_retest:'開盤區間回測對照',heat_breakout_retest:'持續活躍與突破回測',trend_pullback_recovery:'趨勢量縮回檔再轉強',sector_broadening:'族群擴散與開盤回測'};
const items=ref([]),busy=ref(false),error=ref(''),dataset=ref(''),editing=ref(null),cursor=ref(null),histories=ref({});
const draft=ref({ticker:'',strategy_id:'trend_pullback_recovery',report_date:'',target_session:''});
watch(()=>props.seed,v=>{if(v){draft.value.ticker=v.ticker;draft.value.report_date=v.report_date || '';draft.value.target_session=v.target_session || '';editing.value=null;}},{immediate:true});
let controller;
const labels={daily_source_contract_unverified:'日 K 單位／價格基準待確認',corporate_action_basis_unverified:'除權息／股務事件待核對',matched_sector_evidence_unavailable:'缺少相同族群母體證據',minute_dataset_incomplete:'分鐘資料不完整',reconstructed_dataset:'事後重建資料',daily_history_incomplete:'日 K 歷史不足',benchmark_missing:'指數比較資料不足',missing_minutes:'尚無有效分鐘',missing_tail:'最近分鐘缺漏',confirmed_observation:'條件已確認',invalidation:'已觸及失效條件',user_cancelled:'使用者停止觀察'};
const reason=key=>labels[key] || key || '—';
const status=p=>({draft:'草稿',frozen:'已凍結',watching:'待觀察',triggered:'條件已確認',cancelled:'已停止',expired:'已到期'}[p.latest_event?.lifecycle_status || p.lifecycle_status] || '資料不足');
async function request(url,options={}) { const r=await fetch(url,options);const value=await r.json();if(!r.ok)throw new Error(typeof value.detail==='string'?value.detail:'請檢查輸入格式');return value; }
async function load(more=false) { controller?.abort();controller=new AbortController();busy.value=true;error.value='';try{const r=await request(`/api/opportunities/plans?cursor=${more?cursor.value:0}`,{signal:controller.signal});items.value=more?[...items.value,...r.items]:r.items;cursor.value=r.next_cursor;}catch(e){if(e.name!=='AbortError')error.value=`計畫讀取失敗：${reason(e.message)}`;}finally{busy.value=false;} }
function opened(e){if(e.target.open && !items.value.length)load();}
function edit(p){editing.value={id:p.plan_id,revision:p.revision};draft.value={ticker:p.ticker,strategy_id:p.strategy_id,report_date:p.report_date,target_session:p.target_session};dataset.value=p.dataset_ids.join(',');}
async function create(){busy.value=true;error.value='';try{const body={...draft.value,dataset_ids:dataset.value.split(',').map(s=>s.trim()).filter(Boolean),...(editing.value?{expected_revision:editing.value.revision}:{})};await request(`/api/opportunities/plans${editing.value?`/${editing.value.id}/revisions`:''}`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});editing.value=null;await load();}catch(e){error.value=`建立失敗：${reason(e.message)}`;}finally{busy.value=false;}}
async function action(p,kind){busy.value=true;error.value='';try{await request(`/api/opportunities/plans/${p.plan_id}/${kind}`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({expected_revision:p.revision})});await load();}catch(e){error.value=`操作失敗：${reason(e.message)}`;}finally{busy.value=false;}}
async function history(p){try{histories.value[p.plan_id]=await request(`/api/opportunities/plans/${p.plan_id}/history`);}catch(e){error.value=e.message;}}
onUnmounted(()=>controller?.abort());
</script>
<style scoped>
.plan-workspace{margin:20px 0;padding:18px;border:1px solid #314653;border-radius:16px;background:#101c27;color:#dce8ef}.plan-workspace summary{cursor:pointer;font-weight:650}.plan-workspace summary span{display:block;margin-top:6px;color:#a6becb;font-size:12px}form{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin:18px 0}label{display:grid;gap:6px;font-size:12px}.wide{grid-column:1/-1}input,select,button{background:#182d3b;color:#e6f4fb;border:1px solid #537184;border-radius:8px;padding:9px;max-width:100%;min-width:0}button{cursor:pointer}button:disabled{opacity:.5;cursor:default}article{padding:16px;margin-top:14px;background:#152635;border-radius:12px}header{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}header span{font-size:12px;color:#91d4e7}dl{display:grid;grid-template-columns:100px 1fr;gap:8px}dd{margin:0;overflow-wrap:anywhere}.limits,[role=alert]{color:#ffd18d}.actions{display:flex;gap:8px;flex-wrap:wrap}p{font-size:13px;line-height:1.7;overflow-wrap:anywhere}@media(max-width:500px){form{grid-template-columns:1fr}.plan-workspace{padding:12px}article{padding:12px}}
</style>
