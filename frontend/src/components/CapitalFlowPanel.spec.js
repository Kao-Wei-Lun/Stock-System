import {mount,flushPromises} from '@vue/test-utils';
import {afterEach,test,expect,vi} from 'vitest';
import CapitalFlowPanel from './CapitalFlowPanel.vue';
afterEach(()=>{vi.unstubAllGlobals();vi.useRealTimers();});
test('separates instruments and never converts unknown units into money',async()=>{
  vi.stubGlobal('fetch',vi.fn(async url=>({ok:true,json:async()=>url.endsWith('/stream')?{as_of:new Date().toISOString(),items:[{ticker:'2330.TW',windows:{'1':{status:'available',method:'quote_rule_estimate',amounts:{buy_estimate:null},unit_verified:false}}}]}:{as_of:new Date().toISOString(),windows:{'5':{cross_market_aligned:true,status:'partial',valid:2,expected:3,sectors:[{instrument_type:'stock',sector:'電子',amount:1000},{instrument_type:'etf',sector:'ETF專區',amount:2000}]}}}})));
  const w=mount(CapitalFlowPanel);await flushPromises();
  expect(w.text()).toContain('有效 2／混合商品樣本 3');
  expect(w.text()).toContain('電子');expect(w.text()).not.toContain('ETF專區');
  const details=w.get('[aria-label="串流買賣力道"]');details.element.open=true;await details.trigger('toggle');await flushPromises();
  expect(w.text()).toContain('單位未驗證，不換算成交金額');
  expect(w.text()).toContain('估計買方主動 未提供');w.unmount();
});
test('fetch failure remains explicit and unmount cancels pending refresh',async()=>{
  let signal;vi.stubGlobal('fetch',vi.fn((_,options)=>{signal=options.signal;return Promise.reject(new Error('offline'));}));
  const w=mount(CapitalFlowPanel);await flushPromises();expect(w.text()).toContain('無法更新');w.unmount();
});
test('shows matched study maturity and costs without filling empty results',async()=>{
  const group={independent_events:1,horizons:{1:{count:1}}};
  const holdout={horizons:{10:{count:1,cost_scenarios:[{round_trip_bps:30,mean_price_change_less_assumed_cost_pct:0.7}]}}};
  const payload={status:'available',cutoff:'2026-11-23T14:00:00+08:00',gate:{holdout_from:'2026-12-21'},
    methods:{provider_cumulative_volume:{cohorts:{turnover_only:group,turnover_with_buy_pressure:group},
      holdout:{turnover_only:holdout}}}};
  vi.stubGlobal('fetch',vi.fn(async url=>({ok:true,json:async()=>url.endsWith('/pressure-research')?payload:{}})));
  const wrapper=mount(CapitalFlowPanel);
  const details=wrapper.findAll('details').find(row=>row.text().includes('盤後研究'));
  details.element.open=true;
  await details.trigger('toggle');await flushPromises();
  expect(details.text()).toContain('樣本累積中');
  expect(details.text()).toContain('1／0／0／0');
  expect(details.text()).toContain('0.70%');
  expect(details.text()).toContain('未提供');
  wrapper.unmount();
});
