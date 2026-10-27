import {mount,flushPromises} from '@vue/test-utils';
import {test,expect,vi,afterEach} from 'vitest';
import Panel from './ResearchResultsPanel.vue';
afterEach(()=>vi.unstubAllGlobals());
test('missing verified cost blocks research without inventing a win rate',async()=>{
 const get=vi.fn().mockResolvedValue({ok:true,json:async()=>({items:[],cost_versions:[]})});vi.stubGlobal('fetch',get);const w=mount(Panel);expect(get).not.toHaveBeenCalled();w.element.open=true;await w.trigger('toggle');await flushPromises();expect(w.text()).toContain('尚無經核對');expect(w.find('form button').attributes('disabled')).toBeDefined();expect(w.text()).not.toContain('100.0%');w.unmount();
});
