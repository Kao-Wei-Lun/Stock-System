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
  expect(wrapper.text()).toContain('舊快照未提供');
  wrapper.unmount();
});
test('shows volume evidence and explicitly limited breadth', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({
    watchlist_breadth: { valid_count: 1, total_count: 2, up: 1, down: 0, unchanged: 0, unavailable: 1,
      sectors: [{ sector: '電子', up: 1, down: 0, unchanged: 0, unavailable: 1 }] },
    items: [{ plan_id: 'a', ticker: '2330.TW', same_time_volume: { status: 'available', ratio: 2,
      sample_count: 3, sample_dates: ['2026-10-01', '2026-10-02', '2026-10-05'],
      excluded_dates: [{date: '2026-10-06', reason: '缺棒'}] } }]
  }) }));
  const wrapper = mount(OpportunityPanel);
  await flushPromises();
  expect(wrapper.text()).toContain('2.00 倍');
  expect(wrapper.text()).toContain('3 天完整歷史');
  expect(wrapper.text()).toContain('非全市場');
  expect(wrapper.text()).toContain('可用 1／2 檔');
  expect(wrapper.text()).toContain('2026-10-06：缺棒');
  wrapper.unmount();
});
test('does not present fetch failure as no opportunities', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')));
  const wrapper = mount(OpportunityPanel);
  await flushPromises();
  expect(wrapper.get('[role="alert"]').text()).toContain('無法更新');
  expect(wrapper.text()).not.toContain('尚無可追蹤計畫');
  wrapper.unmount();
});
test('shows closed-session notice even with historical items', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({
    market_session: { status: 'closed' }, notice: '股票市場休市；舊紀錄僅供查閱。',
    items: [{plan_id:'old', ticker:'2330.TW', actionable_observation:false}]
  }) }));
  const wrapper = mount(OpportunityPanel);
  await flushPromises();
  expect(wrapper.get('[role="status"]').text()).toContain('股票市場休市');
  expect(wrapper.text()).toContain('2330.TW');
  wrapper.unmount();
});
