<template>
  <details class="minute-health" @toggle="opened">
    <summary>分鐘資料健康與回補 <span>盤後研究的資料基礎</span></summary>
    <div class="controls">
      <label>交易日<input v-model="day" type="date" @change="load"></label>
      <label>市場<select v-model="market" @change="load"><option value="">全部</option><option value="TSE">上市</option><option value="OTC">上櫃</option></select></label>
      <label>品質<select v-model="status" @change="load"><option value="">全部</option><option value="complete">完整</option><option value="partial">部分</option><option value="unknown">未知</option></select></label>
      <button :disabled="busy" @click="load">重新整理</button>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <div class="metrics"><div>完整名冊<strong>{{ data.universe_count ?? '未知' }}</strong></div><div>完整標的<strong>{{ data.counts?.complete ?? '未知' }}</strong></div><div>收集範圍內待確認<strong>{{ data.collection_scope ? (data.collection_scope.supported_counts.unknown ?? 0) : (data.counts?.unknown ?? '未知') }}</strong></div></div>
    <p v-if="data.collection_scope" class="collection-scope">收集範圍 {{ data.collection_scope.supported_count }} 檔；另有 {{ data.collection_scope.unsupported_count }} 檔尚未支援收集（含其他類型或未分類商品），仍保留在完整名冊，不視為已補齊。</p>
    <p v-if="data.status === 'universe_unavailable'" role="status">該日尚未建立研究母體，不能推定沒有缺漏。</p>
    <p>{{ data.notice || '有資料不代表完整；無成交與漏收必須分開驗證。' }}</p>
    <MinuteQueueStatus v-if="expanded" :day="day" />
    <MinuteEvidenceInspector v-if="expanded" :day="day" @repair="selectRepair" />
    <div class="table-wrap"><table v-if="data.items?.length"><thead><tr><th>標的</th><th>品質</th><th>已解釋分鐘</th><th>涵蓋率</th><th>研究資料集</th></tr></thead><tbody><tr v-for="row in data.items" :key="row.ticker"><td>{{ row.ticker }}</td><td>{{ row.collection_supported === false ? '尚未支援收集' : (labels[row.status] || '待查核') }}</td><td>{{ row.resolved_minutes ?? '未知' }} / {{ row.applicable_minutes ?? '未知' }}</td><td>{{ row.coverage_pct == null ? '未知' : `${row.coverage_pct.toFixed(1)}%` }}</td><td><button :disabled="busy || !data.universe_id || row.collection_supported === false" @click="freezeDataset(row.ticker)">保存資料集</button></td></tr></tbody></table></div>
    <p v-if="datasetId" role="status">資料集編號（供次日計畫與研究引用）：<code style="overflow-wrap:anywhere">{{ datasetId }}</code>。此編號固定保存當下版本，不代表資料完整。</p>
    <div v-if="data.total > 100" class="controls"><button :disabled="page <= 1 || busy" @click="page--; load(false)">上一頁</button><span>第 {{ page }} 頁</span><button :disabled="page*100 >= data.total || busy" @click="page++; load(false)">下一頁</button></div>
    <details ref="repairDetails"><summary>安排缺漏回補</summary><p>使用既有共用限速，先預覽範圍與請求數；不會提高下載速率。</p>
      <div class="controls"><label>標的（以逗號分隔）<input v-model="tickers" placeholder="2330.TW, 0050.TW"></label><label>開始<input v-model="start" type="date"></label><label>結束<input v-model="end" type="date"></label><button :disabled="busy || !tickers" @click="preview">預覽回補</button></div>
      <p v-if="estimate">預估 {{ estimate.estimated_requests }} 次請求；僅請求間隔至少 {{ estimate.minimum_spacing_duration_seconds }} 秒，尚未包含來源等待與重試。<button :disabled="busy" @click="submit">加入回補佇列</button></p>
      <p v-if="submitted" role="status">已加入佇列，將依時段與來源保護條件處理。</p>
    </details>
  </details>
