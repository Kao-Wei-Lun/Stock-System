import {expect,test} from '@playwright/test';

for(const width of [390,1440]){
 test(`single-session repair preview and result at ${width}px`,async({page})=>{
  await page.setViewportSize({width,height:1000});
  let writes=0;
  await page.route('**/api/market-data/minutes/**',async route=>{
   const url=new URL(route.request().url());let value={items:[],total:0};
   if(url.pathname.endsWith('/health'))value={runtime:{state:'waiting',reason_code:'outside_dispatch_window'},jobs:{counts:{}},quota:{factor:1}};
   if(url.pathname.endsWith('/coverage'))value={items:[],counts:{partial:1},universe_count:1};
   if(url.pathname.endsWith('/source-gaps')){
    expect(route.request().method()).toBe('GET');
    value={status:'checked',requests:0,counts:{source_absent_aggregate_consistent:1},issues:[{start:'2026-10-29T10:28:00+08:00',reason_code:'source_absent_aggregate_consistent'}],notice:'不判定缺棒為無成交'};
   }
   if(url.pathname.endsWith('/resume-verified')){
    const body=route.request().postDataJSON();value=body.dry_run ? {...body,eligible_count:1} : {resumed:1,blocked:[]};
   }
   if(url.pathname.endsWith('/repair-check')){
    const body=route.request().postDataJSON();expect(body.ticker).toBe('2330.TW');
    if(body.dry_run)value={...body,estimated_requests:0,contract_verified:true};
    else{writes++;value={counts:{repaired:1,source_not_returned:2,conflict:0},after:{status:'partial'},notice:'來源未提供不等於已驗證無成交'};}
   }
   await route.fulfill({json:value});
  });
  await page.goto('/app/terminal/2330.TW');
  if(!await page.locator('.terminal-drawer').isVisible())await page.getByRole('button',{name:'工具抽屜',exact:true}).click();
  await page.locator('.terminal-drawer').getByRole('button',{name:'警報',exact:true}).click();
  const health=page.locator('.minute-health');await health.locator(':scope > summary').click();
  const panel=health.locator('.inspector');await panel.locator(':scope > summary').click();
  await panel.getByLabel('診斷標的').fill('2330.TW');
  await panel.getByRole('button',{name:'讀取來源缺口診斷',exact:true}).click();
  await expect(panel).toContainText('10:28');await expect(panel).toContainText('仍未確認無成交');expect(writes).toBe(0);
  await panel.getByRole('button',{name:'預覽單檔修復',exact:true}).click();
  await expect(panel).toContainText('預估 0 次請求');expect(writes).toBe(0);
  await panel.getByRole('button',{name:'執行這一檔修復',exact:true}).click();
  await expect(panel).toContainText('仍有待解釋缺口');expect(writes).toBe(1);
  expect((await panel.boundingBox()).width).toBeLessThanOrEqual(width);
  await panel.screenshot({path:`test-results/minute-repair-${width}.png`});
  const queue=health.getByRole('region',{name:'分鐘收集狀態'});
  await queue.getByRole('button',{name:'預覽已解除契約阻擋的工作',exact:true}).click();
  await expect(queue).toContainText('可恢復 1 筆');
  await queue.getByRole('button',{name:'恢復這批盤後工作',exact:true}).click();
  await expect(queue).toContainText('已恢復 1 筆');
 });
}
