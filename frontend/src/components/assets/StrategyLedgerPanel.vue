<template>
  <details class="ledger" @toggle="open"><summary>跨策略共用帳本與曝險（人工記帳）</summary>
    <p>選擇單一新臺幣資金池。實際記帳與模擬分開，不合併既有 Bot 本金；本功能不下單。</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <form @submit.prevent="create">
      <label>帳本名稱<input v-model="name" required maxlength="80"></label>
      <label>用途<select v-model="mode"><option value="manual_simulation">模擬研究</option><option value="manual_actual">實際交易人工記帳</option></select></label>
      <label>期初現金<input v-model.number="cash" type="number" min="0" step="any" required></label>
      <button :disabled="busy">建立資金池</button>
    </form>
    <label>查看資金池<select v-model="selected" @change="refresh"><option value="">請選擇</option><option v-for="p in pools" :key="p.id" :value="p.id">{{ p.name }} · {{ p.mode === 'manual_actual' ? '實際記帳' : '模擬研究' }}</option></select></label>
    <template v-if="book">
      <p>現金 {{ money(book.summary.cash) }} · 權益 {{ money(book.summary.equity) }} · 保證金 {{ money(book.summary.margin_used) }} · 可用現金 {{ money(book.summary.free_cash) }}</p>
      <p>淨投入 {{ money(book.summary.net_contributions) }} · 投資損益 {{ money(book.summary.investment_pnl) }} · 總名目曝險 {{ money(book.summary.gross_notional) }} · 淨名目曝險 {{ money(book.summary.net_notional) }}</p>
      <p>{{ book.summary.notice }}</p>
      <p v-for="(s,key) in book.summary.strategies" :key="key">{{ key }}：已實現 {{ money(s.realized) }}／未實現 {{ money(s.unrealized || 0) }}／費稅 {{ money(s.fees+s.taxes) }}／淨損益 {{ money(s.net_pnl) }}</p>
      <p v-for="p in book.summary.positions" :key="p.strategy+p.symbol">{{ p.strategy }} · {{ p.symbol }} · {{ p.quantity }} 股／口 · {{ p.sector }} · 評價 {{ p.mark }}（{{ p.mark_at }}）</p>
      <p v-for="(s,key) in book.summary.sectors" :key="key">{{ key }}：總曝險 {{ money(s.gross) }}／淨曝險 {{ money(s.net) }}</p>
      <form @submit.prevent="append">
        <label>事件<select v-model="entry.kind"><option value="trade">已發生交易記帳</option><option value="mark">更新評價價格</option><option value="deposit">外部入金</option><option value="withdrawal">外部出金</option><option value="income">股息／利息收入</option><option value="expense">獨立費用支出</option></select></label>
        <label>發生時間<input v-model="at" type="datetime-local" required></label>
        <template v-if="['deposit','withdrawal','income','expense'].includes(entry.kind)"><label>金額<input type="number" v-model.number="entry.amount" min="0.01" step="any" required></label><label v-if="['income','expense'].includes(entry.kind)">策略名稱<input v-model="entry.strategy" required></label></template>
        <template v-else>
          <label>標的代號<input v-model="entry.symbol" required></label>
          <label>成交／評價價格<input v-model.number="entry.price" type="number" min="0.01" step="any" required></label>
          <template v-if="entry.kind === 'trade'">
            <label>策略名稱<input v-model="entry.strategy" required></label>
            <label>產業／風險群組<input v-model="entry.sector" required></label>
            <label>商品<select v-model="entry.instrument"><option value="stock">股票</option><option value="future">期貨</option></select></label>
            <label>股數／口數（買正、賣負）<input v-model.number="entry.quantity" type="number" step="1" required></label>
            <template v-if="entry.instrument === 'future'"><label>每點金額<input v-model.number="entry.multiplier" type="number" min="0.01" step="any" required></label><label>每口保證金<input v-model.number="entry.margin" type="number" min="0.01" step="any" required></label></template>
            <label>手續費<input v-model.number="entry.fee" type="number" min="0" step="any" required></label>
            <label>稅金<input v-model.number="entry.tax" type="number" min="0" step="any" required></label>
          </template>
        </template>
        <button :disabled="busy">記錄事件（不送單）</button>
      </form>
      <p>事件依時間追加且保留，不可直接刪改；錯誤請記錄對應沖銷交易。評價時間過舊時，曝險不代表目前市況。</p>
      <details><summary>事件紀錄（{{ book.events.length }} 筆）</summary><p v-for="e in book.events" :key="e.request_id">{{ e.at }} · {{ e.kind }} · {{ e.strategy }} {{ e.symbol }} {{ e.quantity }} @ {{ e.price }} · 金額 {{ e.amount }} · 費稅 {{ e.fee+e.tax }}</p></details>
    </template>
  </details>
</template>
<script setup>
import {ref} from 'vue';
const pools=ref([]),selected=ref(''),book=ref(null),name=ref(''),cash=ref(''),mode=ref('manual_simulation'),error=ref(''),busy=ref(false),at=ref('');
const entry=ref({kind:'trade',strategy:'',symbol:'',sector:'',instrument:'stock',quantity:0,price:0,multiplier:1,margin:0,fee:0,tax:0,amount:0});
let pending=null;
const money=v=>Number(v).toLocaleString('zh-TW',{maximumFractionDigits:2});
async function request(url,options){const r=await fetch('/api/strategy-tools'+url,{...options,signal:AbortSignal.timeout(15000)});const data=await r.json();if(!r.ok)throw new Error(typeof data.detail==='string'?data.detail:'資料無效，請檢查必填欄位與日期。');return data;}
async function run(fn){busy.value=true;error.value='';try{await fn();}catch(e){error.value=e.message;}finally{busy.value=false;}}
async function open(e){if(e.target.open)await run(async()=>{pools.value=(await request('/pools')).items;});}
async function refresh(){book.value=null;pending=null;if(selected.value)await run(async()=>{book.value=await request('/pools/'+selected.value);});}
async function create(){await run(async()=>{const data=await request('/pools',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:name.value,mode:mode.value,starting_cash:cash.value})});pools.value=(await request('/pools')).items;selected.value=data.id;book.value=await request('/pools/'+data.id);});}
async function append(){await run(async()=>{
  const value={...entry.value,at:new Date(at.value).toISOString()};
  if(value.instrument==='stock'){value.multiplier=1;value.margin=0;}
  const signature=JSON.stringify(value);
  if(!pending || pending.signature!==signature)pending={signature,request_id:crypto.randomUUID()};
  await request('/pools/'+selected.value+'/events',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...value,request_id:pending.request_id})});
  book.value=await request('/pools/'+selected.value);pending=null;at.value='';
});}
</script>
<style scoped>
.ledger{padding:16px;border:1px solid var(--border,#555);border-radius:10px;margin:16px 0;color:var(--text1,inherit)}summary{cursor:pointer;font-weight:600}p{font-size:13px;line-height:1.7}form{display:flex;flex-wrap:wrap;align-items:end;gap:12px;margin:16px 0}label{display:flex;flex-direction:column;gap:5px;font-size:12px}input,select,button{padding:7px;color:inherit;background:var(--bg2,#18232b);border:1px solid var(--border,#555);border-radius:5px}button{cursor:pointer}[role=alert]{color:#f88}
</style>
