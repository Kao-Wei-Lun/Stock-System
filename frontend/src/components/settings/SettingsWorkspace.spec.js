import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";

import SettingsWorkspace from "./SettingsWorkspace.vue";

describe("SettingsWorkspace", () => {
  it("selects system health when opening the incident link and handles changed queries", async () => {
    const router = createRouter({ history: createMemoryHistory(), routes: [
      { path: "/settings", component: SettingsWorkspace },
    ] });
    await router.push("/settings?tab=system");
    const wrapper = mount(SettingsWorkspace, {
      global: { plugins: [router], stubs: { FubonAccountsPanel: true, SystemHealthPanel: true } },
    });
    expect(wrapper.get('[role="tab"][aria-selected="true"]').text()).toBe("系統");
    expect(wrapper.find("system-health-panel-stub").exists()).toBe(true);

    await router.push("/settings?tab=invalid");
    await flushPromises();
    expect(wrapper.get('[role="tab"][aria-selected="true"]').text()).toBe("富邦 API");
    await router.push("/settings?tab=system");
    await flushPromises();
    expect(wrapper.get('[role="tab"][aria-selected="true"]').text()).toBe("系統");
    wrapper.unmount();
  });
});
