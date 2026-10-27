<template>
  <details class="research" @toggle="toggle">
    <summary>策略研究工作區 <span>離線驗證 · 成本敏感性 · 樣本外結果</span></summary>
    <p>固定規則、成本與資料版本後再研究。初步勝率不是下一筆成功機率；未達 100 筆封閉交易及 60 個交易日會顯示證據不足。</p>
    <div class="rules"><article v-for="rule in registry.items || []" :key="rule.strategy_id"><strong>{{ rule.label || rule.rules?.label }}</strong><p>{{ rule.notice }}</p></article></div>
    <p v-if="!registry.cost_versions?.length" class="warning">尚無經核對的股票成本版本。需先確認稅費、適用日期、交易單位與價格跳動規則，才能排入研究。</p>
    <form @submit.prevent="submit">
      <label>成本版本<select v-model="cost" required><option value="" disabled>選擇已核對版本</option><option v-for="v in registry.cost_versions || []" :key="v" :value="v">{{ v }}</option></select></label>
      <p v-if="cost">{{ registry.cost_models?.find(v=>v.version===cost)?.assumptions }} 適用 {{ registry.cost_models?.find(v=>v.version===cost)?.effective_from }} 至 {{ registry.cost_models?.find(v=>v.version===cost)?.effective_through }}。</p>
      <label>分鐘資料集編號（包含觸發日，以逗號分隔）<textarea v-model="datasets" rows="2" required /></label>
      <fieldset><legend>凍結計畫版本</legend><label v-for="p in plans" :key="p.plan_id"><input type="checkbox" v-model="selected" :value="p.plan_id" />{{ p.ticker }} · {{ p.target_session }} · 第 {{ p.revision }} 版</label><p v-if="!plans.length">尚無可研究的已凍結版本。</p></fieldset>
      <button :disabled="busy || !cost || !selected.length">排入離線研究</button>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <article v-for="run in runs" :key="run.run_id" class="run">
      <header><strong>{{ state(run.state) }}</strong><span>{{ run.created_at }} · 第 {{ run.attempt_number }} 次登錄</span></header>
      <progress v-if="['queued','running'].includes(run.state)" :value="run.progress" max="1" aria-label="研究進度" />
      <button v-if="['queued','running'].includes(run.state)" @click="cancel(run)">停止後續研究</button>
      <p v-if="run.error_code" role="alert">研究未完成：{{ run.error_code }}</p>
      <template v-if="run.result">
        <p>{{ run.result.notice }}</p><p>候選 {{ run.result.candidate_count }} · 已記錄觸發 {{ run.result.trigger_count }} · 資料 {{ run.result.splits?.provided_sessions }}／{{ run.result.splits?.required_sessions }} 個交易日</p>
        <p v-if="run.result.splits?.status!=='available'" class="warning">歷史長度不足或日期缺漏，未形成固定 120／20／20 日切分。以下僅為初步觀察。</p>
        <section v-for="(group,key) in run.result.strategies" :key="key"><h4>{{ ruleName(key) }}</h4>
          <div class="stats"><div>有效封閉交易<strong>{{ group['1'].closed_trades }}</strong></div><div>淨勝率<strong>{{ percent(group['1'].net_win_rate) }}</strong></div><div>平均淨損益<strong>{{ amount(group['1'].mean_net_pnl) }}</strong></div></div>
          <p>95% 勝率區間：{{ interval(group['1'].win_rate_95_wilson) }} · 獨立日期 {{ group['1'].distinct_dates }} · 打平 {{ group['1'].breakeven_count }}</p>
          <p>跳過／缺資料／未解：{{ group['1'].outcome_counts }}；同棒雙觸價 {{ group['1'].ambiguous_bar_count }} 次。</p>
          <details><summary>成本與樣本外比較</summary><table><thead><tr><th>可變摩擦</th><th>封閉交易</th><th>平均淨損益</th></tr></thead><tbody><tr v-for="f in ['1','1.5','2']" :key="f"><td>{{ f }} 倍</td><td>{{ group[f].closed_trades }}</td><td>{{ amount(group[f].mean_net_pnl) }}</td></tr></tbody></table><p>樣本外 {{ group.out_of_sample.closed_trades }} 筆；平均淨損益 {{ amount(group.out_of_sample.mean_net_pnl) }}。比較結論：{{ comparison(run.result.comparisons?.[key]?.status) }}</p><p>資金 100 萬元／最多 5 檔的回撤：{{ percent(group.portfolio.max_drawdown) }}；未解交易 {{ group.portfolio.unresolved_outcomes }} 筆，若非零不能代表完整資產曲線。</p><p>排除原因：{{ group['1'].reason_counts }}</p></details>
        </section>
        <a :href="`/api/research/runs/${run.run_id}/results`" target="_blank" rel="noopener">查看結構化結果與證據版本</a>
      </template>
    </article>
  </details>
