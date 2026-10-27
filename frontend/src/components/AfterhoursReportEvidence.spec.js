import {mount,flushPromises} from '@vue/test-utils';
import {test,expect,vi,afterEach} from 'vitest';
import Panel from './AfterhoursReportEvidence.vue';
afterEach(()=>vi.unstubAllGlobals());
test('reads saved evidence only and shows its actual cutoff',async()=>{
 const get=vi.fn().mockResolvedValue({ok:true,json:async()=>({data_revision:'fixed-hash',cutoff:'2026-10-27T19:30:00+08:00',facts:[{evidence_id:'e',text:'資料不足'}]})});vi.stubGlobal('fetch',get);
 const w=mount(Panel,{props:{day:'2026-10-27'}});expect(get).not.toHaveBeenCalled();w.element.open=true;await w.trigger('toggle');await flushPromises();expect(w.text()).toContain('fixed-hash');expect(w.text()).toContain('19:30');expect(get.mock.calls[0][1]?.method).not.toBe('POST');w.unmount();
});
test('missing report evidence stays distinct from zero opportunities',async()=>{
 vi.stubGlobal('fetch',vi.fn().mockResolvedValue({ok:false,status:404}));const w=mount(Panel,{props:{day:'2026-10-27'}});w.element.open=true;await w.trigger('toggle');await flushPromises();expect(w.text()).toContain('尚未產生');w.unmount();
});
