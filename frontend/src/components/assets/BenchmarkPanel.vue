<template>
  <details @toggle="load"><summary>含息基準設定</summary>
    <p>{{ data.notice }}</p><p v-if="error" role="alert">{{ error }}</p>
    <label>參考基準<select v-model="selected"><option value="">不比較</option><option v-for="b in data.available || []" :key="b.id" :value="b.id">{{ b.name }}（{{ b.currency }}）</option></select></label>
    <button :disabled="busy" @click="save">保存基準</button>
    <label>補齊月份<input type="month" v-model="month"></label><button :disabled="busy || !month" @click="refresh">下載官方含息指數</button>
    <p>已保存月份：{{ (data.months || []).join('、') || '無' }}。保存後重新整理資產績效，即可查看相同期間比較；缺少起訖資料時不計算。</p>
  </details>
</template>
<script setup>
import {ref} from 'vue';
const data=ref({}),selected=ref(''),month=ref(''),busy=ref(false),error=ref('');
async function request(path='',options){const r=await fetch('/api/strategy-tools/benchmark'+path,{...options,signal:AbortSignal.timeout(25000)});if(!r.ok)throw new Error('基準資料未通過驗證或來源無法使用');return r.json();}
async function run(fn){busy.value=true;error.value='';try{await fn();}catch(e){error.value=e.message;}finally{busy.value=false;}}
async function load(e){if(e.target.open)await run(async()=>{data.value=await request();selected.value=data.value.selected || '';});}
async function save(){await run(async()=>{data.value=await request('',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:selected.value || null})});});}
async function refresh(){await run(async()=>{await request('/month/'+month.value+'-01',{method:'POST'});data.value=await request();});}
</script>
<style scoped>details{margin:16px 0;padding:14px;border:1px solid var(--border,#555);border-radius:8px}summary{cursor:pointer}p,label{font-size:13px;line-height:1.6}label{display:block;margin:10px 0}input,select,button{margin:5px;padding:6px;background:var(--bg2,#18232b);color:inherit;border:1px solid var(--border,#555)}</style>
