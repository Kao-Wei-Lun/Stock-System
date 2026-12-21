<template>
  <section class="coverage-panel" aria-label="市場資料涵蓋率" :aria-busy="loading">
    <header>
      <div><span class="eyebrow">MARKET DATA COVERAGE</span><h2>市場資料涵蓋率</h2><p>先確認看到了多少資料，再判讀市場熱度。</p></div>
      <div class="coverage-actions"><span class="state" :class="tone">{{ stateLabel }}</span><button :disabled="loading" aria-label="更新市場涵蓋率" @click="load">{{ loading ? '更新中' : '重新整理' }}</button></div>
    </header>
    <div v-if="error" class="coverage-alert" role="alert"><strong>{{ error.title }}</strong><p>{{ error.message }}</p></div>
    <div v-if="!data.as_of && !error" class="coverage-wait" role="status">{{ loading ? '正在確認市場資料…' : '新版後端已啟用，等待交易時段的第一份涵蓋率樣本。' }}</div>
    <template v-if="data.as_of">
      <div class="coverage-toolbar"><span>採樣 {{ stamp(data.as_of) }}<small v-if="historical"> · 非盤中，以下為歷史採樣</small><small v-else-if="old"> · 資料已過期</small></span><div role="group" aria-label="涵蓋率區間"><button v-for="n in ['1','5','15']" :key="n" :aria-pressed="window===n" @click="window=n">{{ n }} 分鐘</button></div></div>
      <div class="coverage-markets">
        <article v-for="market in data.markets || []" :key="market.market" :aria-label="market.name+'資料涵蓋率'">
          <div class="market-title"><h3>{{ market.name }} <small>{{ market.market }}</small></h3><span :class="{'muted':!market.fresh || old || historical}">{{ market.fresh && !old && !historical ? '來源新鮮' : '歷史／待更新' }}</span></div>
          <p class="source-clock">報價來源 {{ stamp(market.quote_source_at) }}</p>
          <div class="coverage-counts">
            <div><span>名冊應取得</span><strong>{{ count(market.expected_stocks) }}</strong></div>
            <div><span>已取得報價</span><strong>{{ count(market.received_stocks) }}</strong></div>
            <div><span>近期報價有效</span><strong>{{ count(market.valid_quotes) }}</strong></div>
          </div>
          <div class="coverage-ratio"><span>名冊資料取得率</span><strong>{{ percent(market.received_coverage_pct) }}</strong></div>
          <div class="coverage-bar" aria-hidden="true"><i :style="{width:bar(market.received_coverage_pct)}" :class="{historical:historical || old || !market.fresh}"></i></div>
          <div class="coverage-ratio"><span>可觀測報價率 <small>含較舊報價與零成交</small></span><strong>{{ percent(market.observation_coverage_pct) }}</strong></div>
          <div class="coverage-bar" aria-hidden="true"><i :style="{width:bar(market.observation_coverage_pct)}" :class="{historical:historical || old || !market.fresh}"></i></div>
          <div v-if="market.observation_coverage_pct != null" class="observation-breakdown">
            <span>近期報價 <b>{{ count(market.observation_counts?.recent_quote ?? 0) }}</b></span>
            <span>較舊報價 <b>{{ count(market.observation_counts?.older_quote ?? 0) }}</b></span>
            <span>零成交 <b>{{ count(market.observation_counts?.zero_volume ?? 0) }}</b></span>
          </div>
          <p v-else class="coverage-note">此份資料未提供新版可觀測指標，不能用舊有效率推算。</p>
          <div class="coverage-ratio"><span>近期報價有效率 <small>原報價涵蓋率</small></span><strong>{{ percent(market.quote_coverage_pct) }}</strong></div>
          <div class="coverage-bar" aria-hidden="true"><i :style="{width:bar(market.quote_coverage_pct)}" :class="{historical:historical || old || !market.fresh}"></i></div>
          <p class="coverage-note">收到資料不等於報價即時。可觀測率要求市場快照新鮮；較舊報價與零成交不會提升交易訊號資格。</p>
          <div class="interval-coverage"><span>{{ window }} 分鐘普通股成交額</span><strong>{{ count(interval(market).valid_stocks) }} <small>/ {{ count(interval(market).expected_stocks) }} 檔</small></strong><span>{{ percent(interval(market).coverage_pct) }} <small>· {{ intervalStatus(interval(market).status) }}</small></span></div>
          <p class="source-clock">區間 {{ clockTime(interval(market).start) }} → {{ clockTime(interval(market).end) }}</p>
          <details>
            <summary>查看分母與缺漏原因</summary>
            <p>名冊普通股與快照普通股範圍可能不同，兩者不共用分母。</p>
            <p>當日確認排除 {{ count(market.dated_excluded_count) }} 檔；來源有但名冊未收錄的普通股 {{ count(market.unregistered_stocks) }} 檔。</p>
            <p>本區間混合商品有效 {{ count(interval(market).valid_mixed) }} / {{ count(interval(market).expected_mixed) }} 筆（含 ETF、指數等）。</p>
            <h4>區間排除原因 · 混合商品</h4>
            <p v-if="!interval(market).diagnostics_available">此份封存缺少分商品診斷；不能推定普通股完整率。</p>
            <p v-else-if="!interval(market).reasons?.length">沒有已記錄的排除；不代表來源涵蓋官方所有商品。</p>
            <ul v-else><li v-for="reason in interval(market).reasons" :key="reason.code">{{ reason.label }} <b>{{ count(reason.count) }}</b></li></ul>
            <h4>名冊報價檢查</h4><ul v-if="market.quote_exclusions?.length"><li v-for="reason in market.quote_exclusions" :key="reason.code">{{ reason.reason }} <b>{{ count(reason.count) }}</b></li></ul><p v-else>無已記錄的無效報價原因。</p>
            <h4>可觀測資料排除原因</h4>
            <p v-if="market.observation_coverage_pct == null">舊資料未提供。</p>
            <ul v-else-if="Object.keys(market.observation_exclusions || {}).length"><li v-for="(n,code) in market.observation_exclusions" :key="code">{{ reasonLabel(code) }} <b>{{ count(n) }}</b></li></ul>
            <p v-else>無已記錄的可觀測資料排除。</p>
            <h4>逐檔待確認 · {{ count(market.diagnostic_count) }} 檔</h4>
            <p v-if="!market.diagnostics?.length">此份採樣未提供逐檔明細。</p>
            <div v-else class="issue-list"><p v-for="row in market.diagnostics" :key="row.ticker"><strong>{{ row.name }} {{ row.ticker }}</strong><br>{{ reasonLabel(row.reason || row.strict_reason) }}<span v-if="row.invalid_fields?.length"> · {{ row.invalid_fields.map(fieldLabel).join('、') }}待確認</span><span v-if="row.zero_volume_reported"> · 來源回報零成交，非停牌證據</span></p></div>
            <p v-if="market.diagnostic_count > 200">顯示前 200 檔，統計仍包含全部標的。</p>
            <p v-if="market.dated_exclusions?.length">已確認排除：{{ market.dated_exclusions.map(r=>r.ticker).join('、') }}。依當日交易狀態證據，不依缺報價推定。</p>
            <p>請求 {{ clockTime(data.collection?.requested_at) }} · 接收 {{ clockTime(data.collection?.received_at?.[market.market]) }}</p>
            <p>取得及封存前處理耗時 {{ data.collection?.duration_seconds == null ? '未知' : data.collection.duration_seconds + ' 秒' }}</p>
          </details>
        </article>
      </div>
      <div v-if="data.source_errors?.length || data.flow_source_errors?.length" class="coverage-alert" role="status">
        <strong>本次採樣有異常</strong>
        <p v-for="(failure,index) in data.source_errors || []" :key="index">{{ componentLabel(failure.component) }}：{{ errorLabel(failure.error_type) }}</p>
        <p v-for="market in data.flow_source_errors || []" :key="market">{{ componentLabel(market) }}：{{ rejectionLabel(data.flow_source_rejections?.[market]) }}</p>
      </div>
      <div class="stream-coverage"><div><strong>重點股票串流</strong><p>候選最多 20 檔，含暫留追蹤最多 30 檔；並非全市場逐筆資料。</p></div><div><span>採樣時訂閱</span><strong>{{ count(data.stream?.healthy) }}<small> 健康 / {{ count(data.stream?.assigned) }} 已分配 / {{ count(data.stream?.desired) }} 需求</small></strong></div></div>
      <p class="coverage-note">訂閱確認不等於實際收到資料：{{ count(data.stream?.received) }} 檔已收到本次訂閱訊息，{{ count(data.stream?.fresh_count) }} 檔在 {{ data.stream?.freshness_seconds ?? '—' }} 秒內更新。疏量成交可能暫無新訊息；收到訊息也不代表買賣側別完整。</p>
    </template>
    <footer>涵蓋範圍：上市／上櫃。普通股分母依有效名冊及當日排除，非官方全市場完整率。成交額不是淨流入；僅供觀察。</footer>
  </section>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { secureFetch } from '../utils/lanAccess';
