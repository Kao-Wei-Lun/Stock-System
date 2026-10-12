<template>
  <section aria-label="共用股票預算" class="budget">
    <strong>共用股票預算（條件試算）</strong>
    <button type="button" :disabled="busy" @click="refresh">重新試算</button>
    <p v-if="result.status === 'available'">確認日期 {{ result.profile_as_of }} · 資金池 {{ money(result.equity) }}<br>既有持倉停損風險估計 {{ money(result.existing_stop_risk) }}<br>條件預留後現金 {{ money(result.remaining_cash) }} · 風險餘額 {{ money(result.remaining_risk) }}</p>
    <p v-else>{{ result.reason || '尚未提供當日確認的資金及持倉，個人額度未知。' }}</p>
    <p v-for="row in result.allocations || []" :key="row.plan_id">{{ row.ticker }}：{{ row.quantity }} 股條件預算 · {{ row.reason }}</p>
    <p role="status" v-if="message">{{ message }}</p>
    <details @toggle="onToggle"><summary>設定單一新臺幣股票資金池</summary>
      <p>請填寫這個資金池的全部一般股票與現金。其他資產或獨立 Bot 帳戶不自動合併；每日重新確認。成本欄位是自行設定的費用與滑價緩衝假設。</p>
      <form @submit.prevent="save">
        <label>持倉確認日期<input type="date" v-model="form.as_of" required></label>
        <label v-for="field in fields" :key="field.key">{{ field.label }}<input type="number" v-model.number="form[field.key]" min="0" :max="field.max" step="any" required></label>
        <label>最小股數單位<select v-model.number="form.lot_size"><option :value="1000">1,000 股</option><option :value="1">1 股（自行考慮最低手續費）</option></select></label>
        <fieldset v-for="(position, index) in form.positions" :key="index">
          <legend>持倉 {{ index + 1 }}</legend>
          <label>股票代號<input v-model="position.ticker" placeholder="2330.TW" required></label>
          <label>產業（與計畫名稱一致）<input v-model="position.sector" required></label>
          <label>股數<input type="number" v-model.number="position.quantity" min="1" step="1" required></label>
          <label>確認價格<input type="number" v-model.number="position.market_price" min="0.01" step="any" required></label>
          <label>失效價（未填則不分配新預算）<input type="number" v-model.number="position.stop_price" min="0.01" step="any"></label>
          <button type="button" @click="form.positions.splice(index, 1)">移除持倉列</button>
        </fieldset>
        <button type="button" @click="form.positions.push({ticker:'',sector:'',quantity:1,market_price:'',stop_price:null})">新增持倉</button>
        <label><input type="checkbox" v-model="form.holdings_complete" required>我已完整列出此資金池持倉（空白表示沒有股票持倉）</label>
        <button :disabled="busy">保存並重新試算</button>
      </form>
    </details>
    <p>只依凍結計畫試算，不下單、不把預算當成成交；跳空損失可能超過停損風險估計。</p>
  </section>
</template>
<script setup>
import { onMounted, ref, watch } from 'vue';
const props = defineProps({snapshotAsOf:String});
const form = ref({as_of:'',cash:'',total_risk_pct:'',trade_risk_pct:'',ticker_limit_pct:'',sector_limit_pct:'',buy_cost_pct:'',sell_cost_pct:'',lot_size:1000,holdings_complete:false,positions:[]});
const result = ref({}), message = ref(''), busy = ref(false);
let loaded = false;
const fields = [{key:'cash',label:'可用現金（TWD）',max:1e12},{key:'total_risk_pct',label:'總停損風險上限（%）',max:100},{key:'trade_risk_pct',label:'單筆停損風險上限（%）',max:100},{key:'ticker_limit_pct',label:'單股曝險上限（%）',max:100},{key:'sector_limit_pct',label:'產業曝險上限（%）',max:100},{key:'buy_cost_pct',label:'買入成本緩衝（%）',max:10},{key:'sell_cost_pct',label:'賣出成本緩衝（%）',max:10}];
const money = value => value == null ? '未知' : Number(value).toLocaleString('zh-TW', {maximumFractionDigits:2});
async function request(url, options) {
  const response = await fetch(url, {...options, signal:AbortSignal.timeout(10000)});
  if (!response.ok) throw new Error('資料未通過驗證或服務不可用；請檢查日期、金額與完整持倉。');
  return response.json();
}
async function preview() { result.value = await request('/api/opportunities/budget-preview', {method:'POST'}); }
async function refresh() { try { await preview(); } catch(error) { message.value = error.message; result.value = {reason:'無法更新預算，請勿沿用先前額度。'}; } }
async function onToggle(event) {
  if (!event.target.open || loaded) return;
  try { const data = await request('/api/opportunities/risk-profile'); if(data.profile) form.value = data.profile; loaded = true; }
  catch(error) { message.value = error.message; }
}
async function save() {
  busy.value = true; message.value = '';
  try {
    const payload = {...form.value, positions:form.value.positions.map(p=>({...p,stop_price:p.stop_price === '' ? null : p.stop_price}))};
    await request('/api/opportunities/risk-profile', {method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    await preview(); message.value = '已保存；條件預算不會送出委託。';
  } catch(error) { message.value = error.message; }
  finally { busy.value = false; }
}
onMounted(refresh);
watch(() => props.snapshotAsOf, refresh);
</script>
<style scoped>
.budget {border-top:1px solid var(--border,#555);padding-top:12px;margin-top:12px;} p,label,summary {font-size:12px;line-height:1.6;} label {display:block;margin:8px 0;} input:not([type=checkbox]),select {width:100%;box-sizing:border-box;color:var(--text1,#fff);background:var(--bg2,#18232b);border:1px solid var(--border,#555);padding:5px;} fieldset {border:1px solid var(--border,#555);margin:10px 0;} button {margin:4px 0;padding:5px;cursor:pointer;} summary {cursor:pointer;}
</style>
