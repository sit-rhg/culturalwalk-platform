<script setup lang="ts">
// 行程规划：我的已存行程回访/删除 + 真实四步 Agent 进度轮询 + 公开分享 + 转草稿
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'

import type { PlanDetail, PlanInput, Schemas } from '@/api/types'
import {
  deletePlan as apiDeletePlan,
  fetchMyPlans,
  fetchPlanDetail,
  sharePlan,
} from '@/api/endpoints'
import { ApiError, api } from '@/shared/api'
import {
  confidenceLabel,
  costText as costTextOf,
  durationLabel,
  moneyRange,
  relativeTime,
  transportLabel,
} from '@/shared/format'
import { isLoggedIn } from '@/shared/session'
import EmptyState from '@/shared/ui/EmptyState.vue'
import Skeleton from '@/shared/ui/Skeleton.vue'

import PlannerForm from '@/modules/planner-form/index.vue'
import {
  CITY_OPTIONS,
  defaultForm,
  type PlannerForm as PlannerFormState,
} from '@/modules/planner-form/plan-form'
import { createPlanSubmitter, draftIdFromResponse } from './submit'

type Plan = Schemas['Plan']
type PlanDay = NonNullable<PlanDetail['days_plan']>[number]
type PlanStep = NonNullable<PlanDetail['steps']>[number]

const PLAN_STEPS: { agent: NonNullable<PlanStep['agent']>; label: string }[] = [
  { agent: 'researcher', label: '查资料' },
  { agent: 'planner', label: '排行程' },
  { agent: 'critic', label: '挑问题' },
  { agent: 'verifier', label: '核价格' },
]

const POLL_INTERVAL_MS = 1000
const POLL_MAX_ATTEMPTS = 45

const route = useRoute()
const router = useRouter()

const form = ref<PlannerFormState>(defaultForm())
const phase = ref<'form' | 'loading' | 'result'>('form')
const submitting = ref(false)
const submitter = createPlanSubmitter()
const errorMessage = ref('')
const errorStatus = ref(0)
const lastPayload = ref<PlanInput | null>(null)
const plan = ref<PlanDetail | null>(null)
const liveSteps = ref<PlanStep[]>([])

/** 我的已存行程列表（REQ-03） */
const savedPlans = ref<Plan[]>([])
const loadingSaved = ref(false)
const savedError = ref('')
const deletingPlanId = ref<string | null>(null)
const loadingPlanDetail = ref(false)

/** 转草稿与公开分享（REQ-09） */
const converting = ref(false)
const draftError = ref('')
const draftId = ref('')

const sharing = ref(false)
const sharePath = ref('')
const shareNotice = ref('')
const shareError = ref('')

let pollTimer: ReturnType<typeof setTimeout> | null = null
let pollAbort: (() => void) | null = null
let planSeq = 0
let pageClosed = false

/** 直接根据后端真实返回的 steps[] 映射四位助手状态，不再用前端假定时器 */
const displaySteps = computed(() => {
  const byAgent = new Map(liveSteps.value.map((step) => [step.agent, step]))
  let firstPendingMarked = false
  return PLAN_STEPS.map((spec) => {
    const hit = byAgent.get(spec.agent)
    if (hit) {
      return {
        agent: spec.agent,
        label: spec.label,
        state: (hit.status ?? 'done') as 'done' | 'running' | 'failed' | 'pending',
        durationMs: hit.duration_ms ?? null,
      }
    }
    if (!firstPendingMarked) {
      firstPendingMarked = true
      return { agent: spec.agent, label: spec.label, state: 'running' as const, durationMs: null }
    }
    return { agent: spec.agent, label: spec.label, state: 'pending' as const, durationMs: null }
  })
})

const days = computed<PlanDay[]>(() => {
  const planDays = plan.value?.days_plan ?? []
  return planDays.map((day) => ({
    day_index: day.day_index,
    items: [...(day.items ?? [])].sort((a, b) => (a.order ?? 0) - (b.order ?? 0)),
  }))
})

const costText = computed(() => costTextOf(plan.value?.cost))
const unknownCount = computed(() => plan.value?.cost?.unknown_count ?? 0)
const cityText = computed(() => cityName(plan.value?.city))
const fullShareUrl = computed(() => {
  if (!sharePath.value) return ''
  if (typeof window !== 'undefined' && window.location?.origin) {
    return window.location.origin + sharePath.value
  }
  return sharePath.value
})

function cityName(code: string | undefined): string {
  return CITY_OPTIONS.find((city) => city.value === code)?.label ?? code ?? ''
}

