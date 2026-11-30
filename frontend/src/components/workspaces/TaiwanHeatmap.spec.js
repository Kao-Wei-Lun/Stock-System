import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import TaiwanHeatmap from "./TaiwanHeatmap.vue";
import {heatmapReview} from '../../composables/useHeatmapReview';

vi.mock("vue-echarts", () => ({
  THEME_KEY: Symbol("THEME_KEY"),
  default: {
    name: "VChart",
    props: {
      option: {
        type: Object,
        required: true,
      },
      autoresize: {
        type: Boolean,
        default: false,
      },
    },
    template: "<div class='v-chart-stub'></div>",
  },
}));

function jsonResponse(payload, status = 200) {
  return Promise.resolve({
    ok: status >= 200 && status < 300,
    status,
    json: async () => payload,
  });
}

describe("TaiwanHeatmap", () => {
  beforeEach(() => {
    globalThis.fetch = vi.fn();
    Object.assign(heatmapReview,{mode:'live',day:'',cutoff:'',basis:'as_observed',initialized:false});
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  const rows = [
    {ticker:'2330.TW',name:'大型股',sector:'半導體',instrument_type:'stock',amount:1200000000,price:812,price_change_pct:4.12,
     same_time_history:{status:'available',sample_count:5,median_amount:1500000000,ratio:.8,excess_amount:-300000000}},
    {ticker:'8299.TWO',name:'異常股',sector:'半導體',instrument_type:'stock',amount:20000000,price:580,price_change_pct:-2.34,
     same_time_history:{status:'available',sample_count:8,median_amount:5000000,ratio:4,excess_amount:15000000}},
    {ticker:'1234.TW',name:'未分類股票',sector:'未分類',instrument_type:'stock',amount:5000000,price:10,
     same_time_history:{status:'insufficient_evidence',sample_count:2,ratio:null}},
    {ticker:'0050.TW',name:'ETF',sector:'未分類',instrument_type:'etf',amount:50000000,price:182},
    {ticker:'01001T.TW',name:'不動產',sector:'未分類',instrument_type:'reit',amount:5000000,price:10},
  ];
  function mockMarket(extra={}) {
    globalThis.fetch.mockImplementation(()=>jsonResponse({as_of:new Date().toISOString(),windows:{'5':{status:'partial',items:rows}},...extra}));
  }
  const selectMode=(wrapper,label)=>wrapper.get('[aria-label="顯示模式"]').findAll('button').find(b=>b.text().includes(label)).trigger('click');
  const selectPeriod=(wrapper,label)=>wrapper.get('[aria-label="成交額區間"]').findAll('button').find(b=>b.text()===label).trigger('click');
  it('shows archived fund turnover after auction even while the activity baseline is insufficient',async()=>{
    mockMarket({as_of:'2026-10-16T13:24:12+08:00',stale:true,heatmap_fallback:{reason:'closing_auction'}});
    const wrapper=mount(TaiwanHeatmap,{props:{mode:'indices'}});
    await flushPromises();
    expect(globalThis.fetch.mock.calls.some(([url])=>url.includes('heatmap_group=indices&heatmap_window=5'))).toBe(true);
    expect(wrapper.get('.update-warning').text()).toContain('收盤試撮');
    expect(wrapper.text()).toContain('歷史快照');
    expect(wrapper.findComponent({name:'VChart'}).exists()).toBe(true);
    wrapper.unmount();
  });
  it('explains sampling gaps separately from trial exclusions and baseline maturity',async()=>{
    mockMarket({windows:{'5':{status:'unavailable',reason_code:'snapshot_gap',items:[],market_windows:{TSE:{reason_counts:{snapshot_gap:10}}}}}});
    const wrapper=mount(TaiwanHeatmap);await flushPromises();
    expect(wrapper.get('.heatmap-empty').text()).toContain('區間中有缺少的觀察');
    mockMarket({windows:{'5':{status:'partial',items:rows,market_windows:{TSE:{reason_counts:{trial:2},actual_seconds:300}}}}});
    await wrapper.get('[aria-label="更新熱力圖"]').trigger('click');await flushPromises();
    expect(wrapper.get('.quality-details').text()).toContain('試撮資料（品質排除） 2 檔');
    expect(wrapper.get('.quality-details').text()).toContain('樣本不足 1 檔');
    wrapper.unmount();
  });

  it('polls a preparing reconstruction and stops polling after unmount',async()=>{
    vi.useFakeTimers();
    globalThis.fetch.mockImplementation(()=>jsonResponse({status:'preparing',reason:'reconstruction_preparing',windows:{},notice:'重建中'},202));
    const wrapper=mount(TaiwanHeatmap,{global:{stubs:{HeatmapReviewControls:true}}});await flushPromises();
    expect(wrapper.text()).toContain('正在整理原始快照');
    const calls=globalThis.fetch.mock.calls.length;
    await vi.advanceTimersByTimeAsync(5000);await flushPromises();
    expect(globalThis.fetch.mock.calls.length).toBeGreaterThan(calls);
    wrapper.unmount();const stopped=globalThis.fetch.mock.calls.length;
    await vi.advanceTimersByTimeAsync(5000);
    expect(globalThis.fetch.mock.calls.length).toBe(stopped);
  });
  it('shows source failure instead of warmup and retains an explicitly stale snapshot',async()=>{
    mockMarket();const wrapper=mount(TaiwanHeatmap);await flushPromises();
    mockMarket({source_errors:['TSE','OTC'],windows:{'5':{status:'unavailable',items:[]}}});
    await wrapper.get('[aria-label="更新熱力圖"]').trigger('click');await flushPromises();
    expect(wrapper.text()).toContain('上市、上櫃行情來源暫時不可用');
    expect(wrapper.get('.activity-ranking').text()).toContain('暫停');
    await selectMode(wrapper,'成交規模');
    expect(wrapper.findComponent({name:'VChart'}).exists()).toBe(true);
    wrapper.unmount();
    const empty=mount(TaiwanHeatmap);await flushPromises();
    expect(empty.get('.heatmap-empty').text()).toContain('上市、上櫃行情來源暫時不可用');
    expect(empty.text()).not.toContain('同時段基準累積中');empty.unmount();
  });
  it('defaults to relative activity and highlights an unusual smaller stock', async()=>{
    mockMarket();const wrapper=mount(TaiwanHeatmap);await flushPromises();
    const option=wrapper.findComponent({name:'VChart'}).props('option');
    const group=option.series[0].data.find(r=>r.name==='半導體');
    expect(group.children[0].value).toBe(.8);
    expect(group.children[1].value).toBe(4);
    expect(group.children[1].itemStyle.color).toBe('#a65bef');
    expect(wrapper.get('.activity-ranking').text()).toContain('異常股');
    expect(wrapper.get('.activity-ranking').text()).not.toContain('大型股');
    expect(option.tooltip.formatter({data:group.children[1]})).toContain('超額成交額');
    expect(option.series[0].data.find(r=>r.name==='未分類').children[0].activityLabel).toContain('2/5');
    await selectMode(wrapper,'成交規模');
    const size=wrapper.findComponent({name:'VChart'}).props('option').series[0].data[0].children;
    expect(size[0].value).toBe(1200000000);
    expect(size.map(r=>r.itemStyle.color)).toEqual(['#f23645','#22ab94']);
    wrapper.unmount();
  });
  it('shows unknown data distinctly and suppresses stale rankings',async()=>{
    mockMarket({stale:true});const wrapper=mount(TaiwanHeatmap);await flushPromises();
    expect(wrapper.get('.activity-ranking').text()).toContain('暫停');
    expect(wrapper.get('.heatmap-empty').text()).toContain('這是一份歷史快照');
    expect(wrapper.findComponent({name:'VChart'}).exists()).toBe(false);
    await wrapper.get('.primary-action').trigger('click');
    expect(wrapper.findComponent({name:'VChart'}).exists()).toBe(true);
    expect(wrapper.get('.status-badge').text()).toBe('歷史快照');
    wrapper.unmount();
  });
  it('shows rotation only for valid matched coverage and pressure only for supported stocks',async()=>{
    const stamp=new Date().toISOString();
    globalThis.fetch.mockImplementation(url=>jsonResponse(url.endsWith('/stream') ? {as_of:stamp,items:[{ticker:'8299.TWO',windows:{'5':{pressure:{status:'available',label:'買方主動偏高',basis:'來源內外盤量',imbalance_pct:50,end:stamp}}}}]} : {as_of:stamp,windows:{'5':{items:rows,sectors:[{sector:'半導體',instrument_type:'stock',matched_share_change_pp:2,matched_coverage_pct:95}]}}}));
    const wrapper=mount(TaiwanHeatmap);await flushPromises();
    await selectMode(wrapper,'產業輪動');
    let children=wrapper.findComponent({name:'VChart'}).props('option').series[0].data[0].children;
    expect(children[0].modeLabel).toBe('2.00 百分點');
    await selectMode(wrapper,'買賣力道');await flushPromises();
    children=wrapper.findComponent({name:'VChart'}).props('option').series[0].data[0].children;
    expect(children[0].modeLabel).toBe('買賣力道未知');
    expect(children[1].modeLabel).toContain('買方主動偏高');wrapper.unmount();
  });
  it('retains ticker selection and separates ETF from REIT',async()=>{
    mockMarket();const wrapper=mount(TaiwanHeatmap,{props:{mode:'indices'}});await flushPromises();
    await selectMode(wrapper,'成交規模');
    const chart=wrapper.findComponent({name:'VChart'});const groups=chart.props('option').series[0].data;
    expect(groups.map(r=>r.name)).toEqual(['ETF','REIT']);
    chart.vm.$emit('click',{data:groups[0],name:'ETF',treePathInfo:[{},{}]});await flushPromises();
    expect(wrapper.find('.heatmap-back-btn').exists()).toBe(true);
    chart.vm.$emit('click',{data:groups[0].children[0]});await flushPromises();
    expect(wrapper.emitted('select-ticker')[0][0].ticker).toBe('0050.TW');wrapper.unmount();
  });
  it('keeps daily turnover mode and resets its interval on returning to activity',async()=>{
    mockMarket();const wrapper=mount(TaiwanHeatmap);await flushPromises();
    await selectMode(wrapper,'成交規模');
    globalThis.fetch.mockImplementation(()=>jsonResponse({date:'2026-10-21',time:'100000',data:[{...rows[0],trade_value:100,change_pct:4}]}));
    await selectPeriod(wrapper,'當日');await flushPromises();
    expect(wrapper.findComponent({name:'VChart'}).props('option').series[0].data[0].children[0].value).toBe(100);
    expect(wrapper.get('.source-time').text()).toContain('2026/10/21');
    mockMarket();await selectMode(wrapper,'異常活躍度');await flushPromises();
    expect(wrapper.get('[aria-label="成交額區間"] [aria-pressed="true"]').text()).toBe('5 分鐘');wrapper.unmount();
  });

  it('distinguishes empty source, insufficient baseline and filtered-out rows',async()=>{
    mockMarket({windows:{'5':{status:'partial',items:[]}}});
    const wrapper=mount(TaiwanHeatmap);await flushPromises();
    expect(wrapper.get('.heatmap-empty').text()).toContain('目前沒有可呈現的區間資料');
    expect(wrapper.get('.status-badge').text()).not.toBe('更新失敗');
    mockMarket({windows:{'5':{status:'partial',items:[rows[2]]}}});
    await wrapper.get('.refresh-button').trigger('click');await flushPromises();
    expect(wrapper.get('.history-progress').text()).toContain('2 / 5');
    expect(wrapper.findComponent({name:'VChart'}).exists()).toBe(false);
    await wrapper.get('[aria-label="最低成交額"]').setValue(10000000);
    expect(wrapper.get('.heatmap-empty').text()).toContain('目前篩選沒有標的');
    await wrapper.get('.primary-action').trigger('click');
    expect(wrapper.findComponent({name:'VChart'}).exists()).toBe(true);
    wrapper.unmount();
  });

  it('keeps same-context data on refresh failure but clears it on failed interval switch',async()=>{
    mockMarket();const wrapper=mount(TaiwanHeatmap);await flushPromises();
    globalThis.fetch.mockRejectedValue(new Error('offline'));
    await wrapper.get('.refresh-button').trigger('click');await flushPromises();
    expect(wrapper.get('.update-warning').text()).toContain('來源不可用');
    expect(wrapper.findComponent({name:'VChart'}).exists()).toBe(false);
    await selectMode(wrapper,'成交規模');
    expect(wrapper.findComponent({name:'VChart'}).exists()).toBe(true);
    await selectPeriod(wrapper,'15 分鐘');await flushPromises();
    expect(wrapper.findComponent({name:'VChart'}).exists()).toBe(false);
    expect(wrapper.get('.heatmap-empty').text()).toContain('暫時無法更新行情');
    expect(wrapper.text()).not.toContain('異常股');
    mockMarket();await selectMode(wrapper,'買賣力道');await flushPromises();
    expect(wrapper.get('[aria-label="成交額區間"] [aria-pressed="true"]').text()).toBe('5 分鐘');
    expect(wrapper.get('[aria-label="成交額區間"]').text()).not.toContain('15 分鐘');
    wrapper.unmount();
  });
  it('uses the response clock for fresh pressure generated after the request',async()=>{
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-11-23T09:28:17+08:00'));
    globalThis.fetch.mockImplementation(url=>{
      if (!String(url).endsWith('/stream')) return jsonResponse({as_of:new Date().toISOString(),windows:{'5':{items:rows}}});
      vi.setSystemTime(Date.now()+50);
      const stamp=new Date().toISOString();
      return jsonResponse({as_of:stamp,items:[{ticker:'2330.TW',windows:{'5':{pressure:{status:'available',end:stamp,imbalance_pct:25,label:'買方主動偏高'}}}}]});
    });
    const wrapper=mount(TaiwanHeatmap);await flushPromises();
    await selectMode(wrapper,'買賣力道');await flushPromises();
    expect(wrapper.findComponent({name:'VChart'}).exists()).toBe(true);
    globalThis.fetch.mockRejectedValue(new Error('offline'));
    await vi.advanceTimersByTimeAsync(12000);
    expect(wrapper.findComponent({name:'VChart'}).exists()).toBe(false);
    wrapper.unmount();
  });
  it('uses historical cutoff freshness and never requests live side data during review',async()=>{
    const stamp='2026-10-20T09:21:00+08:00';
    globalThis.fetch.mockImplementation(url=>{
      if(String(url).includes('/pressure-review'))return jsonResponse({as_of:stamp,basis:'as_observed',items:[{
        ticker:'2330.TW',windows:{'5':{end:stamp,pressure:{status:'available',end:stamp,imbalance_pct:25,label:'買方主動偏高'}}}
      }]});
      return jsonResponse(String(url).includes('/calendar') ? {default:{date:'2026-10-20',mode:'review'}} : String(url).includes('/timeline') ? {items:[{cutoff:stamp}]} : {as_of:'2026-10-20T09:20:00+08:00',stale:true,review_valid:true,windows:{'5':{status:'available',items:rows}}});
    });
    const w=mount(TaiwanHeatmap);await flushPromises();await flushPromises();
    expect(w.get('.activity-ranking').text()).toContain('異常股');
    expect(globalThis.fetch.mock.calls.some(([url])=>String(url).includes('mode=review'))).toBe(true);
    await selectMode(w,'買賣力道');await flushPromises();
    expect(globalThis.fetch.mock.calls.some(([url])=>String(url).includes('/stream'))).toBe(false);
    expect(w.text()).toContain('當時封存的判讀');
    expect(w.text()).toContain('買方主動偏高 25.0%');
    w.unmount();
  });
  it('shows the tracked, observed, qualified and visible counts separately',async()=>{
    globalThis.fetch.mockImplementation(url=>{
      const stamp=new Date().toISOString();
      if (!String(url).endsWith('/stream')) return jsonResponse({as_of:stamp,windows:{'5':{items:rows}}});
      const pressure={status:'available',end:stamp,imbalance_pct:25,label:'買方主動偏高'};
      return jsonResponse({as_of:stamp,items:[
        {ticker:'2330.TW',windows:{'5':{end:stamp,pressure}}},
        {ticker:'1111.TW',windows:{'5':{end:stamp,pressure:{...pressure,imbalance_pct:-70,label:'賣方主動偏高'}}}},
        {ticker:'8299.TWO',last_market_observation_at:stamp,windows:{'5':{reason:'尚未累積完整觀察區間'}}},
        {ticker:'2222.TW',status:'awaiting_subscription'},
      ]});
    });
    const wrapper=mount(TaiwanHeatmap);await flushPromises();
    await selectMode(wrapper,'買賣力道');await flushPromises();
    const section=wrapper.get('[aria-label="買賣力道涵蓋與重點標的"]');
    expect(section.text()).toContain('追蹤 4 檔 · 已收行情 3 檔 · 區間可判讀 2 檔 · 通過畫面篩選 1 檔');
    expect(section.text()).toContain('尚未累積完整觀察區間');
    expect(section.text()).toContain('等待訂閱成交資料');
    expect(section.text()).toContain('未通過畫面篩選');
    expect(section.findAll('li')[0].text()).toContain('1111.TW');
    await section.get('select').setValue('buy');
    expect(section.findAll('li')[0].text()).toContain('2330.TW');
    wrapper.unmount();
  });
});
