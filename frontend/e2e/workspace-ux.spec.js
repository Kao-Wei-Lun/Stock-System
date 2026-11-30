import { expect, test } from "@playwright/test";

test("mobile terminal exposes the chart and opens and closes the five-level book", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/app/terminal/2330.TW");
  const navbar = page.locator(".app-navbar");
  const canvas = page.locator(".terminal-stage .chart-area canvas").first();
  await expect(canvas).toBeVisible();
  await expect.poll(async () => (await navbar.boundingBox())?.height).toBeLessThan(120);
  await expect.poll(async () => {
    const box = await canvas.boundingBox();
    return box ? Math.min(box.height, 844 - box.y) : 0;
  }).toBeGreaterThan(240);

  const trigger = page.getByRole("button", { name: "五檔", exact: true });
  await trigger.click();
  const book = page.getByRole("dialog", { name: "五檔報價" });
  await expect(book).toBeVisible();
  await expect(book.getByRole("button", { name: "關閉五檔" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(book).toBeHidden();
  await expect(trigger).toBeFocused();

  await page.getByText("行情狀態", { exact: true }).click();
  await expect(page.getByText("TSE 例行時段", { exact: false }).last()).toBeVisible();
  await page.getByText("行情狀態", { exact: true }).click();

  await page.getByRole("button", { name: "指標面板" }).click();
  await expect(page.getByText("主圖疊加與副圖面板")).toBeVisible();
  await page.getByRole("button", { name: "收合", exact: true }).click();
  await expect(page.getByText("主圖疊加與副圖面板")).toBeHidden();
});

test("screener opens the symbol chart and going back from paper trading preserves the terminal", async ({ page }) => {
  await page.route("**/api/screener/run", route => route.fulfill({
    json: { items: [{ ticker: "2317.TW", name: "鴻海", market: "TW", close: 200, score: 75 }], total: 1 },
  }));
  await page.goto("/app/overview/2330.TW");
  await page.getByRole("navigation", { name: "總覽區塊捷徑" }).getByRole("button", { name: "選股器" }).click();
  await expect(page.locator("#overview-screener")).toBeFocused();
  await page.getByRole("button", { name: "開圖" }).click();
  await expect(page).toHaveURL(/\/app\/terminal\/2317\.TW$/);
  await expect(page.locator(".terminal-page")).toBeVisible();

  await page.getByRole("button", { name: /^模擬/ }).click();
  await expect(page).toHaveURL(/\/app\/paper-trading$/);
  await page.getByRole("button", { name: /返回/ }).click();
  await expect(page).toHaveURL(/\/app\/terminal\/2317\.TW$/);
  await page.goBack();
  await expect(page).toHaveURL(/\/app\/overview\/2330\.TW$/);
});

test("search, settings tabs, and unknown links are operable with the keyboard", async ({ page }) => {
  await page.goto("/app/settings/2330.TW");
  const search = page.getByRole("combobox", { name: "搜尋代號或名稱" });
  await search.fill("2317.TW");
  await expect(search).toHaveAttribute("aria-expanded", "true");
  await search.press("ArrowDown");
  await expect(page.getByRole("option", { selected: true })).toContainText("2317.TW");
  await search.press("Escape");
  await expect(search).toHaveAttribute("aria-expanded", "false");
  await expect(search).toBeFocused();

  const fubon = page.getByRole("tab", { name: "富邦 API" });
  await fubon.focus();
  await page.keyboard.press("ArrowRight");
  await expect(page.getByRole("tab", { name: "通知", selected: true })).toBeFocused();
  await expect(page.getByRole("tabpanel")).toContainText("通知設定");

  await page.goto("/app/audit-unknown");
  await expect(page.getByRole("heading", { name: "找不到這個頁面" })).toBeVisible();
  await page.getByRole("link", { name: "返回總覽" }).press("Enter");
  await expect(page).toHaveURL(/\/app\/overview(?:\/.*)?$/);
});
