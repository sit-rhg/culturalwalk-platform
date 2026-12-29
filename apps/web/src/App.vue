<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { RouterLink, RouterView, useRoute } from 'vue-router'

import { preloadAmap } from '@/modules/route-map/amap-loader'
import { NAV_TABS, type NavKey } from '@/shared/nav'
import { canModerate, currentUser, isLoggedIn } from '@/shared/session'
import Icon, { type IconName } from '@/shared/ui/Icon.vue'

// 全站壳：56px 顶部导航栏 + 移动端底部 5 tab。
// 高亮哪个 tab 由路由 meta.nav 决定，且整站仅主导航带有 aria-current="page"。
const route = useRoute()
const activeKey = computed(() => route.meta.nav ?? null)
const initial = computed(() => {
  const name = currentUser.value?.username?.trim()
  return name ? name.slice(0, 1).toUpperCase() : 'U'
})

const TAB_ICONS: Record<NavKey, IconName> = {
  browse: 'map',
  planner: 'sparkles',
  authoring: 'route',
  submit: 'layers',
  me: 'user',
}

onMounted(() => {
  // 应用启动时若配置了高德 Key，后台静默预热高德 JS SDK，避免进详情/规划页时再等脚本下载
  void preloadAmap()
})
</script>

<template>
  <div class="shell">
    <header class="topbar">
      <div class="container topbar-inner">
        <RouterLink to="/" custom v-slot="{ href, navigate }">
          <a :href="href" class="brand" @click="navigate">
            <span class="brand-mark" aria-hidden="true">
              <Icon name="route" :size="16" />
            </span>
            <span class="brand-copy">
              <strong class="brand-name">文化行走</strong>
              <span class="brand-sub">长沙 · Urban Guides</span>
            </span>
          </a>
        </RouterLink>

        <nav class="tabbar" aria-label="主导航">
          <RouterLink
            v-for="tab in NAV_TABS"
            :key="tab.key"
            :to="tab.to"
            class="tab"
            :class="{ active: activeKey === tab.key }"
            :aria-current="activeKey === tab.key ? 'page' : undefined"
          >
            <Icon :name="TAB_ICONS[tab.key]" :size="16" class="tab-icon" />
            <span>{{ tab.label }}</span>
          </RouterLink>
        </nav>

        <div class="topbar-right">
          <RouterLink v-if="canModerate" to="/admin" custom v-slot="{ href, navigate }">
            <a :href="href" class="admin-pill" @click="navigate">管理台</a>
          </RouterLink>

          <RouterLink v-if="isLoggedIn" to="/me" custom v-slot="{ href, navigate }">
            <a :href="href" class="avatar-btn" aria-label="个人主页" @click="navigate">
              {{ initial }}
            </a>
          </RouterLink>

          <RouterLink v-else to="/login" custom v-slot="{ href, navigate }">
            <a :href="href" class="btn small login-pill" @click="navigate">登录</a>
          </RouterLink>
        </div>
      </div>
    </header>

    <main class="page">
      <div class="container page-inner">
        <RouterView v-slot="{ Component, route: viewRoute }">
          <Transition name="page-fade" mode="out-in">
            <div v-if="Component" :key="viewRoute.path" class="page-view">
              <component :is="Component" />
            </div>
          </Transition>
        </RouterView>
      </div>
    </main>
  </div>
</template>

<style scoped>
.shell {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
}

.topbar {
  position: sticky;
  top: 0;
  z-index: 40;
  height: 56px;
  background: var(--surface);
  border-bottom: 1px solid var(--line-soft);
}

@media (min-width: 900px) {
  .topbar {
    background: rgba(255, 255, 255, 0.78);
    backdrop-filter: saturate(180%) blur(14px);
    -webkit-backdrop-filter: saturate(180%) blur(14px);
  }
}

.topbar-inner {
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}

.brand {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  flex-shrink: 0;
}

