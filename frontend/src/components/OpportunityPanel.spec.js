import { mount, flushPromises } from '@vue/test-utils';
import { afterEach, expect, test, vi } from 'vitest';
import OpportunityPanel from './OpportunityPanel.vue';

afterEach(() => vi.unstubAllGlobals());
test('shows pipeline freshness and queued discovery reason', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ok:true, json:async () => ({
    pipeline:{evaluation:{duration_seconds:1.2,current_count:1,tracked_stocks:2}},
    queue:[{plan_id:'q',ticker:'2330.TW',reason:'同股去重或本輪額度已滿',created_at:'2026-10-16T09:30:00+08:00'}],items:[]
  })}));
  const wrapper=mount(OpportunityPanel); await flushPromises();
  expect(wrapper.text()).toContain('確認耗時 1.2 秒');
  expect(wrapper.text()).toContain('同股去重或本輪額度已滿');
  wrapper.unmount();
});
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

test('opens the previous session as an archive and can return to today', async () => {
  const fetch = vi.fn(async path => ({ ok: true, json: async () => path.includes('report_date=')
    ? { display_state: 'historical', date: '2026-11-20', items: [] }
    : { display_state: 'preopen', previous_session: { date: '2026-11-20', plan_count: 2, discovery_count: 10 }, items: [] } }));
  vi.stubGlobal('fetch', fetch);
  const wrapper = mount(OpportunityPanel);
  await flushPromises();
  expect(wrapper.text()).toContain('今日尚未開盤');
  await wrapper.findAll('button').find(button => button.text() === '查閱上一交易日').trigger('click');
  await flushPromises();
  expect(fetch).toHaveBeenCalledWith('/api/opportunities?report_date=2026-11-20', expect.anything());
  expect(wrapper.text()).toContain('正在查閱 2026-11-20 的歷史紀錄');
  await wrapper.findAll('button').find(button => button.text() === '回到今日').trigger('click');
  await flushPromises();
  expect(wrapper.text()).toContain('今日尚未開盤');
  wrapper.unmount();
});

test('shows partial market coverage and unknown ratios without claiming full market', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({
    market_breadth: { status: 'partial', as_of: '2026-01-01T10:00:00+08:00', data_cutoff: '2026-01-01T10:00:00+08:00',
      markets: [
        { market: 'TSE', status: 'available', valid_count: 2, universe_count: 3, coverage_pct: 66.67, up: 1, down: 1, unchanged: 0, unavailable: 1, observed_up_pct: 50, universe_dates: ['2026-01-01'] },
        { market: 'OTC', status: 'unavailable', valid_count: 0, universe_count: 1, coverage_pct: 0, observed_up_pct: null, reason: '行情來源不可用', exclusions: [] }
      ], sectors: [{ sector: '電子', valid_count: 2, universe_count: 4, up: 1, down: 1, unchanged: 0, unavailable: 2, observed_up_pct: 50 }],
      notice: '非官方全市場完整率；單日廣度僅供觀察。'
    }, items: []
  }) }));
  const wrapper = mount(OpportunityPanel);
  await flushPromises();
  const text = wrapper.get('[aria-label="股票市場與產業廣度"]').text();
  expect(text).toContain('部分資料可用');
  expect(text).toContain('涵蓋率 66.67%');
  expect(text).toContain('有效樣本上漲占比 未提供');
  expect(text).toContain('行情來源不可用');
  expect(text).toContain('電子：有效 2／4 檔');
  expect(text).toContain('歷史快照');
  wrapper.unmount();
});