function planStateLabel(state: Plan['state'] | undefined): string {
  if (state === 'READY') return '已生成'
  if (state === 'GENERATING') return '生成中'
  if (state === 'FAILED') return '生成失败'
  return '草稿'
}

function stepStateLabel(state: 'done' | 'running' | 'failed' | 'pending'): string {
  if (state === 'done') return '已完成'
  if (state === 'running') return '进行中'
  if (state === 'failed') return '失败'
  return '等待中'
}

function describeError(error: unknown): string {
  if (error instanceof ApiError) return error.message
  return '操作失败，请稍后再试'
}

function agentLabel(agent: string | undefined): string {
  return PLAN_STEPS.find((step) => step.agent === agent)?.label ?? agent ?? ''
}

function seconds(durationMs: number | null | undefined): string {
  if (durationMs == null) return ''
  return (durationMs / 1000).toFixed(1) + 's'
}

function budgetYuan(fen: number | undefined): string {
  if (fen == null) return '—'
  return '¥' + Math.round(fen / 100)
}

function clearPollTimer(): void {
  if (pollTimer !== null) {
    clearTimeout(pollTimer)
    pollTimer = null
  }
  if (pollAbort !== null) {
    const abort = pollAbort
    pollAbort = null
    abort()
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve, reject) => {
    pollAbort = () => reject(new ApiError(0, 'PLAN_ABORTED', '页面已切换，已取消等待'))
    pollTimer = setTimeout(() => {
      pollTimer = null
      pollAbort = null
      resolve()
    }, ms)
  })
}

async function loadSavedPlans(): Promise<void> {
  if (!isLoggedIn.value) {
    savedPlans.value = []
    return
  }
  loadingSaved.value = true
  savedError.value = ''
  try {
    const page = await fetchMyPlans({ limit: 20 })
    savedPlans.value = page.items
  } catch (error) {
    savedError.value = describeError(error)
  } finally {
    loadingSaved.value = false
  }
}

async function waitUntilReady(initial: PlanDetail, seq: number): Promise<PlanDetail> {
  let current = initial
  liveSteps.value = current.steps ?? []
  for (let attempt = 0; attempt < POLL_MAX_ATTEMPTS; attempt += 1) {
    if (current.state === 'READY' || current.state === 'FAILED') return current
    await sleep(POLL_INTERVAL_MS)
    if (pageClosed || seq !== planSeq) {
      throw new ApiError(0, 'PLAN_ABORTED', '页面已切换，不再等待结果')
    }
    current = await fetchPlanDetail(initial.id)
    if (seq !== planSeq) {
      throw new ApiError(0, 'PLAN_ABORTED', '页面已切换，不再等待结果')
    }
    liveSteps.value = current.steps ?? []
  }
  // 第 45 次查询刚变成 READY/FAILED 时直接返回，不误判超时
  if (current.state === 'READY' || current.state === 'FAILED') return current
  throw new ApiError(504, 'PLAN_TIMEOUT', '生成超时，请稍后在「已保存的行程」中查看')
}

function resetResultActions(): void {
  draftError.value = ''
  draftId.value = ''
  sharePath.value = ''
  shareNotice.value = ''
  shareError.value = ''
}

async function openSavedPlan(planId: string, syncUrl = true): Promise<void> {
  if (!isLoggedIn.value) return
  clearPollTimer()
  const seq = ++planSeq
  loadingPlanDetail.value = true
  errorMessage.value = ''
  lastPayload.value = null
  resetResultActions()
  try {
    const detail = await fetchPlanDetail(planId)
    if (seq !== planSeq) return
    if (detail.state === 'GENERATING') {
      phase.value = 'loading'
      const ready = await waitUntilReady(detail, seq)
      if (seq !== planSeq) return
      if (ready.state === 'FAILED') {
        throw new ApiError(502, ready.error_code ?? 'PLAN_FAILED', '该行程生成失败，请重新规划')
      }
      plan.value = ready
      if (ready.share_token) sharePath.value = `/plans/shared/${ready.share_token}`
      phase.value = 'result'
    } else if (detail.state === 'FAILED') {
      throw new ApiError(502, detail.error_code ?? 'PLAN_FAILED', '该行程生成失败，请重新规划')
    } else {
      plan.value = detail
      if (detail.share_token) sharePath.value = `/plans/shared/${detail.share_token}`
      phase.value = 'result'
    }
    if (syncUrl && route.query.planId !== planId) {
      await router.replace({ path: '/planner', query: { planId } })
    }
  } catch (error) {
    if (seq !== planSeq || (error instanceof ApiError && error.code === 'PLAN_ABORTED')) return
    phase.value = 'form'
    plan.value = null
    errorStatus.value = error instanceof ApiError ? error.status : 0
    errorMessage.value = describeError(error)
  } finally {
    if (seq === planSeq) loadingPlanDetail.value = false
  }
}

