import {test,expect} from '@playwright/test';

test('relative heatmap, pressure and rotation remain readable in production SPA',async({page})=>{
  await page.route(/\/api\/capital-flow(?:\?|$)/,route=>route.fulfill({json:{as_of:new Date().toISOString(),windows:{'5':{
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
  const mode=name=>card.getByRole('group',{name:'顯示模式'}).getByRole('button',{name:new RegExp(name)});
  await expect(mode('異常活躍度')).toHaveAttribute('aria-pressed','true');
  await expect(card.locator('.activity-ranking')).toContainText('異常股');
  await expect(card.locator('.activity-ranking')).not.toContainText('大型股');
  await expect(card.locator('canvas')).toBeVisible();
  await card.screenshot({path:'test-results/activity-relative.png'});
  await mode('買賣力道').click();
  await expect(card.locator('.flow-legend')).toContainText('僅部分股票有側別');
  await mode('產業輪動').click();
  await expect(card.locator('.flow-legend')).toContainText('可比交集');
  await card.getByRole('button',{name:'放大全螢幕'}).click();
  await expect(card).toHaveClass(/is-fullscreen/);
  await expect(card.locator('canvas')).toBeVisible();
  await card.screenshot({path:'test-results/activity-fullscreen.png'});
  await card.getByRole('button',{name:'還原'}).click();
  const epoch=Number(await card.locator('.tw-heatmap-container').getAttribute('data-layout-version'));
  await page.setViewportSize({width:760,height:800});
  await mode('異常活躍度').click();
  await card.scrollIntoViewIfNeeded();
  await expect(card.getByLabel('最低成交額')).toBeVisible();
  await expect.poll(async()=>Number(await card.locator('.tw-heatmap-container').getAttribute('data-layout-version'))).toBeGreaterThan(epoch);
  const sizes=await card.locator('.tw-heatmap-container').evaluate(el=>({height:el.clientHeight,scroll:el.scrollHeight,width:el.clientWidth,scrollWidth:el.scrollWidth}));
  expect(sizes.scrollWidth).toBeLessThanOrEqual(sizes.width+2);
  expect(sizes.scroll).toBeLessThanOrEqual(sizes.height+2);
  // No implicit second grid column may compress cards on narrow screens.
  expect((await card.boundingBox()).width).toBeGreaterThan(650);
  await page.setViewportSize({width:760,height:1300});
  await card.screenshot({path:'test-results/activity-narrow.png'});
  await page.setViewportSize({width:390,height:844});
  await mode('成交規模').focus();await page.keyboard.press('Enter');
  await expect(mode('成交規模')).toHaveAttribute('aria-pressed','true');
  await expect(card.locator('canvas')).toBeVisible();
  const mobile=await card.evaluate(el=>({width:el.clientWidth,scroll:el.scrollWidth}));
  expect(mobile.scroll).toBeLessThanOrEqual(mobile.width+2);
  await card.locator('.heatmap-footer').scrollIntoViewIfNeeded();
  await expect(card.locator('.heatmap-footer')).toBeInViewport();
  await page.setViewportSize({width:390,height:1300});
  await card.screenshot({path:'test-results/activity-mobile.png'});
});

test('missing evidence and stale snapshots have actionable, readable empty states',async({page})=>{
  let stale=false;
  await page.route(/\/api\/capital-flow(?:\?|$)/,route=>route.fulfill({json:{as_of:new Date().toISOString(),stale,windows:{'5':{status:'partial',items:[
    {ticker:'2330.TW',name:'基準累積範例',sector:'半導體',instrument_type:'stock',amount:2000000,price:100,price_change_pct:1,same_time_history:{status:'insufficient_evidence',sample_count:2}},
  ]}}}}));
  await page.goto('/app/overview/2330.TW');
  const card=page.locator('.widget-card').filter({hasText:'台股成交活躍度熱力圖'});
  await card.scrollIntoViewIfNeeded();
  await expect(card.getByRole('heading',{name:'同時段基準累積中'})).toBeVisible();
  await expect(card.getByLabel('歷史樣本累積進度')).toContainText('2 / 5');
  await card.screenshot({path:'test-results/activity-baseline-empty.png'});
  stale=true;await card.getByRole('button',{name:'更新熱力圖'}).click();
  await expect(card.getByRole('heading',{name:'這是一份歷史快照'})).toBeVisible();
  await expect(card.locator('canvas')).toHaveCount(0);
  await card.screenshot({path:'test-results/activity-stale.png'});
  await card.getByRole('button',{name:/查看歷史成交規模/}).click();
  await expect(card.locator('canvas')).toBeVisible();
  await expect(card.locator('.status-badge')).toHaveText('歷史快照');
});
