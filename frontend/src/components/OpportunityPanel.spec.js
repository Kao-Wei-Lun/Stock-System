import { mount, flushPromises } from '@vue/test-utils';
import { afterEach, expect, test, vi } from 'vitest';
import OpportunityPanel from './OpportunityPanel.vue';

afterEach(() => vi.unstubAllGlobals());
test('displays observation limits and persisted event state', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ items: [{ plan_id: 'a', ticker: '2330.TW', status_label: '條件已觸發', entry_trigger: 100, max_entry_price: 101, stop_price: 95, quality: 'gap', reasons: ['缺棒'] }], events: [] }) }));
  const wrapper = mount(OpportunityPanel);
  await flushPromises();
  expect(wrapper.text()).toContain('價格觸發不是成交');
  expect(wrapper.text()).toContain('2330.TW');
  expect(wrapper.text()).toContain('缺棒，停止判定');
  expect(wrapper.text()).toContain('101.00');
  wrapper.unmount();
});
test('does not present fetch failure as no opportunities', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')));
  const wrapper = mount(OpportunityPanel);
  await flushPromises();
  expect(wrapper.get('[role="alert"]').text()).toContain('無法更新');
  wrapper.unmount();
});