async function removeSavedPlan(planId: string): Promise<void> {
  if (deletingPlanId.value) return
  deletingPlanId.value = planId
  savedError.value = ''
  try {
    await apiDeletePlan(planId)
    savedPlans.value = savedPlans.value.filter((item) => item.id !== planId)
    if (plan.value?.id === planId) {
      backToForm()
    }
  } catch (error) {
    savedError.value = describeError(error)
  } finally {
    deletingPlanId.value = null
  }
}

async function startPlan(payload: PlanInput): Promise<void> {
  const intentKey = submitter.begin(payload)
  if (!intentKey) return
  submitting.value = true

  errorMessage.value = ''
  errorStatus.value = 0
  resetResultActions()
  plan.value = null
  liveSteps.value = []
  lastPayload.value = payload

  if (!isLoggedIn.value) {
    errorMessage.value = '登录后才能生成行程'
    errorStatus.value = 401
    submitting.value = false
    submitter.end()
    return
  }

  clearPollTimer()
  const seq = ++planSeq
  phase.value = 'loading'
  try {
    const created = await api.post<PlanDetail>('/plans', payload, { idempotencyKey: intentKey })
    if (seq !== planSeq) return
    const ready = await waitUntilReady(created, seq)
    if (seq !== planSeq) return
    if (ready.state === 'FAILED') {
      throw new ApiError(502, ready.error_code ?? 'PLAN_FAILED', '行程生成失败，请调整条件后重试')
    }
    plan.value = ready
    if (ready.share_token) sharePath.value = `/plans/shared/${ready.share_token}`
    phase.value = 'result'
    void loadSavedPlans()
    await router.replace({ path: '/planner', query: { planId: ready.id } })
  } catch (error) {
    if (seq !== planSeq || (error instanceof ApiError && error.code === 'PLAN_ABORTED')) return
    phase.value = 'form'
    errorStatus.value = error instanceof ApiError ? error.status : 0
    errorMessage.value = describeError(error)
  } finally {
    submitting.value = false
    submitter.end()
  }
}

function retry(): void {
  if (lastPayload.value) void startPlan(lastPayload.value)
}

async function convertToDraft(): Promise<void> {
  if (!plan.value || converting.value) return
  converting.value = true
  draftError.value = ''
  try {
    const draft = await api.post<Parameters<typeof draftIdFromResponse>[0]>(
      `/plans/${encodeURIComponent(plan.value.id)}/to-draft`,
    )
    draftId.value = draftIdFromResponse(draft)
  } catch (error) {
    draftError.value = describeError(error)
  } finally {
    converting.value = false
  }
}

async function copyShareLink(): Promise<void> {
  if (!plan.value || sharing.value) return
  sharing.value = true
  shareError.value = ''
  shareNotice.value = ''
  try {
    const res = await sharePlan(plan.value.id)
    sharePath.value = res.share_path
    const url =
      typeof window !== 'undefined' && window.location?.origin
        ? window.location.origin + res.share_path
        : res.share_path
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(url)
        shareNotice.value = '分享链接已复制，未登录用户也可只读查看'
      } catch {
        shareNotice.value = '已生成分享链接，请复制下方地址'
      }
    } else {
      shareNotice.value = '已生成分享链接，请复制下方地址'
    }
  } catch (error) {
    shareError.value = describeError(error)
  } finally {
    sharing.value = false
  }
}

function backToForm(): void {
  planSeq += 1
  clearPollTimer()
  plan.value = null
  liveSteps.value = []
  resetResultActions()
  errorMessage.value = ''
  errorStatus.value = 0
  phase.value = 'form'
  if (route.query.planId) {
    void router.replace({ path: '/planner' })
  }
}

onMounted(() => {
  if (isLoggedIn.value) {
    void loadSavedPlans()
    const queryPlanId = typeof route.query.planId === 'string' ? route.query.planId : ''
    if (queryPlanId) void openSavedPlan(queryPlanId, false)
  }
})

watch(
  () => route.query.planId,
  (nextId) => {
    if (typeof nextId === 'string' && nextId) {
      if (isLoggedIn.value && plan.value?.id !== nextId) {
        void openSavedPlan(nextId, false)
      }
    } else if (phase.value !== 'form' && !submitting.value) {
      backToForm()
    }
  },
)

onBeforeUnmount(() => {
  pageClosed = true
  clearPollTimer()
})
</script>

