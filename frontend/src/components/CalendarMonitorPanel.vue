<template><details @toggle="load"><summary>交易日曆維護狀態</summary>
  <p v-if="error" role="alert">{{ error }}</p>
  <p>公告監測：{{ labels[data.status] || '尚未檢查' }}<br>最近成功：{{ data.last_success_at || '未知' }}</p>
  <p v-for="year in data.annual || []" :key="year.year">{{ year.year }}：{{ year.status === 'verified' ? '官方年度已驗證' : '官方年度尚未取得有效資料' }}</p>
  <p v-for="item in data.review || []" :key="item.notice_id"><a :href="item.source" target="_blank" rel="noopener noreferrer">{{ item.title }}</a>（需人工核實，未自動改日曆）</p>
  <button :disabled="busy" @click="refresh">重新檢查官方來源</button>
  <p>服務每30分鐘監測公告；僅明確單日全市場休市公告自動納入。未知年份、公告待核實或監測過期時停止當日新判定。</p>
</details></template>
<script setup>
import {ref} from 'vue';
const data=ref({}),error=ref(''),busy=ref(false),labels={available:'已檢查',review_required:'待核實',unavailable:'來源不可用',not_checked:'尚未檢查'};
async function request(update=false){busy.value=true;error.value='';try{const r=await fetch('/api/strategy-tools/calendar'+(update?'/refresh':''),{method:update?'POST':'GET',signal:AbortSignal.timeout(55000)});if(!r.ok)throw new Error();data.value=await r.json();}catch{error.value='無法更新日曆狀態，請核對官方公告。';}finally{busy.value=false;}}
function load(e){if(e.target.open)request();}
function refresh(){request(true);}
</script>
<style scoped>details{padding:12px 0}summary{cursor:pointer}p{font-size:12px;line-height:1.6}a{color:var(--accent,#8cf)}</style>
