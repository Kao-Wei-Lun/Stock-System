import {mount,flushPromises} from '@vue/test-utils';
import {afterEach,expect,test,vi} from 'vitest';
import PortfolioBudgetPanel from './PortfolioBudgetPanel.vue';
afterEach(()=>vi.unstubAllGlobals());
test('unknown capital stays unknown and form does not invent personal settings',async()=>{
  const fetcher=vi.fn().mockResolvedValue({ok:true,json:async()=>({status:'unavailable',reason:'尚未提供資金資料'})});
  vi.stubGlobal('fetch',fetcher);
  const wrapper=mount(PortfolioBudgetPanel);await flushPromises();
  expect(wrapper.text()).toContain('尚未提供資金資料');
  expect(wrapper.get('input[type=date]').element.value).toBe('');
  expect(wrapper.get('input[type=checkbox]').element.checked).toBe(false);
  expect(fetcher.mock.calls.every(([,options])=>options.method!=='PUT')).toBe(true);
  wrapper.unmount();
});
test('failed refresh clears previous allocation estimate',async()=>{
  vi.stubGlobal('fetch',vi.fn().mockResolvedValueOnce({ok:true,json:async()=>({status:'available',equity:100000,remaining_cash:50000,remaining_risk:1000,allocations:[{plan_id:'x',ticker:'2330.TW',quantity:10,reason:'條件'}]})}).mockRejectedValue(new Error('offline')));
  const wrapper=mount(PortfolioBudgetPanel);await flushPromises();
  expect(wrapper.text()).toContain('10 股條件預算');
  await wrapper.get('button').trigger('click');await flushPromises();
  expect(wrapper.text()).not.toContain('10 股條件預算');
  expect(wrapper.text()).toContain('請勿沿用先前額度');wrapper.unmount();
});
