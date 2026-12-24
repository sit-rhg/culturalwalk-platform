<script setup lang="ts">
// 账号入口：登录 / 注册两个 tab，成功后回跳 ?redirect= 指定的页面。
// 任务卡：FE-04
import { computed, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { ApiError, USE_MOCK } from '@/shared/api'
import { currentUser, isLoggedIn, login, logout, register } from '@/shared/session'
import RouteCover from '@/modules/route-cover/index.vue'
import Icon from '@/shared/ui/Icon.vue'

import {
  authErrorText,
  demoAccounts,
  redirectTarget,
  validateLogin,
  validateRegister,
} from './validation'
import type { AuthField, DemoAccount } from './validation'

const route = useRoute()
const router = useRouter()

const tab = ref<'login' | 'register'>('login')
const submitting = ref(false)
const loggingOut = ref(false)
const formError = ref('')

const form = reactive({ username: '', password: '', confirm: '' })
const fieldError = reactive<Record<AuthField, string>>({
  username: '',
  password: '',
  confirm: '',
})

const submitLabel = computed(() => {
  if (submitting.value) return tab.value === 'login' ? '登录中…' : '注册中…'
  return tab.value === 'login' ? '登录' : '注册'
})

// 假数据模式和真后端的演示账号是两套，点错了必然“登录已失效”。
const accounts = computed(() => demoAccounts(USE_MOCK))

function clearErrors(): void {
  formError.value = ''
  fieldError.username = ''
  fieldError.password = ''
  fieldError.confirm = ''
}

function switchTab(next: 'login' | 'register'): void {
  if (tab.value === next) return
  tab.value = next
  // 换 tab 就清确认密码，避免把登录密码残留成"确认密码已填"
  form.confirm = ''
  clearErrors()
}

function fillDemo(account: DemoAccount): void {
  tab.value = 'login'
  form.username = account.username
  form.password = account.password
  form.confirm = ''
  clearErrors()
}

/** 前端校验先跑：不过就不发请求，省一次 422 往返。 */
async function submit(): Promise<void> {
  if (submitting.value) return
  clearErrors()

  const problem = tab.value === 'login' ? validateLogin(form) : validateRegister(form)
  if (problem) {
    fieldError[problem.field] = problem.message
    return
  }

  submitting.value = true
  try {
    const username = form.username.trim()
    if (tab.value === 'login') await login(username, form.password)
    else await register(username, form.password)
    await router.replace(redirectTarget(route.query.redirect))
  } catch (error) {
    const known = error instanceof ApiError ? error : null
    formError.value = authErrorText(known?.code ?? null, known?.message ?? '')
  } finally {
    submitting.value = false
  }
}

async function onLogout(): Promise<void> {
  if (loggingOut.value) return
  loggingOut.value = true
  try {
    await logout()
    clearErrors()
    form.password = ''
    form.confirm = ''
  } finally {
    loggingOut.value = false
  }
}
</script>

<template>
  <section class="auth-shell">
    <div class="auth-grid">
      <aside class="auth-brand" aria-label="平台简介">
        <RouteCover
          id="auth-urban-guide"
          cover-url="/demo-photos/routes/route-06.webp"
          :tags="['历史', '江景']"
          variant="hero"
          class="brand-bg"
        />
        <div class="brand-scrim" aria-hidden="true"></div>
        <div class="brand-body">
          <span class="brand-pill">
            <Icon name="sparkles" :size="13" />
            长沙 · Urban Guides Studio
          </span>
          <p class="brand-headline">用可追溯的文化坐标，重新走一遍老城街巷</p>
          <ul class="brand-points">
            <li>
              <Icon name="check" :size="14" />
              <span>官方精选与达人投稿路线，景点文化来源有据可查</span>
            </li>
            <li>
              <Icon name="sparkles" :size="14" />
              <span>四步多智能体定制行程，支持公开分享与一键转草稿</span>
            </li>
            <li>
              <Icon name="map" :size="14" />
              <span>时间轴与点位地图联动，高德坐标纠偏直达导航</span>
            </li>
          </ul>
        </div>
      </aside>

      <div class="auth-panel">
        <div class="auth-head">
          <h1>登录 / 注册</h1>
          <p class="muted">登录以收藏路线、生成 AI 专属行程或参与创作投稿。</p>
        </div>

        <div v-if="isLoggedIn" class="card">
          <p>你已登录为 <strong>{{ currentUser?.username }}</strong></p>
          <p class="muted">要换账号的话，先退出登录。</p>
          <div class="row">
            <button class="btn ghost small" type="button" :disabled="loggingOut" @click="onLogout">
              {{ loggingOut ? '退出中…' : '退出登录' }}
            </button>
            <RouterLink to="/" custom v-slot="{ href, navigate }">
              <a :href="href" class="btn small" @click="navigate">去发现</a>
            </RouterLink>
          </div>
        </div>

        <template v-else>
          <div class="segmented tabs">
            <button
              v-for="item in ([['login', '登录'], ['register', '注册']] as const)"
              :key="item[0]"
              class="seg-btn"
              :class="{ active: tab === item[0] }"
              type="button"
              @click="switchTab(item[0])"
            >
              {{ item[1] }}
            </button>
          </div>

          <form class="card auth-form" novalidate @submit.prevent="submit">
            <div class="field">
              <label class="label" for="login-username">用户名</label>
              <input
                id="login-username"
                v-model="form.username"
                class="input"
                type="text"
                autocomplete="username"
                :aria-invalid="Boolean(fieldError.username)"
              />
              <p v-if="fieldError.username" class="error-text" role="alert">{{ fieldError.username }}</p>
            </div>

            <div class="field">
              <label class="label" for="login-password">密码</label>
              <input
                id="login-password"
                v-model="form.password"
                class="input"
                type="password"
                :autocomplete="tab === 'login' ? 'current-password' : 'new-password'"
                :aria-invalid="Boolean(fieldError.password)"
              />
              <p v-if="fieldError.password" class="error-text" role="alert">{{ fieldError.password }}</p>
            </div>

            <div v-if="tab === 'register'" class="field">
              <label class="label" for="login-confirm">确认密码</label>
              <input
                id="login-confirm"
                v-model="form.confirm"
                class="input"
                type="password"
                autocomplete="new-password"
                :aria-invalid="Boolean(fieldError.confirm)"
              />
              <p v-if="fieldError.confirm" class="error-text" role="alert">{{ fieldError.confirm }}</p>
            </div>

            <p v-if="formError" class="error-text" role="alert">{{ formError }}</p>

            <button class="btn full-btn" type="submit" :disabled="submitting">{{ submitLabel }}</button>
          </form>

          <div class="card demo-card">
            <p class="section-title flush">演示账号</p>
            <p class="muted demo-hint">
              密码都是 <span class="mono">{{ accounts[0]?.password }}</span>，点一下自动填入表单。
            </p>
            <div class="stack demo-list">
              <button
                v-for="account in accounts"
                :key="account.username"
                class="btn ghost small demo-btn"
                type="button"
                @click="fillDemo(account)"
              >
                {{ account.username }}（{{ account.label }}）
              </button>
            </div>
          </div>
        </template>
      </div>
    </div>
  </section>
</template>

<style scoped>
h1 {
  font-size: 19px;
}

.auth-shell {
  max-width: 960px;
  margin: 10px auto 0;
}

.auth-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.05fr);
  gap: 18px;
  align-items: stretch;
}

