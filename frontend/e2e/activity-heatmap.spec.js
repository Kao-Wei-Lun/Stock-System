import {test,expect} from '@playwright/test';

test('relative heatmap, pressure and rotation remain readable in production SPA',async({page})=>{
  await page.route('**/api/capital-flow',route=>route.fulfill({json:{as_of:new Date().toISOString(),windows:{'5':{
    status:'partial',items:[
      {ticker:'2330.TW',name:'大型股',sector:'半導體',instrument_type:'stock',price:100,amount:1000000000,price_change_pct:1,
       same_time_history:{status:'available',sample_count:5,median_amount:1250000000,ratio:.8,excess_amount:-250000000}},
      {ticker:'8299.TWO',name:'異常股',sector:'半導體',instrument_type:'stock',price:100,amount:20000000,price_change_pct:2,
       same_time_history:{status:'available',sample_count:6,median_amount:5000000,ratio:4,excess_amount:15000000}},
      {ticker:'1234.TW',name:'缺基準股票',sector:'未分類',instrument_type:'stock',price:10,amount:2000000,
       same_time_history:{status:'insufficient_evidence',sample_count:2}},
      {ticker:'0050.TW',name:'ETF',sector:'未分類',instrument_type:'etf',price:100,amount:2000000},
    ],sectors:[{sector:'半導體',instrument_type:'stock',matched_share_change_pp:2,matched_coverage_pct:98,rising_members:2,members:2,top1_pct:98}],
  }}}}));
  await page.route('**/api/capital-flow/stream',route=>{
    const stamp=new Date().toISOString();return route.fulfill({json:{as_of:stamp,items:[{ticker:'8299.TWO',windows:{'5':{pressure:{status:'available',end:stamp,label:'買方主動偏高',imbalance_pct:50,basis:'來源內外盤量'}}}}]}});
  });
  await page.goto('/app/overview/2330.TW');
  const card=page.locator('.widget-card').filter({hasText:'台股成交活躍度熱力圖'});
  await card.scrollIntoViewIfNeeded();
  await expect(card.getByLabel('顯示模式')).toHaveValue('activity');
  await expect(card.locator('.activity-ranking')).toContainText('異常股');
  await expect(card.locator('.activity-ranking')).not.toContainText('大型股');
  await expect(card.locator('canvas')).toBeVisible();
  await card.screenshot({path:'test-results/activity-relative.png'});
  await card.getByLabel('顯示模式').selectOption('pressure');
  await expect(card.locator('.flow-legend')).toContainText('僅部分股票有側別');
  await card.getByLabel('顯示模式').selectOption('rotation');
  await expect(card.locator('.flow-legend')).toContainText('可比交集');
  await card.getByRole('button',{name:'放大全螢幕'}).click();
  await expect(card).toHaveClass(/is-fullscreen/);
  await card.getByRole('button',{name:'還原'}).click();
  const epoch=Number(await card.locator('.tw-heatmap-container').getAttribute('data-layout-version'));
  await page.setViewportSize({width:760,height:800});
  await card.getByLabel('顯示模式').selectOption('activity');
  await card.scrollIntoViewIfNeeded();
  await expect(card.getByLabel('最低成交額')).toBeVisible();
  await expect.poll(async()=>Number(await card.locator('.tw-heatmap-container').getAttribute('data-layout-version'))).toBeGreaterThan(epoch);
  const sizes=await card.locator('.tw-heatmap-container').evaluate(el=>({height:el.clientHeight,scroll:el.scrollHeight,width:el.clientWidth,scrollWidth:el.scrollWidth}));
  expect(sizes.scrollWidth).toBeLessThanOrEqual(sizes.width+2);
  expect(sizes.scroll).toBeLessThanOrEqual(sizes.height+2);
  await card.screenshot({path:'test-results/activity-narrow.png'});
});