.brand-mark {
  width: 32px;
  height: 32px;
  border-radius: 9px;
  background: linear-gradient(135deg, #2563eb, #1d4ed8);
  color: #fff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  box-shadow: 0 4px 10px -4px rgba(37, 99, 235, 0.55);
}

.brand-copy {
  display: flex;
  flex-direction: column;
  line-height: 1.15;
}

.brand-name {
  font-size: 15px;
  font-weight: 700;
  color: var(--ink);
  letter-spacing: -0.01em;
}

.brand-sub {
  font-size: 11px;
  color: var(--muted);
  font-weight: 500;
}

.tabbar {
  display: flex;
  align-items: center;
  gap: 4px;
}

.tab {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 6px 13px;
  border-radius: 999px;
  font-size: 13.5px;
  font-weight: 500;
  color: var(--ink-2);
  transition:
    background-color 140ms ease,
    color 140ms ease;
}

.tab:hover {
  color: var(--ink);
  background: rgba(15, 23, 42, 0.045);
}

.tab.active {
  background: var(--brand-soft);
  color: var(--brand);
  font-weight: 600;
}

.tab-icon {
  opacity: 0.85;
}

.topbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.admin-pill {
  display: inline-flex;
  align-items: center;
  height: 30px;
  padding: 0 11px;
  border-radius: 999px;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--ink-2);
  background: #f1f5f9;
  border: 1px solid var(--line);
  transition:
    color 140ms ease,
    border-color 140ms ease,
    background-color 140ms ease;
}

.admin-pill:hover {
  color: var(--brand);
  border-color: rgba(37, 99, 235, 0.35);
  background: var(--brand-soft);
}

.avatar-btn {
  width: 32px;
  height: 32px;
  border-radius: 999px;
  background: var(--night);
  color: #fff;
  font-size: 13px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  box-shadow: 0 2px 6px rgba(15, 23, 42, 0.16);
  transition: transform 140ms ease, background-color 140ms ease;
}

.avatar-btn:hover {
  background: var(--brand);
  transform: translateY(-1px);
}

.login-pill {
  height: 32px;
  padding: 0 14px;
  border-radius: 999px;
  background: transparent;
  color: var(--ink);
  font-weight: 600;
  border: 1px solid #cfd6df;
}

.login-pill:hover {
  background: #f5f7fa;
  border-color: #cfd6df;
  color: var(--ink);
}

.page {
  flex: 1;
  padding: 18px 0 36px;
  min-width: 0;
}

.page-inner {
  min-width: 0;
  overflow-wrap: anywhere;
}

.page-view {
  min-width: 0;
}

.page-fade-enter-active {
  transition:
    opacity 180ms cubic-bezier(0.22, 1, 0.36, 1),
    transform 180ms cubic-bezier(0.22, 1, 0.36, 1);
}

.page-fade-leave-active {
  transition:
    opacity 110ms ease-in,
    transform 110ms ease-in;
}

.page-fade-enter-from {
  opacity: 0;
  transform: translateY(6px);
}

.page-fade-leave-to {
  opacity: 0;
  transform: translateY(-3px);
}

@media (prefers-reduced-motion: reduce) {
  .page-fade-enter-active,
  .page-fade-leave-active {
    transition: none;
  }

  .page-fade-enter-from,
  .page-fade-leave-to {
    transform: none;
  }
}

@media (max-width: 899px) {
  .brand-sub {
    display: none;
  }

  .admin-pill {
    padding: 0 9px;
    font-size: 12px;
  }

  .tabbar {
    position: fixed;
    inset: auto 0 0 0;
    z-index: 45;
    display: grid;
    grid-template-columns: repeat(5, 1fr);
    gap: 0;
    height: calc(58px + env(safe-area-inset-bottom));
    padding: 4px 4px env(safe-area-inset-bottom);
    background: var(--surface);
    border-top: 1px solid var(--line);
    box-shadow: 0 -4px 16px -8px rgba(15, 23, 42, 0.12);
  }

  .tab {
    flex-direction: column;
    gap: 2px;
    padding: 6px 2px;
    border-radius: 10px;
    font-size: 11px;
    line-height: 1.2;
  }

  .tab.active {
    background: transparent;
    color: var(--brand);
  }

  .page {
    padding: 14px 0 calc(72px + env(safe-area-inset-bottom));
  }
}
</style>
