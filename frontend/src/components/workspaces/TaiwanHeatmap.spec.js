import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import TaiwanHeatmap from "./TaiwanHeatmap.vue";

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
    await wrapper.get('[aria-label="顯示模式"]').setValue('size');
    const size=wrapper.findComponent({name:'VChart'}).props('option').series[0].data[0].children;
    expect(size[0].value).toBe(1200000000);
    expect(size.map(r=>r.itemStyle.color)).toEqual(['#f23645','#22ab94']);
    wrapper.unmount();
  });
  it('shows unknown data distinctly and suppresses stale rankings',async()=>{
    mockMarket({stale:true});const wrapper=mount(TaiwanHeatmap);await flushPromises();
    expect(wrapper.get('.activity-ranking').text()).toContain('目前沒有');
    expect(wrapper.findComponent({name:'VChart'}).props('option').series[0].data[0].children[0].activityLabel).toBe('歷史快照');
    wrapper.unmount();
  });
  it('shows rotation only for valid matched coverage and pressure only for supported stocks',async()=>{
    const stamp=new Date().toISOString();
    globalThis.fetch.mockImplementation(url=>jsonResponse(url.endsWith('/stream') ? {as_of:stamp,items:[{ticker:'8299.TWO',windows:{'5':{pressure:{status:'available',label:'買方主動偏高',basis:'來源內外盤量',imbalance_pct:50,end:stamp}}}}]} : {as_of:stamp,windows:{'5':{items:rows,sectors:[{sector:'半導體',instrument_type:'stock',matched_share_change_pp:2,matched_coverage_pct:95}]}}}));
    const wrapper=mount(TaiwanHeatmap);await flushPromises();
    await wrapper.get('[aria-label="顯示模式"]').setValue('rotation');
    let children=wrapper.findComponent({name:'VChart'}).props('option').series[0].data[0].children;
    expect(children[0].modeLabel).toBe('2.00 百分點');
    await wrapper.get('[aria-label="顯示模式"]').setValue('pressure');await flushPromises();
    children=wrapper.findComponent({name:'VChart'}).props('option').series[0].data[0].children;
    expect(children[0].modeLabel).toBe('買賣力道未知');
    expect(children[1].modeLabel).toContain('買方主動偏高');wrapper.unmount();
  });
  it('retains ticker selection and separates ETF from REIT',async()=>{
    mockMarket();const wrapper=mount(TaiwanHeatmap,{props:{mode:'indices'}});await flushPromises();
    const chart=wrapper.findComponent({name:'VChart'});const groups=chart.props('option').series[0].data;
    expect(groups.map(r=>r.name)).toEqual(['ETF','REIT']);
    chart.vm.$emit('click',{data:groups[0],name:'ETF',treePathInfo:[{},{}]});await flushPromises();
    expect(wrapper.find('.heatmap-back-btn').exists()).toBe(true);
    chart.vm.$emit('click',{data:groups[0].children[0]});await flushPromises();
    expect(wrapper.emitted('select-ticker')[0][0].ticker).toBe('0050.TW');wrapper.unmount();
  });
  it('keeps daily turnover mode and resets its interval on returning to activity',async()=>{
    mockMarket();const wrapper=mount(TaiwanHeatmap);await flushPromises();
    await wrapper.get('[aria-label="顯示模式"]').setValue('size');
    globalThis.fetch.mockImplementation(()=>jsonResponse({date:'2026-10-21',time:'100000',data:[{...rows[0],trade_value:100,change_pct:4}]}));
    await wrapper.get('[aria-label="成交額區間"]').setValue('day');await flushPromises();
    expect(wrapper.findComponent({name:'VChart'}).props('option').series[0].data[0].children[0].value).toBe(100);
    mockMarket();await wrapper.get('[aria-label="顯示模式"]').setValue('activity');await flushPromises();
    expect(wrapper.get('[aria-label="成交額區間"]').element.value).toBe('5');wrapper.unmount();
  });
});
