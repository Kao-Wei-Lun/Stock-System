import { test, expect } from '@playwright/test';

test('market-wide panels, explicit failures and responsive filters', async ({ page }) => {
  let posts = 0;
  const requested=[];
  await page.route('**/api/intelligence/**', async route => {
    const url = new URL(route.request().url());
    if (route.request().method() === 'POST') { posts++; return route.fulfill({json:{job_status:'queued'}}); }
    const kind = url.searchParams.get('kind');
    requested.push(url.searchParams.get('assessment_status'));
    const assessment={status:'assessed',confidence:'high',reasons:['已核對來源日期及實際商品身分'],metrics:{},version:'market-importance-v1',assessed_at:'2026-11-09T00:01:00Z'};
    await route.fulfill({json:{scope:'market_wide',status:'partial',refreshing:false,healthy_sources:1,source_count:2,checked_at:'2026-11-09T00:00:00Z',sources:[{source:'official',label:'官方來源',status:'available',last_success_at:'2026-11-09T00:00:00Z',coverage:'官方整批資料'},{source:'blocked',label:'受限來源',status:'failed',error:'HTTP 403'}],coverage_gaps:['海外個別公司日程未接入'],total:1,next_cursor:null,assessment_counts:{assessed:1},items:[{item_id:kind,kind,assessment,title:kind==='news'?'未自選公司市場新聞':'官方日程',url:'https://example.com/official',published_at:'2026-11-09T00:00:00Z',available_at:'2026-11-09T00:01:00Z',event_date:'2026-11-18',source:'official',source_class:'official',importance:'high',entities:[{id:'TW:stock:2330.TW',ticker:'2330.TW',name:'台積電',instrument_type:'stock',sector:'半導體'}]}]}});
  });
  await page.goto('/app/overview');
  const center=page.locator('.intel-shell').filter({hasText:'全市場事件中心'});
  await center.scrollIntoViewIfNeeded();
  await expect(center.getByText('未自選公司市場新聞')).toBeVisible();
  expect(posts).toBe(0);
  await expect(center.getByLabel('重要度評估依據')).toContainText('已核對來源日期');
  await center.getByLabel('評估狀態', {exact:true}).selectOption('assessed');
  await expect.poll(()=>requested.includes('assessed')).toBe(true);
  await center.getByLabel('評估狀態', {exact:true}).selectOption('');
  await center.locator('.source-panel summary').click();
  await expect(center.getByText(/HTTP 403/)).toBeVisible();
  await center.locator('.source-panel summary').click();
  await center.locator('.section-tabs button').filter({hasText:'未來日程'}).click();
  await expect(center.locator('.timestamp').filter({hasText:'時刻未定'})).toBeVisible();
  await expect(center.getByText('價量待確認')).toBeVisible();
  await center.screenshot({path:'test-results/market-news-desktop.png'});
  await page.setViewportSize({width:390,height:844});
  await center.scrollIntoViewIfNeeded();
  const width=await center.evaluate(el=>({scroll:el.scrollWidth,client:el.clientWidth}));
  expect(width.scroll).toBeLessThanOrEqual(width.client+1);
  await page.setViewportSize({width:390,height:1800});
  await center.screenshot({path:'test-results/market-news-mobile.png'});
});
