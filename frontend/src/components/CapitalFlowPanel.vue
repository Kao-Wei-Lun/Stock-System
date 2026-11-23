<template>
  <section class="capital-flow" aria-label="成交活躍度與買賣力道">
    <h3>成交活躍度與買賣力道</h3>
    <p>成交額不是淨流入；盤中買賣力道無法識別法人身份。僅供觀察，不保證獲利。</p>
    <p v-if="errors.market" class="warning">{{ errors.market }}</p>
    <label>成交額區間 <select v-model="window"><option v-for="n in [1,5,15]" :key="n" :value="String(n)">{{ n }} 分鐘</option></select></label>
    <label>商品 <select v-model="kind"><option value="stock">普通股</option><option value="etf">ETF</option><option value="other">其他商品</option></select></label>
    <p>來源截止：上市 {{ time(market.source_cutoffs?.TSE) }}／上櫃 {{ time(market.source_cutoffs?.OTC) }}<br>
      {{ status(interval.status) }} · 有效 {{ interval.valid ?? '未知' }}／混合商品樣本 {{ interval.expected ?? '未知' }} 檔
      <strong v-if="market.stale || marketOld"> · 歷史快照，請勿當成即時資訊</strong></p>
    <p v-if="!interval.cross_market_aligned">兩市場時間尚未對齊，暫停跨市場產業比較。</p>
    <p v-for="(r,m) in interval.market_windows || {}" :key="m">{{ m==='TSE'?'上市':'上櫃' }}實際區間 {{ time(r.start) }} → {{ time(r.end) }}（{{ r.actual_seconds ?? '未知' }} 秒）</p>
    <p>本商品分區未分類成交額 {{ money(unknownAmount) }}；分類生效日期尚未驗證。</p>
    <details open><summary>異常活躍榜（至少五個可比歷史日）</summary>
      <p v-if="!abnormal.length">目前沒有符合歷史基準、成交額與流動性門檻的異常標的。</p>
      <p v-for="r in abnormal" :key="r.ticker">{{ r.ticker }} {{ r.name }} · {{ number(r.same_time_history.ratio) }} 倍 · 超額成交額 {{ money(r.same_time_history.excess_amount) }} · 同市場占比相對 {{ number(r.same_time_history.relative_market_ratio) }} 倍</p>
    </details>
    <details><summary>今日已確認的連續異常觀察（不代表目前仍有效）</summary>
      <p v-if="!market.abnormal_activity?.length">尚無三次不同來源快照連續符合的觀察。</p>
      <p v-for="r in market.abnormal_activity || []" :key="r.event_id">{{ r.ticker }} {{ r.name }} · 首見 {{ time(r.first_seen_at) }}／三次確認 {{ time(r.confirmed_at) }} · {{ r.label }}；僅列觀察名單。</p>
    </details>
    <div class="table-scroll"><table v-if="sectors.length"><thead><tr><th>產業</th><th>區間成交額</th><th>占比／變化</th><th>上漲成員</th><th>最大單股／前三大</th></tr></thead>
      <tbody><tr v-for="s in sectors" :key="s.instrument_type+s.sector"><td>{{ s.sector }}</td><td>{{ money(s.amount) }}</td><td>{{ pct(s.share_pct) }}／{{ number(s.share_change_pp) }} 百分點<br>可比交集 {{ number(s.matched_share_change_pp) }} 百分點（涵蓋 {{ pct(s.matched_coverage_pct) }}）</td><td>{{ s.rising_members }}／{{ s.members }}</td><td>{{ pct(s.top1_pct) }}／{{ pct(s.top3_pct) }}</td></tr></tbody></table></div>
    <details><summary>成交額領先標的與同時段歷史基準</summary><p v-for="r in leaders" :key="r.ticker">{{ r.ticker }} {{ r.name }} · {{ money(r.amount) }} · 同時段 {{ r.same_time_history?.sample_count ?? 0 }} 天；{{ r.same_time_history?.status === 'available' ? number(r.same_time_history.ratio)+' 倍' : '至少 5 天可比樣本才提供倍數' }}</p></details>
    <details aria-label="串流買賣力道" @toggle="toggleStream"><summary>重點股票串流買賣力道（展開後每 3 秒刷新）</summary>
      <p v-if="errors.stream" class="warning">{{ errors.stream }}</p>
      <p>來源狀態：{{ stream.health?.subscriptions?.ready ? '訂閱已就緒' : '等待或部分訂閱' }} · 排隊 {{ stream.queue_depth ?? 0 }} · 已知遺失 {{ stream.counters?.dropped ?? 0 }} · 封存遺失 {{ stream.counters?.archive_lost ?? 0 }}</p>
      <p v-if="!stream.items?.length">尚無可用串流名單，等待交易時段採樣。</p>
      <div class="stream-list"><article v-for="r in stream.items || []" :key="r.ticker"><strong>{{ r.ticker }} · {{ r.source_mode || '待確認' }}</strong>
        <p>收取 {{ time(r.received_at) }} · {{ r.unit_evidence ? '成交單位已對帳' : '單位未驗證，不換算成交金額' }}<br>來源均價 {{ number(r.average_price) }}</p>
        <p v-for="n in ['1','5']" :key="n">{{ n }} 分鐘：{{ status(r.windows?.[n]?.status) }}
          <template v-if="!streamOld && r.windows?.[n]?.status === 'available'">
            <template v-if="r.windows[n].method === 'provider_cumulative_volume'"> · 外盤占總量 {{ pct(r.windows[n].at_ask_pct) }} · 內盤 {{ number(r.windows[n].at_bid) }}／外盤 {{ number(r.windows[n].at_ask) }}／未分類 {{ number(r.windows[n].unclassified_volume) }}（{{ unit(r.windows[n].volume_unit) }}）</template>
            <template v-else> · 估計買方主動 {{ money(r.windows[n].amounts?.buy_estimate) }}／賣方主動 {{ money(r.windows[n].amounts?.sell_estimate) }}／未知 {{ money(r.windows[n].amounts?.unknown) }} · 側別金額差估計 {{ money(r.windows[n].estimated_net_amount) }}</template>
            · 分類覆蓋 {{ pct(r.windows[n].classified_pct) }}
          </template><template v-else> · {{ streamOld ? '畫面資料過期' : r.windows?.[n]?.reason || '等待完整區間' }}</template>
        </p>
        <p>五檔委託（未成交）：{{ r.books && !r.books.stale && !streamOld ? '不平衡 '+number(r.books.imbalance)+'／價差 '+number(r.books.spread) : '未取得或過期' }}</p>
      </article></div>
      <p v-if="stream.health?.archive_error" class="warning">封存失敗：{{ stream.health.archive_error }}。區間暫停判斷，請檢查容量與磁碟狀態。</p>
    </details>
    <details @toggle="loadPressureStudy">
      <summary>盤後研究 · 成交放大與持續買方力道</summary>
      <p v-if="studyError" role="status">{{ studyError }}</p>
      <p v-else-if="study.status!=='available'">{{ study.reason || '等待盤後研究摘要。' }}</p>
      <template v-else>
        <p>截止 {{ time(study.cutoff) }} · 留出期起日 {{ study.gate?.holdout_from || '待設定' }} · {{ study.gate?.sample_ready ? '達樣本門檻，待執行驗證' : '樣本累積中' }}</p>
        <div class="table-scroll"><table><thead><tr><th>側別算法</th><th>條件</th><th>同時段獨立觀察</th><th>1／3／5／10 日已成熟</th><th>留出期 10 日成熟</th><th>留出期 10 日平均（扣假設 30 基點）</th></tr></thead><tbody>
          <template v-for="(group,method) in study.methods" :key="method">
            <tr v-for="(row,name) in group.cohorts" :key="name"><td>{{ method==='provider_cumulative_volume' ? '來源內外盤量' : '逐筆主動成交額估計' }}</td>
              <td>{{ name==='turnover_only' ? '成交放大' : '成交放大及買方持續' }}</td><td>{{ row.independent_events }}</td>
              <td>{{ [1,3,5,10].map(n=>row.horizons?.[n]?.count ?? 0).join('／') }}</td>
              <td>{{ group.holdout?.[name]?.horizons?.[10]?.count ?? 0 }}</td>
              <td>{{ pct(group.holdout?.[name]?.horizons?.[10]?.cost_scenarios?.find(s=>s.round_trip_bps===30)?.mean_price_change_less_assumed_cost_pct) }}</td></tr>
          </template>
        </tbody></table></div>
        <p>{{ study.notice }}</p>
      </template>
    </details>
  </section>
