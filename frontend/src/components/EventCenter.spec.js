import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import EventCenter from "./EventCenter.vue";

describe("EventCenter", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("keeps the BLS error visible with partial alternatives and distinguishes tentative dates", async () => {
    const sources = [
      { source: "bls", label: "BLS", status: "failed", error: "HTTP 403",
        next_scheduled_check_at: "2026-12-21T11:00:00Z",
        calendar_alternatives: [
          { source: "dol_bls", coverage: "公報下次發布時間",
            upcoming: [{series: "cpi", time: "2027-01-08T13:30:00Z"}] },
          { source: "omb_pfei", coverage: "預定日期",
            upcoming: [{series: "employment", date: "2027-01-08", time: null}] },
        ] },
      { source: "dol_bls", label: "美國勞工部", status: "available" },
      { source: "omb_pfei", label: "OMB", status: "available" },
    ];
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({ sources }) }));
    const wrapper = mount(EventCenter, { props: { currentTicker: "2330.TW" } });
    await flushPromises();
    const details = wrapper.find(".source-card").text();
    expect(details).toContain("HTTP 403");
    expect(details).toContain("美國勞工部");
    expect(details).toContain("21:30:00（台北）");
    expect(details).toContain("2027-01-08（美東預定日期）");
    wrapper.unmount();
  });

  it("emits a prefilled event reminder shortcut", async () => {
    const wrapper = mount(EventCenter, {
      props: {
        currentTicker: "AAPL",
        currentName: "Apple",
        calendarEvents: [],
        tickerEvents: [
          {
            title: "AAPL Earnings Call",
            event_type: "earnings",
            event_date: "2099-04-05",
            importance: "high",
          },
        ],
        tickerNews: [],
      },
    });

    await wrapper.find(".intel-btn.secondary").trigger("click");

    expect(wrapper.emitted("create-alert")[0][0]).toMatchObject({
      ticker: "AAPL",
      type: "event",
      condition: "within_days",
      event_type: "earnings",
      event_title: "AAPL Earnings Call",
      importance: "high",
      event_scope: "ticker",
      target_label: "Apple",
    });
  });
});
