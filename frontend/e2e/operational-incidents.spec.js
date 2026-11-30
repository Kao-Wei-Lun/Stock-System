import { expect, test } from "@playwright/test";

test("incident notification opens recovery information on a mobile viewport", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const detected = "2026-11-30T08:00:00Z";
  await page.route(/\/api\/notifications(?:\?|$)/, route => route.fulfill({ json: { items: [
    { id: 17, category: "system", level: "error", title: "行情封存容量不足", message: "本輪封存暫停",
      related_entity_type: "operational_incident", created_at: detected },
  ] } }));
  await page.route("**/api/system/operations", route => route.fulfill({ json: {
    watchdog: { status: "recovering", checked_at: "2026-11-30T08:03:00Z", last_detected_at: detected },
    incidents: { status: "monitoring", checked_at: "2026-11-30T08:02:00Z", active: [
      { id: "storage", level: "error", title: "行情封存容量不足", message: "本輪封存暫停", action: "manual",
        action_detail: "請檢查磁碟剩餘空間", first_seen_at: detected, last_seen_at: "2026-11-30T08:02:00Z" },
    ], recent: [
      { id: "provider", title: "行情來源已連線", first_seen_at: detected, recovered_at: "2026-11-30T08:01:00Z" },
    ] },
  } }));

  await page.goto("/app/overview/2330.TW");
  await page.getByRole("button", { name: "展開本地通知中心" }).click();
  await page.getByRole("link", { name: "查看故障紀錄" }).click();
  await expect(page).toHaveURL(/\/app\/settings\/2330\.TW\?tab=system$/);
  await expect(page.getByRole("tab", { name: "系統", selected: true })).toBeVisible();
  const panel = page.getByRole("region", { name: "故障偵測與復原" });
  await expect(panel).toContainText("自動復原中");
  await expect(panel).toContainText("需人工處理");
  await expect(panel).toContainText("請檢查磁碟剩餘空間");
  await panel.locator("summary").click();
  await expect(panel).toContainText("確認恢復");
  expect(await panel.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
});