<template>
  <div>
    <h2>规划行程</h2>
    <p class="muted">填好条件，四位助手排一版行程，可随时回访、分享或转成自己的草稿。</p>

    <div v-if="!isLoggedIn" class="card notice">
      <p><strong>登录后才能生成行程</strong></p>
      <p class="muted">规划接口需要登录态，登录后回来即可开始。</p>
      <RouterLink class="btn small" to="/login">去登录</RouterLink>
    </div>

    <div v-if="phase === 'form'">
      <!-- 已保存的行程列表（REQ-03） -->
      <section v-if="isLoggedIn" class="card saved-box">
        <div class="row spread">
          <p class="section-title flush">已保存的行程（{{ savedPlans.length }}）</p>
          <button
            class="btn ghost small"
            type="button"
            :disabled="loadingSaved"
            @click="loadSavedPlans"
          >
            刷新
          </button>
        </div>
        <Skeleton v-if="loadingSaved || loadingPlanDetail" :lines="2" />
        <p v-else-if="savedError" class="error-text">{{ savedError }}</p>
        <p v-else-if="!savedPlans.length" class="muted saved-empty">
          还没有已保存的行程，在下方填写条件开始第一次规划吧。
        </p>
        <ul v-else class="saved-list">
          <li v-for="item in savedPlans" :key="item.id" class="saved-item">
            <div class="saved-info">
              <div class="row">
                <strong>{{ cityName(item.city) }} · {{ item.days }} 天 · {{ item.people }} 人</strong>
                <span class="badge">{{ planStateLabel(item.state) }}</span>
              </div>
              <p class="muted saved-meta">
                预算 {{ budgetYuan(item.budget_total) }} · {{ relativeTime(item.created_at) }}
              </p>
            </div>
            <div class="row">
              <button
                class="btn ghost small"
                type="button"
                @click="openSavedPlan(item.id)"
              >
                查看
              </button>
              <button
                class="btn ghost small danger-btn"
                type="button"
                :disabled="deletingPlanId === item.id"
                @click="removeSavedPlan(item.id)"
              >
                {{ deletingPlanId === item.id ? '删除中…' : '删除' }}
              </button>
            </div>
          </li>
        </ul>
      </section>

      <div v-if="errorMessage" class="card error-card">
        <p class="error-text" role="alert">{{ errorMessage }}</p>
        <div class="row">
          <button v-if="lastPayload" class="btn small" type="button" @click="retry">重试</button>
          <RouterLink v-if="errorStatus === 401" class="btn small ghost" to="/login">去登录</RouterLink>
        </div>
      </div>

      <PlannerForm v-model="form" :disabled="submitting" @submit="startPlan" />
    </div>

    <div v-else-if="phase === 'loading'" class="card">
      <p class="section-title">助手们正在工作（实时进度）</p>
      <p class="muted">每完成一位助手都会实时写入步骤留痕，请稍候。</p>

      <ol class="steps">
        <li v-for="step in displaySteps" :key="step.agent" class="step">
          <span class="dot" :class="step.state" aria-hidden="true"></span>
          <span class="step-agent mono">{{ step.agent }}</span>
          <span class="step-label">{{ step.label }}</span>
          <span class="muted">
            {{ stepStateLabel(step.state) }}
            <template v-if="seconds(step.durationMs)"> · {{ seconds(step.durationMs) }}</template>
          </span>
        </li>
      </ol>

      <button class="btn" type="button" disabled>生成中…</button>
    </div>

    <div v-else-if="phase === 'result' && plan" class="stack">
      <div class="card">
        <div class="row spread">
          <p class="section-title flush">行程结果</p>
          <span class="badge">{{ cityText }} · {{ plan.days }} 天 · {{ plan.people }} 人</span>
        </div>
        <p>费用区间：<strong>{{ costText }}</strong></p>
        <p v-if="unknownCount" class="muted">其中 {{ unknownCount }} 个点价格待核实</p>

        <div v-if="plan.steps?.length" class="chips steps-summary">
          <span v-for="step in plan.steps" :key="step.agent" class="badge">
            {{ agentLabel(step.agent) }} · {{ step.status === 'done' ? '完成' : step.status }}
            <template v-if="seconds(step.duration_ms)"> · {{ seconds(step.duration_ms) }}</template>
          </span>
        </div>

        <div class="row actions">
          <button
            class="btn"
            type="button"
            :disabled="converting || draftId !== ''"
            @click="convertToDraft"
          >
            {{ converting ? '正在转换…' : '转成我的草稿' }}
          </button>
          <button
            class="btn ghost small"
            type="button"
            :disabled="sharing"
            @click="copyShareLink"
          >
            {{ sharing ? '生成中…' : '复制分享链接' }}
          </button>
          <button class="btn ghost small" type="button" @click="backToForm">返回行程列表 / 再规划</button>
        </div>

        <p v-if="shareError" class="error-text" role="alert">{{ shareError }}</p>
        <div v-if="sharePath" class="share-box">
          <p v-if="shareNotice" class="ok-text flush">{{ shareNotice }}</p>
          <p class="share-url mono">
            <RouterLink class="link" :to="sharePath">{{ fullShareUrl }}</RouterLink>
          </p>
        </div>

        <p v-if="draftError" class="error-text" role="alert">{{ draftError }}</p>
        <p v-if="draftId" class="ok-text">
          已转成草稿，
          <RouterLink class="link" :to="'/authoring/' + draftId">去编辑这份草稿</RouterLink>
        </p>
      </div>

      <EmptyState
        v-if="!days.length"
        title="这次没有排出日程"
        hint="换个天数或放宽主题，再规划一次试试"
      />

      <section v-for="day in days" :key="day.day_index" class="card">
        <p class="section-title flush">第 {{ day.day_index }} 天</p>
        <EmptyState v-if="!day.items?.length" title="这一天还是空的" hint="可以回上一页调整条件" />
        <ol v-else class="items">
          <li v-for="(item, index) in day.items" :key="`${day.day_index}-${item.order ?? index}`" class="item">
            <div class="row">
              <span class="order mono">{{ item.order ?? index + 1 }}</span>
              <strong>{{ item.place?.name ?? '待定地点' }}</strong>
              <span class="badge conf" :class="'conf-' + (item.confidence ?? 'unverified')">
                {{ confidenceLabel(item.confidence) }}
              </span>
            </div>
            <p class="muted meta">
              {{ durationLabel(item.stay_minutes) }} · {{ transportLabel(item.transport) }} ·
              {{ moneyRange(item.price_min, item.price_max) }}
            </p>
            <p v-if="item.reason" class="reason">{{ item.reason }}</p>
          </li>
        </ol>
      </section>
    </div>
  </div>
