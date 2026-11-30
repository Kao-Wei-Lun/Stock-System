<template>
  <main class="not-found">
    <h1>找不到這個頁面</h1>
    <p>請從總覽重新開啟需要的工作區。</p>
    <RouterLink :to="{ name: 'overview' }" replace>返回總覽</RouterLink>
  </main>
</template>

<style scoped>
.not-found {
  display: grid;
  justify-items: start;
  align-content: center;
  gap: 12px;
  min-height: 100dvh;
  width: min(580px, 100%);
  padding: 24px;
  margin: auto;
}

.not-found a {
  padding: 10px 14px;
  border: 1px solid #476587;
  border-radius: 8px;
  background: #142136;
  color: #d4e7ff;
}
</style>
