import {mount,flushPromises} from '@vue/test-utils';
import {test,expect,vi,afterEach} from 'vitest';
import Panel from './MinuteDataHealthPanel.vue';
afterEach(()=>vi.unstubAllGlobals());
test('loads only on opening and distinguishes missing roster from zero',async()=>{
 const get=vi.fn().mockResolvedValue({ok:true,json:async()=>({status:'universe_unavailable',items:[]})});vi.stubGlobal('fetch',get);
 const w=mount(Panel);expect(get).not.toHaveBeenCalled();w.element.open=true;await w.trigger('toggle');await flushPromises();
 expect(w.text()).toContain('不能推定沒有缺漏');expect(get.mock.calls[0][0]).toContain('/coverage?');w.unmount();
});
test('failed read is visible and does not claim a complete market',async()=>{
 vi.stubGlobal('fetch',vi.fn().mockRejectedValue(new Error('offline')));const w=mount(Panel);w.element.open=true;await w.trigger('toggle');await flushPromises();
 expect(w.find('[role="alert"]').text()).toContain('無法讀取');expect(w.text()).not.toContain('100%');w.unmount();
});

test('separates unsupported instruments and keeps their dataset action disabled',async()=>{
 const payload={universe_count:3,universe_id:'u',counts:{complete:1,unknown:2},
  collection_scope:{supported_count:2,unsupported_count:1,supported_counts:{complete:1,unknown:1}},
  items:[{ticker:'11011.TWO',status:'unknown',collection_supported:false}]};
 vi.stubGlobal('fetch',vi.fn().mockResolvedValue({ok:true,json:async()=>payload}));
 const w=mount(Panel,{global:{stubs:{MinuteQueueStatus:true,MinuteEvidenceInspector:true}}});
 w.element.open=true;await w.trigger('toggle');await flushPromises();
 expect(w.find('.collection-scope').text()).toContain('收集範圍 2 檔');
 expect(w.find('.collection-scope').text()).toContain('另有 1 檔');
 expect(w.find('tbody').text()).toContain('尚未支援收集');
 expect(w.find('tbody button').element.disabled).toBe(true);
 expect(w.findAll('.metrics strong').map(e=>e.text())).toEqual(['3','1','1']);w.unmount();
});
