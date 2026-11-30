<template><div v-if="researchFeatures.review_ui" class="review-controls">
  <div class="review-top"><label>使用方式<select v-model="state.mode"><option value="live">盤中監控</option><option value="review">盤後研究</option></select></label>
  <template v-if="state.mode === 'review'"><label>交易日<input type="date" v-model="state.day" :max="today"></label><label>資料基礎<select v-model="state.basis"><option value="as_observed">當時已知</option><option value="research_reconstructed">事後重建</option></select></label></template></div>
  <div v-if="state.mode === 'review'" class="review-play"><button :disabled="!points.length" @click="playing=!playing">{{ playing ? '暫停' : '播放' }}</button><button :disabled="index<=0" @click="step(-1)">前一筆</button><input aria-label="歷史時間軸" type="range" min="0" :max="Math.max(0,points.length-1)" :value="index" :disabled="!points.length" @input="select(Number($event.target.value))"><button :disabled="index>=points.length-1" @click="step(1)">後一筆</button><time>{{ stamp }}</time></div>
  <p v-if="state.mode === 'review'">{{ state.basis === 'as_observed' ? '僅使用當時已保存的證據；舊封存未證明取得時間時不納入。' : '事後重建：可以檢視行情，但不能代表當時系統已發現機會。' }} <span v-if="points[index]?.gap_before_seconds > 35">此處前方有採樣缺口。</span></p>
  <p v-if="error" role="alert">{{ error }}</p><p v-else-if="state.mode === 'review' && !loading && !points.length" role="status">所選日期沒有此資料基礎的封存；可更換日期或切換事後重建，不代表沒有交易機會。</p>
</div></template>
<script setup>
import {ref,computed,watch,onMounted,onUnmounted} from 'vue';
import {heatmapReview as state,researchFeatures,loadResearchFeatures,reviewDefaults,reviewTimeline,retainReview,releaseReview} from '../composables/useHeatmapReview';
retainReview();
const today=new Date().toLocaleDateString('en-CA',{timeZone:'Asia/Taipei'}),points=ref([]),index=ref(0),playing=ref(false),loading=ref(false),error=ref('');
let controller,timer,debounce,serial=0,disposed=false;
const stamp=computed(()=>state.cutoff ? new Date(state.cutoff).toLocaleTimeString('zh-TW',{timeZone:'Asia/Taipei',hour12:false}):'尚無時間點');
function select(i){index.value=i;clearTimeout(debounce);debounce=setTimeout(()=>{state.cutoff=points.value[i]?.cutoff || '';},250);}
function step(d){const i=index.value+d;if(i<0 || i>=points.value.length){playing.value=false;return;}select(i);}
async function load(){
  controller?.abort(); controller=new AbortController(); const n=++serial;
  playing.value=false; loading.value=true; error.value=''; points.value=[]; state.cutoff='';
  try {
    const v=await reviewTimeline(state.day,state.basis);
    if(n!==serial)return;
    points.value=v.items || [];
    // Open on the last regular-session frame. The full timeline remains
    // available for manually inspecting closing auction and post-close frames.
    const regular=points.value.findLastIndex(point=>new Date(point.as_of || point.cutoff)
      .toLocaleTimeString('en-GB',{timeZone:'Asia/Taipei',hour12:false})<'13:25:00');
    index.value=regular>=0 ? regular : Math.max(0,points.value.length-1);
    state.cutoff=points.value[index.value]?.cutoff || '';
  } catch(e) {
    if(n===serial && e.name!=='AbortError')error.value='歷史時間軸無法載入。';
  } finally {
    if(n===serial)loading.value=false;
  }
}
watch([()=>state.day,()=>state.basis,()=>state.mode],()=>{if(state.mode==='review' && state.day)load();else{playing.value=false;controller?.abort();serial++;loading.value=false;}});
onMounted(async()=>{timer=setInterval(()=>{if(playing.value)step(1);},1000);await loadResearchFeatures();if(disposed)return;if(!researchFeatures.review_ui){state.mode='live';return;}if(!state.initialized){try{const v=await reviewDefaults(today);if(disposed)return;state.initialized=true;if(v.default?.date){state.day=v.default.date;state.mode=v.default.mode;}}catch{if(!disposed)error.value='無法確認交易日，請手動選擇研究日期。';}}if(state.mode==='review' && state.day)load();});
onUnmounted(()=>{disposed=true;releaseReview();serial++;controller?.abort();clearInterval(timer);clearTimeout(debounce);});
</script>
<style scoped>.review-controls{padding:14px 18px;border-bottom:1px solid #2a3c50;background:#132135;color:#deebf5}.review-top,.review-play{display:flex;align-items:end;gap:10px;flex-wrap:wrap}.review-play{align-items:center;margin-top:12px}label{display:grid;gap:5px;font-size:12px}input,select,button{background:#1b2d44;color:#e2edf8;border:1px solid #486079;border-radius:8px;padding:7px;font:inherit}button{cursor:pointer}button:disabled{opacity:.45}input[type=range]{min-width:100px;flex:1;accent-color:#85d9d3}p{font-size:11px;color:#b0c4da;line-height:1.6;margin-bottom:0}time{font-variant-numeric:tabular-nums}input:focus-visible,select:focus-visible,button:focus-visible{outline:2px solid #85d9d3;outline-offset:2px}@media(max-width:600px){.review-top>label{flex:1;min-width:130px}.review-play time{width:100%}}</style>
