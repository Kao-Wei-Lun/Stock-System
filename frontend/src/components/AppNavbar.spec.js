import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import AppNavbar from "./AppNavbar.vue";

function createProps(overrides = {}) {
  return {
    workspacePage: "terminal",
    reviewTab: "journal",
    searchQuery: "",
    searchResults: [],
    searchOpen: false,
    timeframeOptions: [
      { tf: "1d", iv: "1m", label: "1m" },
      { tf: "1y", iv: "1d", label: "1Y" },
    ],
    currentPeriod: "1d",
    currentInterval: "1m",
    marketStatus: {
      nyseOpen: false,
      nasdaqOpen: false,
      tseOpen: true,
    },
    wsConnected: true,
    ...overrides,
  };
}

describe("AppNavbar", () => {
  it("exposes the command palette shortcut from search", async () => {
    const wrapper = mount(AppNavbar, { props: createProps() });

    expect(wrapper.find(".search-command-badge").exists()).toBe(true);
    await wrapper.find(".search-command-badge").trigger("click");

    expect(wrapper.emitted("open-command-palette")).toHaveLength(1);
  });

  it("adds workspace shortcut hints to navigation titles", () => {
    const wrapper = mount(AppNavbar, { props: createProps() });

    const titles = wrapper.findAll(".workspace-nav-btn").map((button) => button.attributes("title"));
    titles.forEach((title, index) => {
      expect(title).toContain(`Alt+${index + 1}`);
    });
  });

  it("shows a live quote badge when realtime data is active", () => {
    const wrapper = mount(AppNavbar, {
      props: createProps({
        activeQuote: {
          is_delayed: false,
          quote_type: "realtime",
          quote_timestamp: new Date().toISOString(),
        },
      }),
    });

    expect(wrapper.find(".quote-badge").classes()).toContain("live");
    expect(wrapper.text()).toContain("即時");
  });

  it("shows the fubon connection badge when a realtime account is connected", () => {
    const wrapper = mount(AppNavbar, {
      props: createProps({
        fubonStatus: "connected",
      }),
    });

    expect(wrapper.find(".fubon-badge").classes()).toContain("connected");
    expect(wrapper.text()).toContain("富邦已連線");
    expect(wrapper.find(".quote-badge").classes()).not.toContain("live");
  });

  it("keeps a live feed connection separate from a stale quote", () => {
    const wrapper = mount(AppNavbar, {
      props: createProps({
        fubonStatus: "connected",
        activeQuote: {
          is_delayed: false,
          quote_timestamp: new Date(Date.now() - 180_000).toISOString(),
          freshness_status: "current",
        },
      }),
    });

    expect(wrapper.find(".fubon-badge").classes()).toContain("connected");
    expect(wrapper.find(".quote-badge").classes()).not.toContain("live");
    expect(wrapper.find(".quote-badge").text()).toContain("報價較舊");
  });

  it("selects the active autocomplete option and dismisses suggestions with Escape", async () => {
    const candidates = [{ ticker: "2317.TW", name: "鴻海" }, { ticker: "2330.TW", name: "台積電" }];
    const wrapper = mount(AppNavbar, { props: createProps({ searchOpen: true, searchResults: candidates }) });
    const input = wrapper.get('[role="combobox"]');
    await input.trigger("keydown", { key: "ArrowDown" });
    expect(input.attributes("aria-activedescendant")).toBe(wrapper.get('[aria-selected="true"]').attributes("id"));
    await input.trigger("keydown", { key: "Enter" });
    expect(wrapper.emitted("select-search-result")).toEqual([[candidates[0]]]);
    await input.trigger("keydown", { key: "Escape" });
    expect(wrapper.emitted("close-search")).toHaveLength(1);
  });

  it("shows background account warmup progress without blocking navigation", () => {
    const wrapper = mount(AppNavbar, {
      props: createProps({
        fubonStatus: "connecting",
        fubonProgress: { connected: 2, configured: 5 },
      }),
    });

    expect(wrapper.find(".fubon-badge").classes()).toContain("connecting");
    expect(wrapper.text()).toContain("連線中 2/5");
  });

  it("shows futopt search result tags in the navbar dropdown", () => {
    const wrapper = mount(AppNavbar, {
      props: createProps({
        searchOpen: true,
        searchResults: [
          {
            ticker: "TXO20000E4",
            name: "臺指選擇權20000買權04",
            asset_class: "futopt",
            instrument_type: "option",
            exchange: "TAIFEX",
          },
        ],
      }),
    });

    expect(wrapper.text()).toContain("選擇權");
    expect(wrapper.text()).toContain("TAIFEX");
  });
});