const data=ref({}),error=ref(null),loading=ref(false),window=ref('5'),now=ref(Date.now());
function rejectionLabel(details) {
  if (details?.reason === 'future_snapshot' && Number.isFinite(details.source_minus_local_seconds)) {
    return `快照比主機快 ${details.source_minus_local_seconds.toFixed(2)} 秒，請核對 Windows 自動校時與行情時間。`;
  }
  return ({
    missing_snapshot: '尚未取得市場快照。',
    wrong_market: '快照與請求的市場不符。',
    wrong_session_date: '快照日期與交易日不符。',
    invalid_timestamp: '來源時間無法辨識。',
    outside_session: '來源時間超出採樣時段。',
    expired_snapshot: '快照已超過三分鐘。',
    invalid_rows: '快照缺少報價清單。',
    invalid_frame: '快照欄位或封存格式異常。',
  })[details?.reason] || '區間來源未通過時間或格式檢查。';
}
const old=computed(()=>!data.value.as_of || !Number.isFinite(Date.parse(data.value.as_of)) || now.value-Date.parse(data.value.as_of)>180000 || Date.parse(data.value.as_of)>now.value || data.value.stale);
const historical=computed(()=>['closed','outside_session'].includes(data.value.session));
const stateLabel=computed(()=>error.value ? '無法更新' : !data.value.as_of ? '等待採樣' : historical.value ? '歷史採樣' : old.value ? '資料過期' : ({available:'資料可用',partial:'部分可用',stale:'來源待更新',waiting:'等待採樣',historical:'交易時段未確認'})[data.value.status] || '等待確認');
const tone=computed(()=>error.value ? 'danger' : historical.value ? 'neutral' : !old.value && data.value.status==='available' ? 'good' : 'warning');
const interval=market=>market.windows?.[window.value] || {};
const count=value=>value==null?'—':Number(value).toLocaleString('zh-TW');
const percent=value=>value==null?'未知':Number(value).toFixed(1)+'%';
const bar=value=>value==null?'0%':Math.max(0,Math.min(100,Number(value)))+'%';
const stamp=value=>value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString('zh-TW',{timeZone:'Asia/Taipei',hour12:false}) : '未提供';
const clockTime=value=>value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleTimeString('zh-TW',{timeZone:'Asia/Taipei',hour12:false}) : '未知';
const intervalStatus=value=>({available:'區間完整',partial:'部分可用',gap:'區間缺口',warming_up:'區間建立中',unavailable:'尚無資料'})[value] || '未知';
const reasonLabel=code=>({snapshot_stale:'市場快照過期或時間無效',trial:'試撮資料',invalid_quote:'報價欄位無效',zero_trade_reported:'來源回報零成交且無成交價',invalid_timestamp:'個股時間無效',quote_session:'個股資料非當日交易時段',future_quote:'個股時間在未來',missing_quote:'缺少標的資料',duplicate_conflict:'重複報價衝突',universe_stale:'名冊日期未驗證',universe_conflict:'名冊紀錄衝突',market_closed:'非已確認交易時段',universe_unavailable:'尚無有效名冊',source_unavailable:'行情來源不可用',snapshot_market:'行情市場不符',snapshot_date:'行情快照非當日'})[code] || '其他資料檢查未通過';
const componentLabel=code=>({TSE:'上市',OTC:'上櫃',universe:'股票名冊',dated_eligibility:'當日交易狀態',provider:'行情連線'})[code] || '資料來源';
const fieldLabel=code=>({price:'價格',volume:'成交量',change_pct:'漲跌幅'})[code] || code;
const errorLabel=code=>({TimeoutError:'取得資料逾時',NotConfigured:'尚未設定',ConnectionError:'連線失敗'})[code] || '取得或檢查資料失敗';
let controller,timer,clockTimer,alive=true;
async function load(){
  if(loading.value || document.hidden || !alive)return;
  loading.value=true;controller=new AbortController();const timeout=setTimeout(()=>controller?.abort(),10000);
  try{
    const response=await secureFetch('/api/market-coverage',{signal:controller.signal});
    if(response.status===404){error.value={title:'新版後端尚未啟用',message:'請完成後端重啟；目前無法取得涵蓋率，不代表資料完整。'};return;}
    if(!response.ok)throw Error('http');
    const value=await response.json();
    if(!['market-coverage-v1','market-coverage-v2'].includes(value.runtime_version) || !Array.isArray(value.markets))throw Error('schema');
    if(alive){data.value=value;error.value=null;now.value=Date.now();}
  }catch{if(alive)error.value={title:'市場資料涵蓋率暫時無法更新',message:'保留前次採樣與原始時間，請稍後重新整理。'};}
  finally{clearTimeout(timeout);if(alive)loading.value=false;}
}
onMounted(()=>{load();timer=setInterval(load,60000);clockTimer=setInterval(()=>now.value=Date.now(),5000);});
onUnmounted(()=>{alive=false;clearInterval(timer);clearInterval(clockTimer);controller?.abort();});
</script>

