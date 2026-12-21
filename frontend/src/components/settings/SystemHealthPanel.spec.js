import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { dashboardApi } from "../../api/dashboardApi";
import { getOperationalMetricsHistory, getOperationalStatus } from "../../api/operationalMetricsApi";
import SystemHealthPanel from "./SystemHealthPanel.vue";

vi.mock("../../api/dashboardApi", () => ({
  dashboardApi: {
    getSystemDataQuality: vi.fn(),
  },
}));
vi.mock("../../api/operationalMetricsApi", () => ({
  getOperationalMetricsHistory: vi.fn(),
  getOperationalStatus: vi.fn(),
}));

function snapshot() {
  return {
    status: "warning",
    generated_at: "2026-07-22T04:00:00+00:00",
    summary: {
      healthy_count: 4,
      idle_count: 1,
      warning_count: 2,
      error_count: 0,
    },
    issues: [
      { component: "watchlist", status: "warning", message: "觀察池存在過期或缺少行情" },
    ],
    components: {
      database: { status: "healthy", label: "MySQL 可用", connected: true, latency_ms: 1.5 },
      backups: {
        status: "healthy", label: "資料庫備份在有效期限內", scope: "critical",
        created_at: "2026-07-22T01:00:00+00:00", age_hours: 3, size_bytes: 1048576,
      },
      watchlist: {
        status: "warning",
        label: "觀察池存在過期或缺少行情",
        ticker_count: 2,
        current_count: 1,
        stale_count: 1,
        stale_items: [{ ticker: "AAPL", is_stale: true, data_timestamp: "2026-07-01T00:00:00+00:00" }],
      },
    },
  };
}

