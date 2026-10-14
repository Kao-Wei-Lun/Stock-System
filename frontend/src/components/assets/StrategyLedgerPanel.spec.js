import {mount} from '@vue/test-utils';
import {afterEach,expect,it,vi} from 'vitest';
import Panel from './StrategyLedgerPanel.vue';
afterEach(()=>vi.unstubAllGlobals());
it('does not invent capital or load books before the panel opens',()=>{
 const fetch=vi.fn();vi.stubGlobal('fetch',fetch);const w=mount(Panel);
 expect(fetch).not.toHaveBeenCalled();expect(w.find('input[type="number"]').element.value).toBe('');
 expect(w.text()).toContain('不下單');w.unmount();
});