<style scoped>
.issue-list{max-height:240px;overflow:auto;padding:0 10px;border-left:2px solid #916d41}.issue-list strong{color:#cbdbeb}.issue-list p{border-bottom:1px solid #2a3b4d;padding-bottom:9px}
.coverage-note{color:#a4b5ca;font-size:11px;line-height:1.8;margin:10px 0 16px}.coverage-ratio small{font-size:10px;color:#8fa4bd;margin-left:6px}.observation-breakdown{display:flex;flex-wrap:wrap;gap:8px;margin:-6px 0 18px}.observation-breakdown span{padding:5px 8px;border:1px solid #314154;border-radius:6px;color:#9db2c7;font-size:11px}.observation-breakdown b{color:#c9dce9;margin-left:5px}
.coverage-panel{margin-top:18px;padding:22px;border:1px solid #26364a;border-radius:18px;background:linear-gradient(120deg,#111c2a,#0b121c);color:#dbe7f5;font-family:"Segoe UI","Microsoft JhengHei",sans-serif}
header,.coverage-actions,.coverage-toolbar,.market-title,.coverage-ratio,.interval-coverage,.stream-coverage{display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap}
.eyebrow{font-size:10px;letter-spacing:2px;color:#86acae}h2{font-size:20px;margin:6px 0}header p{font-size:12px;color:#97a9c0;margin:0}button{font:inherit;cursor:pointer;background:#18283a;color:#b8d6e4;border:1px solid #36516b;border-radius:8px;padding:8px 12px;font-size:12px}button:disabled{opacity:.6;cursor:wait}button:focus-visible,summary:focus-visible{outline:2px solid #8ce4d7;outline-offset:3px}.state{padding:6px 9px;border-radius:6px;font-size:11px}.good{background:#173d3d;color:#97e4d7}.warning{background:#3c3020;color:#e7c08a}.danger{background:#482834;color:#f4b0bf}.neutral{background:#283448;color:#b6c5da}
.coverage-toolbar{margin:20px 0 14px;color:#9cafc5;font-size:12px}.coverage-toolbar>div{display:flex;gap:4px;background:#09121d;padding:3px;border-radius:9px}.coverage-toolbar button{border:0;background:transparent;padding:7px 12px}.coverage-toolbar button[aria-pressed=true]{color:#b5f2e8;background:#25434b}.coverage-toolbar small{color:#dfb982}
.coverage-markets{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}.coverage-markets article{padding:18px;border:1px solid #2a3c51;border-radius:12px;background:#101c2b}.market-title h3{font-size:17px;margin:0}.market-title h3 small{font-size:10px;font-weight:400;color:#8a9db7;margin-left:6px}.market-title>span{font-size:11px;color:#91d9d2}.market-title>span.muted{color:#b8a17f}.source-clock{font-size:11px;color:#8297b3;margin:8px 0 15px;font-variant-numeric:tabular-nums}
.coverage-counts{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));margin:14px 0 18px}.coverage-counts>div+div{border-left:1px solid #2a3a4c;padding-left:16px}.coverage-counts span{font-size:11px;color:#9baec5;display:block}.coverage-counts strong{font-size:27px;font-weight:600;display:block;margin-top:6px;font-variant-numeric:tabular-nums}.coverage-ratio{font-size:12px;color:#aabdd2}.coverage-ratio strong{color:#d6e5f3}.coverage-bar{height:5px;background:#263449;border-radius:3px;margin:9px 0 18px;overflow:hidden}.coverage-bar i{display:block;height:100%;background:#79c9c2}.coverage-bar i.historical{background:#7d879b}
.interval-coverage{font-size:12px;padding-top:14px;border-top:1px solid #2a3a4c}.interval-coverage>strong{font-size:19px;color:#b6a4ee;font-variant-numeric:tabular-nums}.interval-coverage small{font-size:11px;font-weight:400;color:#9bacc4}.interval-coverage>span:last-child{color:#c4b6ed}.coverage-markets details{font-size:12px;color:#9eafc6;line-height:1.7}.coverage-markets summary{cursor:pointer;color:#a5cad5;font-size:11px}.coverage-markets h4{font-size:12px;margin:12px 0 5px;color:#c0d0e4}.coverage-markets ul{padding:0;list-style:none}.coverage-markets li{display:flex;justify-content:space-between;gap:10px}.coverage-markets li b{color:#e3be8d}.coverage-markets details p{margin:8px 0}
.stream-coverage{margin-top:14px;padding:14px 16px;border:1px dashed #34465e;border-radius:9px}.stream-coverage strong{font-size:13px}.stream-coverage p{font-size:11px;color:#8eabc1;margin:5px 0 0}.stream-coverage>div:last-child>span{display:block;font-size:10px;color:#8ea1ba;margin-bottom:5px}.stream-coverage small{font-size:11px;font-weight:400;color:#9baec5}.coverage-panel footer{font-size:11px;line-height:1.8;color:#8c9fb8;margin-top:15px}.coverage-alert{background:#332b24;border:1px solid #6c5036;color:#e9c198;border-radius:10px;padding:16px;margin-top:18px;font-size:13px}.coverage-alert p{font-size:12px;margin:8px 0 0;line-height:1.8}.coverage-wait{padding:30px 12px;color:#9cbbcb;font-size:13px;text-align:center}
@media(max-width:760px){.coverage-panel{padding:16px}.coverage-markets{grid-template-columns:1fr}.coverage-actions{gap:8px}.coverage-counts strong{font-size:24px}.coverage-markets article{padding:14px}.coverage-counts>div+div{padding-left:10px}.coverage-toolbar{gap:12px}.stream-coverage{padding:12px}}
</style>
