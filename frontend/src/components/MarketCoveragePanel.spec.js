import { mount, flushPromises } from '@vue/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';
import MarketCoveragePanel from './MarketCoveragePanel.vue';

const payload=()=>({runtime_version:'market-coverage-v1',as_of:new Date().toISOString(),session:'open',status:'partial',markets:[
  {market:'TSE',name:'上市',fresh:true,quote_source_at:new Date().toISOString(),expected_stocks:100,received_stocks:95,valid_quotes:90,quote_coverage_pct:90,dated_excluded_count:2,unregistered_stocks:1,windows:{
    '1':{expected_stocks:95,valid_stocks:94,coverage_pct:98.95,status:'partial',diagnostics_available:true,reasons:[]},
    '5':{expected_stocks:95,valid_stocks:80,coverage_pct:84.21,status:'partial',diagnostics_available:true,reasons:[{code:'trial',label:'區間含試撮資料',count:15}]},
  }},
],stream:{healthy:3,assigned:4,desired:5}});
const response=value=>({ok:true,json:async()=>structuredClone(value)});
afterEach(()=>{vi.useRealTimers();vi.unstubAllGlobals();});

describe('MarketCoveragePanel',()=>{
  it('explains the measured time difference without labeling it a connection outage', async () => {
    const value = payload();
    value.flow_source_errors = ['TSE'];
    value.flow_source_rejections = { TSE: {reason: 'future_snapshot', source_minus_local_seconds: 3.842} };
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response(value)));
    const wrapper = mount(MarketCoveragePanel);
    await flushPromises();
    expect(wrapper.text()).toContain('快照比主機快 3.84 秒');
    expect(wrapper.text()).toContain('Windows 自動校時');
    wrapper.unmount();
  });
  it('shows sampled delivery counts separately from snapshot freshness',async()=>{
    const value=payload();Object.assign(value.stream,{received:3,fresh_count:2,fresh:true,freshness_seconds:30});
    vi.stubGlobal('fetch',vi.fn().mockResolvedValue(response(value)));
    const w=mount(MarketCoveragePanel);await flushPromises();
    expect(w.text()).toContain('3 檔已收到本次訂閱訊息，2 檔在 30 秒內更新');
    w.unmount();
  });
  it('shows observation quality separately and explains collection failures',async()=>{
    const value=payload();value.runtime_version='market-coverage-v2';
    Object.assign(value.markets[0],{received_coverage_pct:95,observation_coverage_pct:94,
      observation_counts:{recent_quote:90,older_quote:3,zero_volume:1},observation_exclusions:{trial:1}});
    value.source_errors=[{component:'OTC',error_type:'TimeoutError'}];
    value.flow_source_errors=['OTC'];
    vi.stubGlobal('fetch',vi.fn().mockResolvedValue(response(value)));
    const w=mount(MarketCoveragePanel);await flushPromises();
    expect(w.get('.observation-breakdown').text()).toContain('較舊報價 3');
    expect(w.get('.observation-breakdown').text()).toContain('零成交 1');
    expect(w.findAll('.coverage-ratio').map(r=>r.text())).toEqual([
      '名冊資料取得率95.0%','可觀測報價率 含較舊報價與零成交94.0%','近期報價有效率 原報價涵蓋率90.0%']);
    expect(w.get('[role="status"]').text()).toContain('上櫃：取得資料逾時');
    expect(w.text()).toContain('不會提升交易訊號資格');w.unmount();
  });
  it('separates roster and interval denominators and explains exclusions',async()=>{
    vi.stubGlobal('fetch',vi.fn().mockResolvedValue(response(payload())));
    const w=mount(MarketCoveragePanel);await flushPromises();
    expect(w.get('.coverage-counts').text()).toContain('名冊應取得100');
    expect(w.get('.interval-coverage').text()).toContain('80 / 95');
    expect(w.text()).toContain('區間含試撮資料');
    expect(w.text()).toContain('並非全市場逐筆資料');
    expect(w.text()).toContain('不能用舊有效率推算');
    await w.get('[aria-label="涵蓋率區間"]').findAll('button')[0].trigger('click');
    expect(w.get('.interval-coverage').text()).toContain('94 / 95');w.unmount();
  });
  it('identifies old backend instead of rendering fabricated coverage',async()=>{
    vi.stubGlobal('fetch',vi.fn().mockResolvedValue({ok:false,status:404}));
    const w=mount(MarketCoveragePanel);await flushPromises();
    expect(w.get('[role="alert"]').text()).toContain('新版後端尚未啟用');
    expect(w.find('.coverage-markets').exists()).toBe(false);w.unmount();
  });
  it('keeps unknown counts unknown and preserves dated data on failed refresh',async()=>{
    const value=payload();value.markets[0].expected_stocks=null;value.markets[0].windows['5']={};
    const fetch=vi.fn().mockResolvedValue(response(value));vi.stubGlobal('fetch',fetch);
    const w=mount(MarketCoveragePanel);await flushPromises();
    expect(w.get('.coverage-counts').text()).toContain('名冊應取得—');
    expect(w.get('.interval-coverage').text()).toContain('未知');
    fetch.mockRejectedValue(new Error('offline'));
    await w.get('[aria-label="更新市場涵蓋率"]').trigger('click');await flushPromises();
    expect(w.get('.state').text()).toBe('無法更新');
    expect(w.get('.coverage-counts').text()).toContain('已取得報價95');w.unmount();
  });
  it('ages a visible snapshot and distinguishes outside-session history',async()=>{
    vi.useFakeTimers();const value=payload();vi.stubGlobal('fetch',vi.fn().mockResolvedValue(response(value)));
    const w=mount(MarketCoveragePanel);await flushPromises();
    await vi.advanceTimersByTimeAsync(185000);
    expect(w.get('.state').text()).toBe('資料過期');
    value.session='outside_session';
    await w.get('[aria-label="更新市場涵蓋率"]').trigger('click');await flushPromises();
    expect(w.get('.state').text()).toBe('歷史採樣');w.unmount();
  });
});
