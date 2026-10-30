import {mount,flushPromises} from '@vue/test-utils';
import {test,expect,vi,afterEach} from 'vitest';
import Panel from './MinuteEvidenceInspector.vue';
afterEach(()=>vi.unstubAllGlobals());
test('local diagnosis does not enqueue repairs and carries exact ticker/day',async()=>{
 const repair={tickers:['2330.TW'],start:'2026-10-29',end:'2026-10-29',purpose:'repair',dry_run:true};
 const fetch=vi.fn().mockResolvedValue({ok:true,json:async()=>({ticker:'2330.TW',date:'2026-10-29',counts:{missing:264},minutes:[],repair_preview:repair})});vi.stubGlobal('fetch',fetch);
 const w=mount(Panel,{props:{day:'2026-10-29'}});expect(fetch).not.toHaveBeenCalled();await w.get('input').setValue('2330.TW');await w.findAll('button')[0].trigger('click');await flushPromises();expect(fetch.mock.calls[0][0]).toContain('/diagnostics?');expect(w.text()).toContain('缺漏 264');await w.findAll('button')[2].trigger('click');expect(w.emitted('repair')[0][0]).toEqual(repair);expect(fetch).toHaveBeenCalledTimes(1);await w.setProps({day:'2026-10-30'});expect(w.text()).not.toContain('缺漏 264');w.unmount();
});
