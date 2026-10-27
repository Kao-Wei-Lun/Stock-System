import {expect,test} from '@playwright/test';

// Browser-only synthetic contract fixture. No production API, provider or SMTP.
async function researchFixture(page){
  let plan=null;const cutoff='2026-10-20T09:21:00+08:00';
  const event={event_id:'fixture-event',ticker:'2330.TW',name:'研究樣本',confirmed_at:cutoff,available_at:cutoff,first_seen_at:'2026-10-20T09:15:00+08:00',observed_hot_minutes:6,followup_status:'followup_unknown',observed_price_change_pct:null};
  await page.route('**/api/research/capabilities',r=>r.fulfill({json:{features:{review_ui:true}}}));
  await page.route('**/api/capital-flow**',async route=>{
    const url=new URL(route.request().url());let value;
    if(url.pathname.endsWith('/calendar'))value={default:{date:'2026-10-20',mode:'review'}};
    else if(url.pathname.endsWith('/timeline'))value={items:[{cutoff,gap_before_seconds:120}]};
    else if(url.pathname.endsWith('/daily'))value={session_summary:{observed_minutes:6,sectors:[]},events:[event],sample_dates:['2026-10-20'],comparison:[]};
    else value={as_of:cutoff,stale:true,review_valid:true,windows:{'5':{status:'partial',items:[]}}};
    await route.fulfill({json:value});
  });
  await page.route('**/api/opportunities/plans**',async route=>{
    const req=route.request(),url=new URL(req.url());let value;
    if(req.method()==='POST' && url.pathname.endsWith('/plans')){
      const body=req.postDataJSON();expect(body.ticker).toBe('2330.TW');expect(body.dataset_ids).toEqual(['fixture-dataset']);
      plan={...body,plan_id:'a'.repeat(32),revision:1,lifecycle_status:'draft',evidence_status:'verified',conditions:{status:'watch_only',reference_price:101,invalidation_price:99,max_entry_price:102},active_revision:null};value=plan;
    }else if(url.pathname.endsWith('/freeze')){expect(req.postDataJSON().expected_revision).toBe(1);plan.active_revision=1;plan.freeze_event={available_at:'2026-10-20T17:00:00+08:00'};plan.latest_event={lifecycle_status:'frozen'};value=plan.freeze_event;}
    else value={items:plan?[plan]:[],next_cursor:null};
    await route.fulfill({json:value});
  });
  await page.route('**/api/reports/afterhours-context**',route=>route.fulfill({json:{status:'unavailable'}}));
}

for(const width of [390,1024,1440]){
  test(`historical event to frozen plan remains usable at ${width}px`,async({page})=>{
    await page.setViewportSize({width,height:1000});await researchFixture(page);
    await page.goto('/app/overview/2330.TW');
    const controls=page.locator('.review-controls').first();await expect(controls).toBeVisible();
    await expect(controls).toContainText('此處前方有採樣缺口');
    const review=page.locator('.daily-review').first();await review.locator('button.event').first().click();
    const detail=review.getByRole('region',{name:'事件證據與觀察計畫'});
    await expect(detail).toContainText('後續資料不足');await expect(detail).toContainText('非可成交收益');
    const card=detail.locator('.plan-workspace');await expect(card.getByLabel('股票代碼')).toHaveValue('2330.TW');
    await card.getByLabel('目標交易日').fill('2026-10-21');await card.getByLabel('分鐘資料集編號').fill('fixture-dataset');
    await card.getByRole('button',{name:'建立草稿',exact:true}).click();
    await expect(card.locator('article')).toContainText('第 1 版');await card.getByRole('button',{name:'凍結此版本'}).click();
    await expect(card.locator('article')).toContainText('追蹤第 1 版');
    const box=await detail.boundingBox();expect(box.width).toBeLessThanOrEqual(width);
    await card.getByLabel('股票代碼').focus();await expect(card.getByLabel('股票代碼')).toBeFocused();
    await card.locator('article').scrollIntoViewIfNeeded();
    await page.screenshot({path:`test-results/afterhours-${width}.png`});
  });
}
