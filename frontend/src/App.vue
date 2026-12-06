<template>
  <div class="app-shell">
    <aside class="app-side">
      <h1 class="app-title">签名网关</h1>
      <nav class="nav-list">
        <RouterLink v-for="item in navItems" :key="item.path" :to="item.path" class="nav-item">
          {{ item.label }}
        </RouterLink>
      </nav>
    </aside>
    <main class="app-main">
      <header class="app-head">
        <span class="head-desc">接收签名请求并按证书类型分配签名通道，核验签名结果、记录操作审计和证书轮换。</span>
      </header>
      <RouterView :key="$route.path" />
    </main>
  </div>
</template>

<script setup lang="ts">
const navItems = [{ label: "运营概览", path: "/" }, { label: "证书管理", path: "/certificate" }, { label: "签名通道", path: "/channel" }, { label: "签名请求", path: "/request" }, { label: "签名结果", path: "/result" }, { label: "轮换策略", path: "/rotate" }, { label: "审计记录", path: "/audit" }, { label: "证书吊销", path: "/revoke" }, { label: "签名策略", path: "/policy" }, { label: "频率限制", path: "/throttle" }, { label: "时间戳服务", path: "/timestamp" }, { label: "批量签名", path: "/batch_sign" }, { label: "证书链", path: "/chain" }, { label: "在线验证", path: "/ocsp" }, { label: "加密机状态", path: "/hsm" }, { label: "密钥备份", path: "/backup" }, { label: "租户隔离", path: "/tenant" }, { label: "异常告警", path: "/alert" }, { label: "批量签章", path: "/batch" }, { label: "链上存证", path: "/notarize" }, { label: "额度管理", path: "/limit" }, { label: "额度日结", path: "/settlement" }]
</script>
