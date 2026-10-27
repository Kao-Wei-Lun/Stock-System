import {reactive} from 'vue';
import {secureFetch} from '../utils/lanAccess';
// Both heatmaps share the selected clock; chart metric/type remains independent.
export const heatmapReview=reactive({mode:'live',day:'',cutoff:'',basis:'as_observed',initialized:false});
export const researchFeatures=reactive({review_ui:true,observation_plans:true,execution_research:true});
let capabilities,calendarRequest;
let consumers=0;
const timelineCache=new Map();
export function retainReview(){consumers++;}
export function releaseReview(){if(--consumers<=0){consumers=0;capabilities=null;calendarRequest=null;timelineCache.clear();}}
export async function loadResearchFeatures(){
  if(!capabilities)capabilities=secureFetch('/api/research/capabilities').then(async r=>{if(r.ok)Object.assign(researchFeatures,(await r.json()).features || {});}).catch(()=>{});
  return capabilities;
}
export async function reviewDefaults(today){
  if(!calendarRequest)calendarRequest=secureFetch(`/api/capital-flow/calendar?start=${today}&end=${today}`).then(async r=>{if(!r.ok)throw Error();return r.json();}).catch(e=>{calendarRequest=null;throw e;});
  return calendarRequest;
}
export async function reviewTimeline(day,basis){
  const key=`${day}|${basis}`,cached=timelineCache.get(key);
  if(cached && Date.now()-cached.at<30000)return cached.promise;
  const query=new URLSearchParams({report_date:day,basis});
  const entry={at:Date.now(),promise:secureFetch(`/api/capital-flow/timeline?${query}`).then(async r=>{if(!r.ok)throw Error();return r.json();})};
  timelineCache.set(key,entry);
  while(timelineCache.size>5)timelineCache.delete(timelineCache.keys().next().value);
  try{return await entry.promise;}catch(e){if(timelineCache.get(key)===entry)timelineCache.delete(key);throw e;}
}
