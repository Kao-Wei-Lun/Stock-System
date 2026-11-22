import {mount,flushPromises} from '@vue/test-utils';
import {test,expect,vi,afterEach} from 'vitest';
import Panel from './MinuteEvidenceInspector.vue';
afterEach(()=>vi.unstubAllGlobals());
test('source gap diagnosis is read-only and never labels aggregation as no-trade',async()=>{
 const fetch=vi.fn().mockResolvedValue({ok:true,json:async()=>({status:'checked',requests:0,counts:{source_absent_aggregate_consistent:1},issues:[{start:'2026-10-29T10:28:00+08:00',reason_code:'source_absent_aggregate_consistent'}],notice:'不判定缺棒為無成交'})});vi.stubGlobal('fetch',fetch);
 const w=mount(Panel,{props:{day:'2026-10-29'}});await w.get('input').setValue('2330.TW');
 await w.findAll('button').find(b=>b.text()==='讀取來源缺口診斷').trigger('click');await flushPromises();
 expect(fetch.mock.calls[0][0]).toContain('/source-gaps?');expect(fetch.mock.calls[0][1].method).toBeUndefined();
 expect(w.text()).toContain('10:28');expect(w.text()).toContain('仍未確認無成交');
 await w.setProps({day:'2026-10-28'});expect(w.text()).not.toContain('10:28');w.unmount();
});
test('unpublished history cannot execute even with a verified contract',async()=>{
 const fetch=vi.fn().mockResolvedValue({ok:true,json:async()=>({ticker:'2330.TW',date:'2026-10-30',contract_verified:true,can_execute:false,estimated_requests:0,availability:{ready:false,available_at:'2026-10-30T16:35:00+08:00',reason_code:'source_not_final'}})});vi.stubGlobal('fetch',fetch);
 const w=mount(Panel,{props:{day:'2026-10-30'}});await w.get('input').setValue('2330.TW');
 await w.findAll('button').find(b=>b.text()==='預覽單檔修復').trigger('click');await flushPromises();
 expect(w.findAll('button').find(b=>b.text()==='執行這一檔修復').attributes('disabled')).toBeDefined();
 expect(w.text()).toContain('16:35');expect(fetch).toHaveBeenCalledTimes(1);w.unmount();
});
test('compares existing stream evidence and keeps unresolved minutes visible',async()=>{
 const fetch=vi.fn().mockResolvedValue({ok:true,json:async()=>({status:'checked',
  stream_evidence:{status:'checked',counts:{trade_observed:1,flat_cumulative_candidate:2},unresolved_minutes:3}})});
 vi.stubGlobal('fetch',fetch);
 const w=mount(Panel,{props:{day:'2026-11-20'}});
 await w.get('input').setValue('00679B.TWO');
 await w.findAll('button').find(b=>b.text()==='比對本機逐筆封存').trigger('click');
 await flushPromises();
 expect(fetch.mock.calls[0][0]).toContain('include_stream=true');
 expect(w.get('[role="status"]').text()).toContain('仍缺證據 3 分鐘');
 w.unmount();
});
test('source repair requires a matching preview and preserves unresolved wording',async()=>{
 const fetch=vi.fn(async(url,opt)=>{const body=JSON.parse(opt.body);return {ok:true,json:async()=>body.dry_run ? {...body,contract_verified:true,estimated_requests:0} : {counts:{repaired:1,source_not_returned:2,conflict:0},after:{status:'partial'},notice:'來源未提供不等於已驗證無成交'}};});vi.stubGlobal('fetch',fetch);
 const w=mount(Panel,{props:{day:'2026-10-29'}});await w.get('input[aria-label="診斷標的"]').setValue('2330.TW');
 await w.findAll('button').find(b=>b.text()==='預覽單檔修復').trigger('click');await flushPromises();
 expect(JSON.parse(fetch.mock.calls[0][1].body).dry_run).toBe(true);
 await w.findAll('button').find(b=>b.text()==='執行這一檔修復').trigger('click');await flushPromises();
 expect(JSON.parse(fetch.mock.calls[1][1].body)).toMatchObject({ticker:'2330.TW',date:'2026-10-29',dry_run:false});
 expect(w.text()).toContain('已補回 1 分鐘');expect(w.text()).toContain('仍有待解釋缺口');w.unmount();
});
test('local diagnosis does not enqueue repairs and carries exact ticker/day',async()=>{
 const repair={tickers:['2330.TW'],start:'2026-10-29',end:'2026-10-29',purpose:'repair',dry_run:true};
 const fetch=vi.fn().mockResolvedValue({ok:true,json:async()=>({ticker:'2330.TW',date:'2026-10-29',counts:{missing:264},minutes:[],repair_preview:repair})});vi.stubGlobal('fetch',fetch);
 const w=mount(Panel,{props:{day:'2026-10-29'}});expect(fetch).not.toHaveBeenCalled();await w.get('input').setValue('2330.TW');await w.findAll('button')[0].trigger('click');await flushPromises();expect(fetch.mock.calls[0][0]).toContain('/diagnostics?');expect(w.text()).toContain('缺漏 264');await w.findAll('button').find(b=>b.text()==='帶入此檔日期，預覽回補').trigger('click');expect(w.emitted('repair')[0][0]).toEqual(repair);expect(fetch).toHaveBeenCalledTimes(1);await w.setProps({day:'2026-10-30'});expect(w.text()).not.toContain('缺漏 264');w.unmount();
});
