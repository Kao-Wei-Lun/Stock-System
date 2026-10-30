import {expect,test} from '@playwright/test';

for(const width of [390,1440]){
  test(`quality evidence remains distinct and readable at ${width}px`,async({page})=>{
    await page.setViewportSize({width,height:1000});
    await page.route('**/api/system/operations',r=>r.fulfill({json:{code_revision:'fixture-version',process_started_at:'2026-10-30T08:00:00+08:00',last_market_sample_at:'2026-10-30T09:15:00+08:00',events:[]}}));
    await page.route('**/api/ready',r=>r.fulfill({json:{ready:true,degraded:false}}));
    await page.route('**/api/scheduler/health',r=>r.fulfill({json:{running:true,active_count:26,task_count:26,failed_count:0,business_failed_count:0}}));
    await page.route('**/api/research/pipeline',r=>r.fulfill({json:{status:'blocked',target_session:'2026-11-02',checked_at:'2026-10-30T17:00:00+08:00',reason:'evidence_pending',counts:{blocked:4,frozen:0},items:[{ticker:'2330.TW',status:'blocked',strategy_id:'heat_breakout_retest',reasons:['minute_dataset_incomplete','corporate_action_basis_unverified']}]}}));
    await page.goto('/app/overview/2330.TW');
    const panel=page.getByRole('region',{name:'服務與研究進度'});
    await expect(panel).toContainText('服務與排程就緒');
    await expect(panel).toContainText('等待條件與證據');
    await panel.locator('summary').click();await expect(panel).toContainText('分鐘資料仍有缺漏');
    expect((await panel.boundingBox()).width).toBeLessThanOrEqual(width);
    await panel.scrollIntoViewIfNeeded();await panel.screenshot({path:`test-results/system-quality-${width}.png`});
  });
}