</template>
<script setup>
import {ref,watch,onUnmounted} from 'vue';
import MinuteQueueStatus from './MinuteQueueStatus.vue';
import MinuteEvidenceInspector from './MinuteEvidenceInspector.vue';
import {secureFetch} from '../utils/lanAccess';
const expanded=ref(false);
const repairDetails=ref(null);
function selectRepair(value){if(!value)return;tickers.value=value.tickers.join(',');start.value=value.start;end.value=value.end;if(repairDetails.value)repairDetails.value.open=true;}
const today=new Date().toLocaleDateString('en-CA',{timeZone:'Asia/Taipei'});
const day=ref(today),market=ref(''),status=ref(''),page=ref(1),data=ref({}),error=ref(''),busy=ref(false);
const tickers=ref(''),start=ref(today),end=ref(today),estimate=ref(null),submitted=ref(false);
const datasetId=ref('');
const labels={complete:'完整',partial:'部分資料',unknown:'尚未確認',not_applicable:'不適用'};
let controller,serial=0,previewBody=null;
watch([tickers,start,end],()=>{estimate.value=null;previewBody=null;submitted.value=false;});
async function request(url,options={}){const r=await secureFetch(url,{...options,signal:options.signal || AbortSignal.timeout(15000)});if(!r.ok)throw new Error();return r.json();}
async function load(reset=true){if(reset!==false)page.value=1;controller?.abort();controller=new AbortController();const n=++serial;busy.value=true;error.value='';try{const q=new URLSearchParams({date:day.value,page:String(page.value)});if(market.value)q.set('market',market.value);if(status.value)q.set('status',status.value);const result=await request(`/api/market-data/minutes/coverage?${q}`,{signal:controller.signal});if(n===serial)data.value=result;}catch(e){if(n===serial && e.name!=='AbortError')error.value='無法讀取分鐘資料品質，請確認後端已更新。';}finally{if(n===serial)busy.value=false;}}
function opened(e){if(e.target===e.currentTarget){expanded.value=e.target.open;if(e.target.open)load();}}
async function preview(){busy.value=true;error.value='';submitted.value=false;try{previewBody={tickers:tickers.value.split(',').map(t=>t.trim()).filter(Boolean),start:start.value,end:end.value,purpose:'repair'};estimate.value=await request('/api/market-data/minutes/backfills',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...previewBody,dry_run:true})});}catch{previewBody=null;estimate.value=null;error.value='回補範圍無法預覽，請檢查代號、日期與交易日曆。';}finally{busy.value=false;}}
async function submit(){if(!previewBody)return;busy.value=true;error.value='';try{await request('/api/market-data/minutes/backfills',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...previewBody,dry_run:false})});submitted.value=true;estimate.value=null;previewBody=null;}catch{error.value='尚未成功加入佇列，請稍後檢查工作狀態。';}finally{busy.value=false;}}
async function freezeDataset(ticker){busy.value=true;error.value='';datasetId.value='';try{const r=await request('/api/market-data/minutes/datasets',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ticker,start:`${day.value}T09:00:00+08:00`,end:`${day.value}T13:25:00+08:00`,cutoff:new Date().toISOString(),mode:'as_observed',universe_id:data.value.universe_id})});datasetId.value=r.dataset_id;}catch{error.value='資料集未建立，請確認母體與分鐘證據已保存。';}finally{busy.value=false;}}
onUnmounted(()=>{serial++;controller?.abort();});
</script>
<style scoped>
.minute-health{margin:16px 0;border:1px solid #334155;border-radius:16px;padding:16px;background:linear-gradient(135deg,#101b2b,#10151f);color:#dbe7f5}summary{cursor:pointer;font-weight:650}summary span{font-weight:400;color:#9cb0c8;font-size:12px;margin-left:8px}.controls{display:flex;flex-wrap:wrap;gap:12px;align-items:end;margin:16px 0}label{display:grid;gap:6px;font-size:12px}input,select,button{padding:8px 10px;border:1px solid #40516a;border-radius:8px;background:#182538;color:#e5edf9}button{cursor:pointer}button:disabled{opacity:.5}input:focus-visible,select:focus-visible,button:focus-visible,summary:focus-visible{outline:2px solid #79c9f7;outline-offset:2px}.metrics{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}.metrics>div{padding:12px;border-radius:10px;background:#1c2b3c;font-size:12px}.metrics strong{display:block;font-size:22px;margin-top:8px}.table-wrap{overflow:auto}table{width:100%;border-collapse:collapse;font-size:13px}th,td{text-align:left;padding:10px;border-bottom:1px solid #304052}p{font-size:12px;line-height:1.7;color:#aebed2}[role=alert]{color:#ffabb5}@media(max-width:600px){.metrics{grid-template-columns:1fr}.controls{align-items:stretch;flex-direction:column}summary span{display:block;margin:6px 0}}
</style>
