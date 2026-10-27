import {mount,flushPromises} from '@vue/test-utils';
import {test,expect,vi,afterEach} from 'vitest';
import Panel from './ObservationPlanCard.vue';
afterEach(()=>vi.unstubAllGlobals());
test('plans load on demand and unverified evidence cannot freeze',async()=>{
 const get=vi.fn().mockResolvedValue({ok:true,json:async()=>({items:[{plan_id:'x',ticker:'2330.TW',revision:1,strategy_id:'trend_pullback_recovery',conditions:{},evidence_status:'unavailable',evidence_reasons:['corporate_action_basis_unverified'],dataset_ids:['d']}],next_cursor:null})});vi.stubGlobal('fetch',get);
 const w=mount(Panel);expect(get).not.toHaveBeenCalled();w.element.open=true;await w.trigger('toggle');await flushPromises();
 expect(w.text()).toContain('股務事件待核對');expect(w.findAll('button').find(b=>b.text()==='凍結此版本').attributes('disabled')).toBeDefined();w.unmount();
});
test('failed response remains an error rather than zero candidates',async()=>{
 vi.stubGlobal('fetch',vi.fn().mockRejectedValue(new Error('offline')));const w=mount(Panel);w.element.open=true;await w.trigger('toggle');await flushPromises();expect(w.find('[role=alert]').text()).toContain('讀取失敗');w.unmount();
});
