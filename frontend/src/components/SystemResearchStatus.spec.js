import {mount,flushPromises} from '@vue/test-utils';
import {test,expect,vi,afterEach} from 'vitest';
import Panel from './SystemResearchStatus.vue';
afterEach(()=>vi.unstubAllGlobals());
test('service health cannot imply data completeness or strategy success',async()=>{
 vi.stubGlobal('fetch',vi.fn(async url=>({ok:true,json:async()=> url.includes('/ready') ? {ready:true,degraded:false} : url.includes('/scheduler') ? {running:true,active_count:26,task_count:26,failed_count:0} : url.includes('/pipeline') ? {status:'blocked',counts:{blocked:4},reason:'evidence_pending',items:[{ticker:'2330.TW',status:'blocked',reasons:['minute_dataset_incomplete']}]} : {code_revision:'abcd1234567'}})));
 const w=mount(Panel);await flushPromises();expect(w.text()).toContain('服務與排程就緒');expect(w.text()).toContain('分鐘資料仍有缺漏');expect(w.text()).toContain('等待條件與證據');expect(w.text()).not.toContain('100%');w.unmount();
});
test('failed fetch clears health claims',async()=>{
 vi.stubGlobal('fetch',vi.fn().mockRejectedValue(Error('offline')));const w=mount(Panel);await flushPromises();expect(w.find('[role=alert]').exists()).toBe(true);expect(w.text()).not.toContain('服務與排程就緒');w.unmount();
});