</template>
<script setup>
import {ref,onUnmounted} from 'vue';
const registry=ref({}),plans=ref([]),runs=ref([]),selected=ref([]),cost=ref(''),datasets=ref(''),busy=ref(false),error=ref('');
let timer,open=false,controller,serial=0;
const amount=v=>v==null?'未提供':Number(v).toFixed(2),percent=v=>v==null?'未提供':`${(v*100).toFixed(1)}%`;
const interval=v=>v?`${percent(v[0])}～${percent(v[1])}`:'未提供';
const state=v=>({queued:'等待研究',running:'研究中',completed:'已完成計算',failed:'未完成',cancelled:'已停止'}[v] || v);
const comparison=v=>({criteria_met_exploratory:'探索性條件達標，仍需前瞻驗證',not_demonstrated:'未證實兼顧回撤與機會',not_comparable:'缺少可比證據'}[v] || '未證實改善');
const ruleName=key=>registry.value.items?.find(r=>r.strategy_id===key)?.rules?.label || key;
async function request(url,options={}){const r=await fetch(url,options);const v=await r.json();if(!r.ok)throw new Error(typeof v.detail==='string'?v.detail:'請檢查輸入');return v;}
async function load(){controller?.abort();controller=new AbortController();const id=++serial;error.value='';try{const [r,p,h]=await Promise.all(['/api/research/strategies','/api/opportunities/plans?limit=200','/api/research/runs'].map(url=>request(url,{signal:controller.signal})));if(id!==serial)return;registry.value=r;plans.value=p.items.filter(p=>p.freeze_event);runs.value=h.items;}catch(e){if(e.name!=='AbortError' && id===serial)error.value=`研究資料讀取失敗：${e.message}`;}finally{clearTimeout(timer);if(open && id===serial && runs.value.some(r=>['queued','running'].includes(r.state)))timer=setTimeout(load,5000);}}
function toggle(e){if(e.target!==e.currentTarget)return;open=e.target.open;if(open)load();else{clearTimeout(timer);controller?.abort();}}
async function submit(){busy.value=true;error.value='';try{const values=plans.value.filter(p=>selected.value.includes(p.plan_id));await request('/api/research/runs',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({strategy_version:registry.value.items[0].strategy_version,strategy_ids:[...new Set(values.map(p=>p.strategy_id))],plan_refs:values.map(p=>({plan_id:p.plan_id,revision:p.revision})),dataset_ids:datasets.value.split(',').map(x=>x.trim()).filter(Boolean),cost_version:cost.value,idempotency_key:crypto.randomUUID()})});await load();}catch(e){error.value=`研究未排入：${e.message}`;}finally{busy.value=false;}}
async function cancel(run){try{await request(`/api/research/runs/${run.run_id}/cancel`,{method:'POST'});await load();}catch(e){error.value=e.message;}}
onUnmounted(()=>{open=false;serial++;clearTimeout(timer);controller?.abort();});
</script>
<style scoped>
.research{margin:18px 0;padding:18px;border:1px solid #36545d;border-radius:16px;background:#101e26;color:#e1edf1}summary{cursor:pointer;font-weight:650}summary span{display:block;font-size:12px;color:#9cb6c4;margin-top:6px}p{font-size:13px;line-height:1.7;overflow-wrap:anywhere}.rules{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.rules article,.run{background:#192c37;padding:14px;border-radius:12px;margin:12px 0}form{display:grid;gap:12px}label{display:grid;gap:6px;font-size:13px}fieldset{border:1px solid #47616d;border-radius:8px}fieldset label{display:flex;align-items:center;margin:8px 0}select,textarea,button{background:#203947;color:#e7f6fc;border:1px solid #5d7b88;border-radius:8px;padding:9px;max-width:100%;min-width:0}button{cursor:pointer}button:disabled{opacity:.5;cursor:default}.warning,[role=alert]{color:#ffd29a}.stats{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}.stats>div{background:#10202a;padding:10px;font-size:12px;border-radius:9px}.stats strong{display:block;font-size:20px;margin-top:6px}header{display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap}header span{font-size:12px;color:#a5c1ce}table{width:100%;text-align:left;font-size:13px}td,th{padding:8px}a{color:#8bdcf0}progress{width:100%;margin:14px 0}@media(max-width:500px){.rules,.stats{grid-template-columns:1fr}.research{padding:12px}}
</style>