</template>
<script setup>
import {computed,onMounted,onUnmounted,ref} from 'vue';
import {activityView} from '../utils/flowPresentation';
const market=ref({}),stream=ref({}),errors=ref({}),window=ref('5'),kind=ref('stock'),clock=ref(Date.now());
const study=ref({}),studyError=ref('');
const interval=computed(()=>market.value.windows?.[window.value] || {});
const matches=r=>kind.value==='other' ? !['stock','etf'].includes(r.instrument_type) : r.instrument_type===kind.value;
const sectors=computed(()=>(interval.value.sectors || []).filter(matches).slice(0,15));
const leaders=computed(()=>(interval.value.items || []).filter(matches).slice(0,10));
const abnormal=computed(()=>(interval.value.items || []).filter(r=>matches(r) && r.amount>=1000000 && activityView(r,market.value.stale || marketOld.value).known && r.same_time_history.ratio>=2).sort((a,b)=>b.same_time_history.ratio-a.same_time_history.ratio).slice(0,10));
const unknownAmount=computed(()=>interval.value.items ? interval.value.items.filter(r=>matches(r) && r.sector==='未分類').reduce((sum,r)=>sum+Number(r.amount || 0),0) : null);
const marketOld=computed(()=>!market.value.as_of || clock.value-Date.parse(market.value.as_of)>180000);
const streamOld=computed(()=>!stream.value.as_of || clock.value-Date.parse(stream.value.as_of)>10000);
const number=v=>v==null?'未提供':Number(v).toFixed(2);
const pct=v=>v==null?'未提供':number(v)+'%';
const money=v=>v==null?'未提供':Math.abs(v)>=1e8?number(v/1e8)+' 億元':Math.abs(v)>=1e4?number(v/1e4)+' 萬元':number(v)+' 元';
const time=v=>v?new Date(v).toLocaleTimeString('zh-TW',{timeZone:'Asia/Taipei',hour12:false}):'未取得';
const unit=v=>({share:'股',lot_1000:'千股單位'}[v] || '來源原單位，未驗證');
const status=v=>({available:'資料可用',partial:'部分可用',warming_up:'區間建立中',gap:'缺口，暫停判斷',inconsistent:'來源計數不一致',unavailable:'資料不足'}[v] || '等待資料');
let timer,opened=false,elapsed=0,alive=true;
const pending={};
async function load(target) {
  if(pending[target] || document.hidden || !alive)return;
  const c=new AbortController();pending[target]=c;
  const timeout=setTimeout(()=>c.abort(),10000);
  try {
    const response=await fetch(target==='market'?'/api/capital-flow':'/api/capital-flow/stream',{signal:c.signal});
    if(!response.ok)throw new Error('http');
    const value=await response.json();if(!alive)return;
    (target==='market'?market:stream).value=value;errors.value[target]='';
  }catch{if(alive)errors.value[target]='無法更新，保留前次資料並依時間標示過期。';}
  finally{clearTimeout(timeout);delete pending[target];}
}
function toggleStream(e){opened=e.target.open;if(opened)load('stream');}
async function loadPressureStudy(e){
  if(!e.target.open || pending.study)return;
  const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),8000);
  pending.study=controller;
  studyError.value='';
  try {
    const response=await fetch('/api/capital-flow/pressure-research',{signal:controller.signal});
    if(!response.ok)throw new Error('study');
    study.value=await response.json();
  }catch{if(alive)studyError.value='目前無法讀取盤後研究摘要。';}
  finally{clearTimeout(timeout);delete pending.study;}
}
onMounted(()=>{load('market');timer=setInterval(()=>{clock.value=Date.now();elapsed+=3;if(elapsed%60===0)load('market');if(opened)load('stream');},3000);});
onUnmounted(()=>{alive=false;clearInterval(timer);Object.values(pending).forEach(c=>c.abort());});
</script>
<style scoped>
.capital-flow{border:1px solid var(--border-color,#445);border-radius:8px;padding:14px;margin:16px 0}.capital-flow p{line-height:1.7;font-size:13px}label{display:inline-block;margin:0 16px 8px 0}select{margin-left:8px;background:var(--bg-color,#18202b);color:inherit}.table-scroll{overflow:auto;max-height:300px}.stream-list{max-height:420px;overflow:auto}table{width:100%;font-size:12px;white-space:nowrap}td,th{padding:8px;text-align:left;border-bottom:1px solid #445}article{border-top:1px solid #445;padding-top:12px}.warning{color:#e8b45c}summary{cursor:pointer;padding:8px 0}
</style>