</template>

<style scoped>
.notice {
  border-color: var(--brand);
}

.saved-box {
  margin-bottom: 14px;
}

.saved-empty {
  margin: 8px 0 0;
  font-size: 13px;
}

.saved-list {
  list-style: none;
  margin: 10px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.saved-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding-top: 8px;
  border-top: 1px dashed var(--line);
}

.saved-item:first-child {
  padding-top: 0;
  border-top: none;
}

.saved-info {
  min-width: 0;
  flex: 1;
}

.saved-meta {
  margin: 4px 0 0;
  font-size: 12px;
}

.error-card {
  border-color: #b3261e;
}

.section-title.flush,
.ok-text.flush {
  margin: 0;
}

.row.spread {
  justify-content: space-between;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px;
}

.row.actions {
  margin: 14px 0 6px;
  flex-wrap: wrap;
}

.steps-summary {
  margin: 10px 0;
}

.share-box {
  margin-top: 8px;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--bg);
  border: 1px solid var(--line);
}

.share-url {
  margin: 4px 0 0;
  font-size: 12px;
  word-break: break-all;
}

.ok-text {
  color: var(--brand);
  font-size: 13px;
}

.link {
  text-decoration: underline;
}

.steps {
  list-style: none;
  margin: 0 0 14px;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.step {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 14px;
  flex-wrap: wrap;
}

.step-agent {
  color: var(--muted);
  min-width: 78px;
}

.dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: var(--line);
  flex: none;
}

.dot.running {
  background: var(--brand);
  animation: pulse 1.1s ease-in-out infinite;
}

.dot.done {
  background: #2f6b40;
}

.dot.failed {
  background: #b3261e;
}

@keyframes pulse {
  0%,
  100% {
    transform: scale(1);
    opacity: 1;
  }
  50% {
    transform: scale(1.4);
    opacity: 0.5;
  }
}

.items {
  list-style: none;
  margin: 10px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.item {
  border-top: 1px dashed var(--line);
  padding-top: 10px;
}

.item:first-child {
  border-top: none;
  padding-top: 0;
}

.order {
  color: var(--muted);
  width: 20px;
}

.meta {
  margin: 6px 0 0;
}

.reason {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--ink);
}

.conf-verified {
  background: #e6f2e9;
  color: #2f6b40;
}

.conf-likely {
  background: #f6efe0;
  color: #7a5c1e;
}

.conf-unverified {
  background: #f7e7e5;
  color: #8c3b2e;
}

.danger-btn {
  border-color: #c2410c;
  color: #c2410c;
}
</style>
