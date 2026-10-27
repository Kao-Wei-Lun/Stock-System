<template><details class="report-evidence" @toggle="toggle"><summary>查看同日報告的固定證據版本</summary><p>這裡讀取日報已保存的版本；截止時間可能晚於上方選定的回放時間，不會重算或改寫原報告。</p><p v-if="error" role="status">{{ error }}</p><template v-if="value"><p>截止：{{ value.cutoff }}<br>版本：<code>{{ value.data_revision }}</code></p><ul><li v-for="fact in value.facts" :key="fact.evidence_id">{{ fact.text }}</li></ul><p>{{ value.risk_notice }}</p></template></details></template>
<script setup>
import {ref,watch,onUnmounted} from 'vue';
import {secureFetch} from '../utils/lanAccess';
const props=defineProps({day:{type:String,required:true}}),value=ref(null),error=ref('');let open=false,controller,serial=0;
async function load(){controller?.abort();const id=++serial;value.value=null;error.value='';if(!open)return;controller=new AbortController();try{const r=await secureFetch(`/api/reports/afterhours-context?report_date=${encodeURIComponent(props.day)}`,{signal:controller.signal});if(r.status===404){if(id===serial)error.value='此日尚未產生共用證據版本。';return;}if(!r.ok)throw Error();const result=await r.json();if(id===serial)value.value=result;}catch(e){if(id===serial && e.name!=='AbortError')error.value='無法讀取報告證據，請稍後再試。';}}
function toggle(e){if(e.target!==e.currentTarget)return;open=e.target.open;load();}
watch(()=>props.day,load);onUnmounted(()=>{serial++;controller?.abort();});
</script>
<style scoped>.report-evidence{border:1px solid #405b74;border-radius:10px;padding:12px;margin-top:16px;font-size:12px;color:#dceefa}summary{cursor:pointer}p,li{line-height:1.7}code{overflow-wrap:anywhere;color:#90dbe3}ul{padding-left:20px}</style>
