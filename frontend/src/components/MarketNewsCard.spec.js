import { mount } from '@vue/test-utils';
import { describe,it,expect } from 'vitest';
import MarketNewsCard from './MarketNewsCard.vue';
const item={title:'公司營收',kind:'release',url:'https://example.com',entities:[],importance:'high'};
describe('market importance presentation',()=>{
  it('does not treat an old hardcoded high label as an assessment',()=>{
    const wrapper=mount(MarketNewsCard,{props:{item}});
    expect(wrapper.find('.importance').text()).toBe('尚未評估');
  });
  it('separates insufficient evidence from preliminary assessment and shows reasons',()=>{
    const wrapper=mount(MarketNewsCard,{props:{item:{...item,importance:'unrated',assessment:{status:'insufficient_evidence',confidence:'low',missing:['缺少比較基期'],reasons:[],version:'v1'}}}});
    expect(wrapper.find('.importance').text()).toBe('證據不足');
    expect(wrapper.text()).toContain('缺少比較基期');
    expect(wrapper.text()).toContain('評估可信度：低');
  });
  it('shows signed comparison values and keeps price confirmation separate',()=>{
    const wrapper=mount(MarketNewsCard,{props:{item:{...item,assessment:{status:'assessed',confidence:'high',reasons:['年減達注意門檻'],metrics:{yoy_pct:-30,mom_pct:-20},version:'v1'}}}});
    expect(wrapper.text()).toContain('高重要度');expect(wrapper.text()).toContain('-30.00%');
    expect(wrapper.text()).toContain('價量待確認');expect(wrapper.text()).toContain('非價格預測');
  });
});
