import { describe, expect, it, vi } from "vitest";
import { createDashboardScreener } from "./dashboardScreener";

const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; };

describe("screener request coordination", () => {
  it("shares duplicate submissions and keeps loading until the result arrives", async () => {
    const work = deferred();
    const dashboardApi = { runScreener: vi.fn(() => work.promise) };
    const screen = createDashboardScreener({ dashboardApi, pushNotification: vi.fn() });
    const first = screen.runScreener();
    expect(screen.runScreener()).toBe(first);
    expect(dashboardApi.runScreener).toHaveBeenCalledTimes(1);
    expect(screen.screenerLoading.value).toBe(true);
    work.resolve({ total: 2, items: [] });
    await first;
    expect(screen.screenerResults.value.total).toBe(2);
    expect(screen.screenerLoading.value).toBe(false);
  });

  it("runs only the latest queued filters and does not display superseded results", async () => {
    const first = deferred(), next = deferred();
    const dashboardApi = { runScreener: vi.fn().mockReturnValueOnce(first.promise).mockReturnValueOnce(next.promise) };
    const screen = createDashboardScreener({ dashboardApi, pushNotification: vi.fn() });
    const work = screen.runScreener();
    screen.updateScreenerFilter("market", "TW"); screen.runScreener();
    screen.updateScreenerFilter("market", "US"); screen.runScreener();
    first.resolve({ total: 99, items: [] });
    await Promise.resolve();
    expect(screen.screenerResults.value.total).toBe(0);
    expect(dashboardApi.runScreener.mock.calls[1][0].filters.market).toBe("US");
    next.resolve({ total: 3, items: [] }); await work;
    expect(screen.screenerResults.value.total).toBe(3);
    expect(dashboardApi.runScreener).toHaveBeenCalledTimes(2);
  });

  it("preserves existing results and describes a timeout clearly", async () => {
    const pushNotification = vi.fn();
    const dashboardApi = { runScreener: vi.fn().mockRejectedValue({ code: "QV_API_TIMEOUT" }) };
    const screen = createDashboardScreener({ dashboardApi, pushNotification });
    screen.screenerResults.value = { total: 4, items: [] };
    await screen.runScreener();
    expect(screen.screenerResults.value.total).toBe(4);
    expect(pushNotification.mock.calls[0][0].msg).toContain("原有結果已保留");
    expect(screen.screenerLoading.value).toBe(false);
  });
});
