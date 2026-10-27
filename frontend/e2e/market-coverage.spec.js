import {test,expect} from '@playwright/test';

test('coverage separates data layers and stays usable on mobile',async({page})=>{
  await page.route('**/api/market-coverage',route=>route.fulfill({json:{runtime_version:'market-coverage-v2',as_of:new Date().toISOString(),session:'open',status:'partial',markets:['TSE','OTC'].map((market,i)=>({
    market,name:i?'上櫃':'上市',fresh:true,quote_source_at:new Date().toISOString(),expected_stocks:i?800:1000,received_stocks:i?790:980,valid_quotes:i?780:950,quote_coverage_pct:i?97.5:95,dated_excluded_count:3,unregistered_stocks:2,
    received_coverage_pct:i?98.75:98,observation_coverage_pct:i?98.125:97,observation_counts:{recent_quote:i?780:950,older_quote:i?3:15,zero_volume:i?2:5},observation_exclusions:{trial:i?5:10,missing_quote:i?10:20},
    windows:Object.fromEntries(['1','5','15'].map(n=>[n,{expected_stocks:980,valid_stocks:n==='5'?900:950,coverage_pct:n==='5'?91.84:96.94,status:'partial',start:new Date(Date.now()-Number(n)*60000).toISOString(),end:new Date().toISOString(),expected_mixed:1540,valid_mixed:1400,diagnostics_available:true,reasons:[{code:'trial',label:'區間含試撮資料',count:140}]}]))
  })),stream:{desired:20,assigned:18,healthy:17}}}));
  await page.goto('/app/overview/2330.TW');
  const panel=page.getByRole('region',{name:'市場資料涵蓋率'});
  await panel.scrollIntoViewIfNeeded();
  await expect(panel.getByText('名冊應取得')).toHaveCount(2);
  await expect(panel.locator('.state')).toHaveText('部分可用');
  await expect(panel.getByText('名冊資料取得率')).toHaveCount(2);
  await expect(panel.locator('.observation-breakdown').first()).toContainText('零成交');
  await panel.screenshot({path:'test-results/market-coverage-desktop.png'});
  await panel.getByRole('group',{name:'涵蓋率區間'}).getByRole('button',{name:'15 分鐘'}).click();
  await expect(panel.locator('.interval-coverage').first()).toContainText('950');
  await panel.locator('summary').first().click();
  await expect(panel.getByText('區間含試撮資料').first()).toBeVisible();
  await page.setViewportSize({width:390,height:844});
  const size=await panel.evaluate(el=>({width:el.clientWidth,scroll:el.scrollWidth}));
  expect(size.scroll).toBeLessThanOrEqual(size.width+1);
  await panel.locator('footer').scrollIntoViewIfNeeded();
  await expect(panel.locator('footer')).toBeInViewport();
  await panel.locator('summary').first().click();
  await page.setViewportSize({width:390,height:1800});
  await panel.screenshot({path:'test-results/market-coverage-mobile.png'});
});

test('old backend is explicitly identified',async({page})=>{
  await page.route('**/api/market-coverage',route=>route.fulfill({status:404,json:{detail:'Not Found'}}));
  await page.goto('/app/overview/2330.TW');
  const panel=page.getByRole('region',{name:'市場資料涵蓋率'});
  await panel.scrollIntoViewIfNeeded();
  await expect(panel.getByRole('alert')).toContainText('新版後端尚未啟用');
  await expect(panel.locator('.coverage-markets')).toHaveCount(0);
});