describe("SystemHealthPanel", () => {
  beforeEach(() => {
    getOperationalStatus.mockResolvedValue({});
  });

  it("separates failed paper bots from inactive or recovering bots", async () => {
    const data = snapshot();
    data.components.paper_bots = {
      status: "warning", label: "有 3 個模擬 Bot 發生錯誤",
      counts: { running: 15, error: 3, waiting: 2, inactive: 1 },
    };
    dashboardApi.getSystemDataQuality.mockResolvedValue(data);
    getOperationalMetricsHistory.mockResolvedValue({ points: [] });
    const wrapper = mount(SystemHealthPanel);
    await flushPromises();
    for (const label of ["模擬交易 Bot", "有 3 個模擬 Bot", "等待續接", "未啟動", "運行中"]) {
      expect(wrapper.text()).toContain(label);
    }
    wrapper.unmount();
  });

  it('shows archive limits, independent telemetry and actionable capacity failure', async () => {
    const data = snapshot();
    data.components.flow_storage = { status: 'error', label: '封存需處理', reason: 'archive_budget_reached',
      used_bytes: 64 * 1024 ** 3, budget_bytes: 64 * 1024 ** 3, usage_pct: 100,
      by_category: { capital_flow: 60 * 1024 ** 3 }, telemetry: { status: 'healthy', used_bytes: 0, budget_bytes: 1024 ** 3 },
      maintenance: { status: 'error', error: 'archive_copy_conflict', remaining_files: 12 } };
    dashboardApi.getSystemDataQuality.mockResolvedValue(data);
    getOperationalMetricsHistory.mockResolvedValue({ points: [] });
    const wrapper = mount(SystemHealthPanel); await flushPromises();
    expect(wrapper.text()).toContain('行情封存容量');
    expect(wrapper.text()).toContain('64.00 / 64.00 GiB');
    expect(wrapper.text()).toContain('封存配額已滿');
    expect(wrapper.text()).toContain('成交活躍度：60.00 GiB');
    expect(wrapper.text()).toContain('待壓縮 12 檔');
    expect(wrapper.text()).toContain('原件保留');
    expect(wrapper.text()).toContain('限速監控獨立配額');
    wrapper.unmount();
  });
  it("shows dated denominator exclusions and unresolved symbols separately", async () => {
    const data = snapshot();
    data.components.stock_report_data = {
      status: 'warning', label: '普通股日報資料或官方狀態來源待核對', target_date: '2026-10-15',
      universe_count: 100, required_traded_count: 97, latest_covered_count: 96,
      report_ready_coverage_pct: 98.97, latest_coverage_pct: 96,
      exclusion_counts: { delisted: 1, suspended: 2 }, unresolved_tickers: ['1234.TW'],
      source_issues: ['twse_halts'],
      exclusions: [{ ticker: '5678.TW', label: '已終止上市櫃', effective_from: '2026-10-01', source: 'twse_delisted' }],
    };
    dashboardApi.getSystemDataQuality.mockResolvedValue(data);
    getOperationalMetricsHistory.mockResolvedValue({ points: [] });
    const wrapper = mount(SystemHealthPanel);
    await flushPromises();
    for (const text of ['2026-10-15', '96 / 97', '98.97% / 96%', '5678.TW', '1234.TW', '仍計入分母', 'twse_halts']) {
      expect(wrapper.text()).toContain(text);
    }
    expect(wrapper.findAll('details')).toHaveLength(2);
    wrapper.unmount();
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it("renders the unified health snapshot and stale symbols", async () => {
    dashboardApi.getSystemDataQuality.mockResolvedValue(snapshot());
    getOperationalMetricsHistory.mockResolvedValue({
      point_count: 2,
      points: [
        {
          api: { p95_ms: 12 },
          database: { wait_p95_ms: 2 },
          realtime: { broadcast_p95_ms: 4 },
          freshness: { stale_ticker_count: 3 },
        },
        {
          api: { p95_ms: 8 },
          database: { wait_p95_ms: 1 },
          realtime: { broadcast_p95_ms: 3 },
          freshness: { stale_ticker_count: 1 },
        },
      ],
    });

    const wrapper = mount(SystemHealthPanel);
    await flushPromises();

    expect(wrapper.text()).toContain("系統與資料品質");
    expect(wrapper.text()).toContain("需注意");
    expect(wrapper.text()).toContain("觀察池行情");
    expect(wrapper.text()).toContain("重要資料");
    expect(wrapper.text()).toContain("1.00 MB");
    expect(wrapper.text()).toContain("AAPL · 已過期");
    expect(wrapper.text()).toContain("最近 24 小時");
    expect(wrapper.text()).toContain("API P95");
    expect(wrapper.text()).toContain("8.0 ms");
    expect(wrapper.findAll(".trend-card")).toHaveLength(4);
    expect(dashboardApi.getSystemDataQuality).toHaveBeenCalledTimes(1);
    expect(getOperationalMetricsHistory).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it("allows a manual refresh and keeps errors visible", async () => {
    dashboardApi.getSystemDataQuality
      .mockResolvedValueOnce(snapshot())
      .mockRejectedValueOnce(new Error("後端暫時無法連線"));
    getOperationalMetricsHistory.mockResolvedValue({ point_count: 0, points: [] });

    const wrapper = mount(SystemHealthPanel);
    await flushPromises();
    await wrapper.get('[data-testid="refresh-health"]').trigger("click");
    await flushPromises();

    expect(dashboardApi.getSystemDataQuality).toHaveBeenCalledTimes(2);
    expect(wrapper.get('[role="alert"]').text()).toBe("後端暫時無法連線");
    wrapper.unmount();
  });

  it("keeps health visible when the optional trend history is unavailable", async () => {
    dashboardApi.getSystemDataQuality.mockResolvedValue(snapshot());
    getOperationalMetricsHistory.mockRejectedValue(new Error("趨勢暫時不可用"));

    const wrapper = mount(SystemHealthPanel);
    await flushPromises();

    expect(wrapper.text()).toContain("MySQL 可用");
    expect(wrapper.get('[data-testid="history-error"]').text()).toBe("趨勢暫時不可用");
    expect(wrapper.find('[role="alert"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("shows automatic and manual handling, watchdog times and recovered incidents", async () => {
    dashboardApi.getSystemDataQuality.mockResolvedValue(snapshot());
    getOperationalMetricsHistory.mockResolvedValue({ points: [] });
    getOperationalStatus.mockResolvedValue({
      watchdog: { status: "recovering", checked_at: "2026-11-30T08:05:00Z", last_detected_at: "2026-11-30T08:04:00Z",
        last_recovered_at: "2026-11-30T04:36:00Z", message: "等待監管程序確認服務" },
      incidents: { status: "monitoring", checked_at: "2026-11-30T08:03:00Z", active: [
        { id: "scheduler", action: "automatic", title: "行情排程中斷", message: "連續失敗 3 次", action_detail: "等待既有排程重試",
          first_seen_at: "2026-11-30T08:00:00Z", last_seen_at: "2026-11-30T08:02:00Z" },
        { id: "storage", action: "manual", title: "封存容量不足", action_detail: "請檢查磁碟剩餘空間", level: "error" },
      ], recent: [{ id: "fubon", title: "行情連線異常", recovered_at: "2026-11-30T04:36:00Z" }] },
    });

    const wrapper = mount(SystemHealthPanel);
    await flushPromises();
    const panel = wrapper.get('[aria-label="故障偵測與復原"]');
    expect(panel.text()).toContain("2 件待處理");
    expect(panel.text()).toContain("自動復原中");
    expect(panel.text()).toContain("16:04:00");
    expect(panel.text()).toContain("12:36:00");
    const [automatic, manual] = panel.get('[aria-label="待處理事件"]').findAll("li");
    expect(automatic.text()).toContain("自動處理");
    expect(automatic.text()).toContain("等待既有排程重試");
    expect(manual.text()).toContain("需人工處理");
    expect(manual.text()).toContain("請檢查磁碟剩餘空間");
    expect(panel.get("details").text()).toContain("已恢復");
    wrapper.unmount();
  });

  it("shows recent incidents while data-quality checks are still pending and labels cached results on failure", async () => {
    let resolveDataQuality;
    const pending = new Promise(resolve => { resolveDataQuality = resolve; });
    dashboardApi.getSystemDataQuality.mockReturnValueOnce(pending).mockResolvedValueOnce(snapshot());
    getOperationalMetricsHistory.mockResolvedValue({ points: [] });
    getOperationalStatus.mockResolvedValueOnce({
      incidents: { status: "monitoring", checked_at: "2026-11-30T08:03:00Z", active: [], recent: [] },
      watchdog: { status: "healthy" },
    }).mockRejectedValueOnce(new Error("暫時無法連線"));

    const wrapper = mount(SystemHealthPanel);
    await flushPromises();
    const panel = wrapper.get('[aria-label="故障偵測與復原"]');
    expect(panel.text()).toContain("無未結案事件");
    expect(wrapper.text()).toContain("正在讀取系統狀態");
    resolveDataQuality(snapshot());
    await flushPromises();
    await wrapper.get('[data-testid="refresh-health"]').trigger("click");
    await flushPromises();
    expect(panel.text()).toContain("以下為上次結果");
    expect(panel.text()).not.toContain("無未結案事件");
    expect(panel.text()).toContain("監管正常");
    expect(wrapper.text()).toContain("MySQL 可用");
    wrapper.unmount();
  });

  it("does not claim all is well before either monitoring source has evidence", async () => {
    dashboardApi.getSystemDataQuality.mockResolvedValue(snapshot());
    getOperationalMetricsHistory.mockResolvedValue({ points: [] });
    getOperationalStatus.mockResolvedValue({ incidents: { status: "waiting", active: [], recent: [] }, watchdog: { status: "unavailable" } });

    const wrapper = mount(SystemHealthPanel);
    await flushPromises();
    const panel = wrapper.get('[aria-label="故障偵測與復原"]');
    expect(panel.text()).toContain("狀態無法確認");
    expect(panel.text()).toContain("尚無檢查紀錄");
    expect(panel.text()).not.toContain("無未結案事件");
    wrapper.unmount();
  });
});
