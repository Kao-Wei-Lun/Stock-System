import { describe,it,expect,vi } from 'vitest';
import { createMarketNews } from './useMarketNews';
const response=(name)=>({items:[{item_id:name,title:name}],total:1,next_cursor:null,sources:[],status:'available'});
describe('market-wide independent panels',()=>{
  it('coalesces same-filter polling while previous requests are pending',async()=>{
    const pending=[];
    const request=vi.fn(url=>new Promise(resolve=>pending.push(()=>resolve(response(url)))));
    const service=createMarketNews(request);
    const first=service.load({});const second=service.load({});
    expect(request).toHaveBeenCalledTimes(1);
    pending.forEach(resolve=>resolve());await Promise.all([first,second]);
    expect(service.panels.news.items).toHaveLength(1);
  });
  it('loads the active tab only, isolates failure and retains same-filter cache',async()=>{
    let fail=false;
    const request=vi.fn(async url=>{if(fail&&url.includes('kind=news'))throw new Error('HTTP 503');return response(url);});
    const service=createMarketNews(request);
    await service.load({});
    expect(service.panels.event.loaded).toBe(false);
    await service.load({}, 'event', { cached: true });
    await service.load({}, 'event', { cached: true });
    expect(request).toHaveBeenCalledTimes(2);
    expect(request.mock.calls.every(([url])=>!url.includes('ticker='))).toBe(true);
    const old=service.panels.news.items[0]; fail=true;
    await service.load({});
    expect(service.panels.news.error).toContain('503');expect(service.panels.news.items[0]).toEqual(old);
    expect(service.panels.event.error).toBe('');
  });
  it('ignores old ticker responses and never mixes stale filter cache',async()=>{
    const pending=[];
    const service=createMarketNews(url=>new Promise(resolve=>pending.push({url,resolve})));
    const old=service.load({ticker:'TMFK6'});const fresh=service.load({ticker:'2330.TW'});
    pending[1].resolve(response('new'));await fresh;
    pending[0].resolve(response('old'));await old;
    expect(service.panels.news.items[0].title).toBe('new');
    const changed=service.load({market:'US'});expect(service.panels.news.items).toHaveLength(0);
    pending[2].resolve(response('us'));await changed;
  });
  it('uses POST only for explicit refresh and paginates without duplicate articles',async()=>{
    const request=vi.fn(async (url)=>url==='refresh'?{job_status:'queued'}:{...response('one'),next_cursor:url.includes('cursor=18')?null:18});
    const service=createMarketNews(request);await service.load({});await service.more('news');
    expect(service.panels.news.items).toHaveLength(1);
    expect(request.mock.calls.some(([,options])=>options?.method==='POST')).toBe(false);
    await service.refresh({});expect(request).toHaveBeenCalledWith('refresh',{method:'POST'});
  });
});
