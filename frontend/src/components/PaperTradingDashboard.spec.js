import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import PaperTradingDashboard from "./PaperTradingDashboard.vue";

function jsonResponse(payload, { ok = true, status = 200 } = {}) {
  return Promise.resolve({
    ok,
    status,
    json: () => Promise.resolve(payload),
  });
}

function mountDashboard() {
  return mount(PaperTradingDashboard, {
    global: {
      mocks: { $router: { push: vi.fn() } },
      stubs: { FuturesRiskSizerPanel: true },
    },
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("PaperTradingDashboard resilient loading", () => {
  it("shows Taipei roster check time, disables duplicate starts and lets the user cancel", async () => {
    let waiting = true;
    const roster_recovery = { phase: "waiting", attempts: 2, next_check_at: "2026-12-22T23:21:10Z" };
    const api = vi.fn(url => {
      if (String(url).endsWith("/bots")) return jsonResponse({ items: [{
        id: 17, name: "TMF", mode: "realtime", strategy_config: {},
        ...(waiting ? { status: "waiting", roster_recovery } : { status: "stopped" }),
      }] });
      if (String(url).endsWith("/bots/17/state")) return jsonResponse({ bot_id: 17, status: "waiting", roster_recovery });
      if (String(url).endsWith("/bots/17/stop")) {
        waiting = false;
        return jsonResponse({ bot_id: 17, status: "stopped" });
      }
      return jsonResponse({ items: [] });
    });
    vi.stubGlobal("fetch", api);
    const wrapper = mountDashboard();
    const button = name => wrapper.findAll("button").find(b => b.text() === name);
    try {
      await flushPromises();
      await button("Bot 管理").trigger("click");
      expect(wrapper.text()).toContain("1 個等待名冊");
      expect(wrapper.text()).toContain("富邦近月合約名冊暫缺");
      expect(wrapper.text()).toContain("下次檢查 07:21:10（台北）");
      expect(button("啟動")).toBeUndefined();
      expect(button("啟動全部 (0)").element.disabled).toBe(true);
      expect(button("刪除").element.disabled).toBe(true);
      await button("狀態").trigger("click");
      await flushPromises();
      expect(wrapper.text()).toContain("Bot 17 正在等待");
      expect(wrapper.text()).toContain("已檢查 2 次");
      expect(wrapper.find(".pt-live-dot").exists()).toBe(false);
      await button("取消等待").trigger("click");
      await flushPromises();
      expect(api).toHaveBeenCalledWith("/api/paper-trading/bots/17/stop", expect.objectContaining({ method: "POST" }));
      expect(wrapper.text()).toContain("已停止");
      expect(wrapper.text()).not.toContain("下次檢查");
      expect(button("啟動全部 (1)").element.disabled).toBe(false);
    } finally {
      wrapper.unmount();
    }
  });

  it("lists all four hourly modes and shows the completed-hour direction", async () => {
    const strategy_config = { strategy_type: "tmf_hourly_15m_confirm" };
    vi.stubGlobal("fetch", vi.fn(url => {
      if (String(url).endsWith("/bots")) return jsonResponse({ items: [
        { id: 18, name: "C", status: "running", mode: "realtime", strategy_config },
      ] });
      if (String(url).endsWith("/bots/18/state")) return jsonResponse({
        bot_id: 18, status: "running", strategy_config, account: {},
        hourly_pullback: { day: "2026-12-07", message: "等待 15 分 K 回檔", direction: "short", mid: 40001 },
      });
      return jsonResponse({ items: [] });
    }));
    const wrapper = mountDashboard();
    await flushPromises();
    await wrapper.findAll("button").find(b => b.text() === "Bot 管理").trigger("click");
    for (const letter of "CDEF") expect(wrapper.text()).toContain("多週期 " + letter);
    await wrapper.findAll("button").find(b => b.text() === "狀態").trigger("click");
    await flushPromises();
    const summary = wrapper.get('[data-testid="hourly-state"]').text();
    expect(summary).toContain("偏空");
    expect(summary).toContain("40001");
    expect(summary).toContain("13:30");
    wrapper.unmount();
  });
  it("shows independent day trend variants and the completed-minute status", async () => {
    const strategy_config = { strategy_type: "tmf_day_trend_atr_v1" };
    vi.stubGlobal("fetch", vi.fn(url => {
      if (String(url).endsWith("/bots")) return jsonResponse({ items: [
        { id: 9, name: "B", status: "running", mode: "realtime", strategy_config },
      ] });
      if (String(url).endsWith("/bots/9/state")) return jsonResponse({
        bot_id: 9, status: "running", strategy_config, account: {},
        latest_realtime_bar: { time: "2026-12-07T09:30:00+08:00" },
        day_trend: { day: "2026-12-07", message: "當日不補單", history_days: ["1","2","3","4","5"],
          features: { regime: "shock", atr: 105.71 }, stop_points: 159 },
      });
      return jsonResponse({ items: [] });
    }));
    const wrapper = mountDashboard();
    await flushPromises();
    await wrapper.findAll("button").find(b => b.text() === "Bot 管理").trigger("click");
    expect(wrapper.text()).toContain("日盤趨勢 A");
    expect(wrapper.text()).toContain("日盤趨勢 B");
    await wrapper.findAll("button").find(b => b.text() === "狀態").trigger("click");
    await flushPromises();
    const summary = wrapper.get('[data-testid="day-trend-state"]').text();
    expect(summary).toContain("劇烈波動");
    expect(summary).toContain("159 點");
    expect(summary).toContain("2026-12-07 09:30");
    wrapper.unmount();
  });
  it('labels reset performance and lets the user stop pending recovery', async () => {
    vi.stubGlobal('fetch',vi.fn(url => String(url).endsWith('/bots')
      ? jsonResponse({items:[{id:4,name:'TMF',status:'stopped',mode:'realtime',recovery_policy:'restart_experiment',
        recovery:{generation:1,phase:'ready',notice:'資金、交易與績效重新起算'},strategy_config:{}}]})
      : jsonResponse({items:[]})));
    const wrapper=mountDashboard();await flushPromises();
    await wrapper.findAll('button').find(button=>button.text()==='Bot 管理').trigger('click');
    expect(wrapper.text()).toContain('缺口恢復第 1 輪');
    expect(wrapper.text()).toContain('資金、交易與績效重新起算');
    expect(wrapper.findAll('button').some(button=>button.text()==='停止')).toBe(true);
    wrapper.unmount();
  });
  it("loads persisted sections without automatically calling the margin provider", async () => {
    const requests = [];
    vi.stubGlobal("fetch", vi.fn((url) => {
      requests.push(String(url));
      if (String(url).endsWith("/accounts")) {
        return jsonResponse({
          items: [{
            id: 4,
            name: "TMF 模擬帳戶",
            product_symbol: "TMF",
            initial_margin_per_contract: 28900,
            margin_last_success_at: "2026-07-22 09:00:00",
            risk_config: {},
          }],
        });
      }
      if (String(url).endsWith("/bots")) return jsonResponse({ items: [] });
      if (String(url).endsWith("/replay/runs")) return jsonResponse({ items: [] });
      if (String(url).endsWith("/risk/position-size")) {
        return jsonResponse({ sizing: { addable_contracts: 1, limiting_factor: "margin" } });
      }
      return jsonResponse({});
    }));

    const wrapper = mountDashboard();
    await flushPromises();

    expect(wrapper.get('[data-testid="simulation-safety-notice"]').text()).toContain("不會送出任何真實委託");
    expect(wrapper.get('[data-paper-section="accounts"]').exists()).toBe(true);
    expect(wrapper.get('[data-testid="margin-fallback"]').text()).toContain("資料庫保存值");
    expect(requests.some((url) => url.endsWith("/accounts/margin/estimate"))).toBe(false);
    expect(wrapper.text()).toContain("最後成功");
    expect(wrapper.text()).toContain("28,900");
    wrapper.unmount();
  });

  it("shows an actionable account loading error instead of swallowing it", async () => {
    vi.stubGlobal("fetch", vi.fn((url) => {
      if (String(url).endsWith("/accounts")) {
        return jsonResponse({ detail: "database unavailable" }, { ok: false, status: 503 });
      }
      if (String(url).endsWith("/bots") || String(url).endsWith("/replay/runs")) {
        return jsonResponse({ items: [] });
      }
      return jsonResponse({ sizing: {} });
    }));

    const wrapper = mountDashboard();
    await flushPromises();

    expect(wrapper.get('[data-testid="accounts-error"]').text()).toContain("database unavailable");
    expect(wrapper.get('[data-testid="accounts-error"] button').text()).toBe("重試");
    wrapper.unmount();
  });

  it("keeps replay history visible when the margin provider is degraded", async () => {
    let failMargin = false;
    vi.stubGlobal("fetch", vi.fn((url) => {
      if (String(url).endsWith("/accounts")) {
        return jsonResponse({
          items: [{
            id: 4,
            name: "TMF 模擬帳戶",
            product_symbol: "TMF",
            initial_margin_per_contract: 28900,
            risk_config: {},
          }],
        });
      }
      if (String(url).endsWith("/bots")) return jsonResponse({ items: [] });
      if (String(url).endsWith("/replay/runs")) {
        return jsonResponse({
          items: [{
            id: 12,
            start_date: "2026-07-01",
            end_date: "2026-07-02",
            trade_count: 3,
            total_return_pct: 1.2,
            max_drawdown_pct: 0.4,
            win_rate_pct: 66.7,
          }],
        });
      }
      if (String(url).endsWith("/accounts/margin/estimate") && failMargin) {
        return jsonResponse({ detail: "provider disconnected" }, { ok: false, status: 503 });
      }
      return jsonResponse({ sizing: {} });
    }));

    const wrapper = mountDashboard();
    await flushPromises();
    failMargin = true;
    const marginButton = wrapper.findAll("button").find((button) => button.text().includes("預查保證金"));
    await marginButton.trigger("click");
    await flushPromises();

    expect(wrapper.get('[data-testid="margin-error"]').text()).toContain("provider disconnected");
    await wrapper.findAll(".pt-tab").find((tab) => tab.text().includes("歷史回放")).trigger("click");
    expect(wrapper.text()).toContain("2026-07-01 ~ 2026-07-02");
    wrapper.unmount();
  });
});
