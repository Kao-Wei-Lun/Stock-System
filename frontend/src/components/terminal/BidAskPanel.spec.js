import { mount } from "@vue/test-utils";
import { expect, it } from "vitest";
import BidAskPanel from "./BidAskPanel.vue";

it("treats placeholder prices as missing and uses genuine levels for the spread", async () => {
  const wrapper = mount(BidAskPanel, { props: { quote: { price: 39200, bid: null, ask: null, bids: [{ price: 0, size: 0 }] } } });
  expect(wrapper.get('[role="status"]').text()).toContain("未收到有效五檔");
  expect(wrapper.text()).not.toContain("0.00");
  await wrapper.setProps({ quote: { bids: [{ price: 39199, size: 4 }], asks: [{ price: 39201, size: 7 }] } });
  expect(wrapper.get(".book-spread").text()).toContain("價差 2.00");
  expect(wrapper.find('[role="status"]').exists()).toBe(false);
  wrapper.unmount();
});
