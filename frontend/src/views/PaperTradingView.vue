<template>
  <div class="paper-trading-page">
    <PaperTradingDashboard @return-to-workspace="returnToWorkspace" />
  </div>
</template>

<script setup>
import { useRouter } from "vue-router";
import PaperTradingDashboard from "../components/PaperTradingDashboard.vue";

const router = useRouter();

function returnToWorkspace() {
  if (window.history.state?.enteredFromWorkspace && window.history.state?.back) {
    router.back();
  } else {
    void router.replace({ name: "overview" });
  }
}
</script>

<style scoped>
.paper-trading-page {
  min-height: 100vh;
  height: 100vh;
  overflow-y: auto;
  background: linear-gradient(135deg, #080c13 0%, #0d1520 50%, #0a1018 100%);
  color: #e6f1ff;
}
</style>