.auth-brand {
  position: relative;
  border-radius: 16px;
  overflow: hidden;
  background: var(--night);
  color: #fff;
  box-shadow: var(--shadow-md);
  min-height: 420px;
}

.brand-bg {
  position: absolute;
  inset: 0;
}

.brand-scrim {
  position: absolute;
  inset: 0;
  background: linear-gradient(160deg, rgba(15, 23, 42, 0.88) 0%, rgba(15, 23, 42, 0.72) 100%);
}

.brand-body {
  position: relative;
  z-index: 2;
  height: 100%;
  padding: 26px 24px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 18px;
}

.brand-pill {
  align-self: flex-start;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 11px;
  border-radius: 999px;
  background: rgba(37, 99, 235, 0.34);
  border: 1px solid rgba(147, 197, 253, 0.45);
  color: #dbeafe;
  font-size: 12px;
  font-weight: 600;
}

.brand-headline {
  margin: 0;
  font-size: 23px;
  font-weight: 700;
  line-height: 1.35;
  color: #fff;
}

.brand-points {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
  font-size: 13.5px;
  color: rgba(226, 232, 240, 0.9);
}

.brand-points li {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  line-height: 1.5;
}

.auth-panel {
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.auth-head {
  margin-bottom: 10px;
}

.auth-head p {
  margin: 4px 0 0;
}

.segmented {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 4px;
  padding: 4px;
  background: #e2e8f0;
  border-radius: 11px;
  margin-bottom: 12px;
}

.seg-btn {
  height: 32px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--ink-2);
  font-size: 13.5px;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 140ms ease, color 140ms ease, box-shadow 140ms ease;
}

.seg-btn.active {
  background: var(--surface);
  color: var(--brand);
  box-shadow: var(--shadow-sm);
}

.full-btn {
  width: 100%;
  height: 38px;
}

.section-title.flush {
  margin: 0;
}

.demo-hint {
  margin: 4px 0 10px;
}

.demo-list {
  gap: 7px;
}

.demo-btn {
  justify-content: flex-start;
  text-align: left;
}

@media (max-width: 899px) {
  .auth-grid {
    grid-template-columns: 1fr;
  }

  .auth-brand {
    min-height: 0;
  }

  .brand-body {
    padding: 18px;
    gap: 10px;
  }

  .brand-headline {
    font-size: 17px;
  }

  .brand-points {
    display: none;
  }
}
</style>
