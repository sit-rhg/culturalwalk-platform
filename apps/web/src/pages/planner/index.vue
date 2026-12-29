<script setup lang="ts">
// 行程规划：我的已存行程回访/删除 + 真实四步 Agent 进度轮询 + 公开分享 + 转草稿
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'

import type { PlanDetail, PlanInput, Schemas } from '@/api/types'
import {
  deletePlan as apiDeletePlan,
  fetchMyPlans,
  fetchPlanDetail,
  reorderPlanDay,
  sharePlan,
} from '@/api/endpoints'
import { ApiError, api } from '@/shared/api'
import { LANDMARK_FILMSTRIP, resolvePlacePrimaryPhoto } from '@/shared/demo-photos'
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
import Icon, { type IconName } from '@/shared/ui/Icon.vue'
import Skeleton from '@/shared/ui/Skeleton.vue'

import PlannerForm from '@/modules/planner-form/index.vue'
import { preloadAmap } from '@/modules/route-map/amap-loader'
import RouteMap from '@/pages/route-detail/RouteMap.vue'
import { buildPlanDayPins, extractDayPolylines } from '@/pages/route-detail/logic'
import {
  CITY_OPTIONS,
  PLAN_PRESETS,
  applyPreset,
  defaultForm,
  type PlanPreset,
  type PlannerForm as PlannerFormState,
} from '@/modules/planner-form/plan-form'
import {
  createPlanDayEditor,
  hasUnresolvedStops,
  stopActionAriaLabel,
  stopEditBlockReason,
  undoActionAriaLabel,
  undoBlockReason,
  type PlanDayItem,
  type StopEditAction,
} from './plan-edits'
import {
  formatLegSummary,
  resolveDayIntro,
  resolveDegradedBanner,
  resolveStationReason,
} from './narrative'
import {
  createPlanSubmitter,
  draftIdFromResponse,
  planFailureMessage,
  prepareRetryPlan,
} from './submit'

type Plan = Schemas['Plan']
type PlanDay = NonNullable<PlanDetail['days_plan']>[number]
type PlanStep = NonNullable<PlanDetail['steps']>[number]

const PLAN_STEPS: { agent: NonNullable<PlanStep['agent']>; label: string }[] = [
  { agent: 'researcher', label: '查资料' },
  { agent: 'planner', label: '排行程' },
  { agent: 'critic', label: '挑问题' },
  { agent: 'verifier', label: '核价格' },
]

const ENGINE_OVERVIEW: {
  agent: string
  stage: string
  desc: string
  icon: IconName
}[] = [
  { agent: 'researcher', stage: '意图解析 & 文化检索', desc: '按主题、人群与城市检索已核验文化点位与典故', icon: 'search' },
  { agent: 'planner', stage: '空间路线编排', desc: '平衡开放时段、动线顺路度与出行节奏排出日程', icon: 'route' },
  { agent: 'critic', stage: '动线与节奏审校', desc: '排查走太远、排太满或重复点位并提出优化建议', icon: 'layers' },
  { agent: 'verifier', stage: '票价与预算核算', desc: '按同行人数汇总费用区间，未核价点位如实标注', icon: 'wallet' },
]

const CAPABILITY_CARDS: { title: string; desc: string; icon: IconName }[] = [
  { title: '可追溯来源', desc: '每站附带文化说法与核验状态，告别凭空编造', icon: 'check' },
  { title: '预算审校', desc: '全队预算红线实时把关，未核价单独标明不藏坑', icon: 'wallet' },
  { title: '一键分享与转稿', desc: '生成脱敏公开分享链接，或直接转为创作草稿微调', icon: 'sparkles' },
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
/** 转草稿状态先于编辑器创建，供 canEdit 闭包实时读取。 */
const converting = ref(false)
const draftError = ref('')
const draftId = ref('')
const planEdits = createPlanDayEditor({
  getPlan: () => plan.value,
  setPlan: (next) => {
    plan.value = next
  },
  reorderPlanDay,
  canEdit: () => !converting.value && draftId.value === '',
})
const {
  reorderingDay,
  editError,
  undoLabel,
  canUndo,
  moveStop,
  removeStop,
  undo: undoLastEdit,
  reset: resetPlanEdits,
} = planEdits
const undoEditState = computed(() => ({
  converting: converting.value,
  draftId: draftId.value,
  reorderingDay: reorderingDay.value,
  canUndo: canUndo.value,
}))
const undoBlockedReason = computed(() => undoBlockReason(undoEditState.value))
const undoAriaText = computed(() => undoActionAriaLabel(undoEditState.value, undoLabel.value))
const liveSteps = ref<PlanStep[]>([])

/** 我的已存行程列表（REQ-03） */
const savedPlans = ref<Plan[]>([])
const loadingSaved = ref(false)
const savedError = ref('')
const deletingPlanId = ref<string | null>(null)
const loadingPlanDetail = ref(false)

/** 公开分享（REQ-09） */
const sharing = ref(false)
const sharePath = ref('')
const shareNotice = ref('')
const shareError = ref('')
const brokenPhotos = ref<Record<string, boolean>>({})

let pollTimer: ReturnType<typeof setTimeout> | null = null
let pollAbort: (() => void) | null = null
let planSeq = 0
let savedSeq = 0
let convertSeq = 0
let shareSeq = 0
let pageClosed = false

function markPhotoBroken(url: string): void {
  if (!url || brokenPhotos.value[url]) return
  brokenPhotos.value = { ...brokenPhotos.value, [url]: true }
}

function stopPhoto(placeName: string | undefined): string | null {
  const url = resolvePlacePrimaryPhoto(placeName)
  if (!url || brokenPhotos.value[url]) return null
  return url
}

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
        degraded: hit.degraded === true,
      }
    }
    if (!firstPendingMarked) {
      firstPendingMarked = true
      return { agent: spec.agent, label: spec.label, state: 'running' as const, durationMs: null, degraded: false }
    }
    return { agent: spec.agent, label: spec.label, state: 'pending' as const, durationMs: null, degraded: false }
  })
})

const days = computed<PlanDay[]>(() => {
  const planDays = plan.value?.days_plan ?? []
  return [...planDays]
    .sort((a, b) => (a.day_index ?? 0) - (b.day_index ?? 0))
    .map((day) => ({
      day_index: day.day_index,
      intro: day.intro ?? null,
      items: [...(day.items ?? [])].sort((a, b) => (a.order ?? 0) - (b.order ?? 0)),
    }))
})

const activeDayIndex = ref(0)
const activePlanPin = ref<number | null>(null)

const activeDay = computed<PlanDay | null>(() => {
  const list = days.value
  if (!list.length) return null
  const idx = Math.min(Math.max(activeDayIndex.value, 0), list.length - 1)
  return list[idx] ?? null
})

const planMapPins = computed(() => buildPlanDayPins(activeDay.value?.items ?? []))
const planMapPolylines = computed(() => extractDayPolylines(activeDay.value?.items ?? []))

function selectMapDay(index: number): void {
  activeDayIndex.value = index
  activePlanPin.value = null
}

function selectPlanPin(index: number): void {
  activePlanPin.value = index
}

watch(
  () => plan.value?.id,
  () => {
    activeDayIndex.value = 0
    activePlanPin.value = null
  },
)

watch(
  () => days.value.length,
  (len) => {
    const maxIndex = Math.max(len - 1, 0)
    if (activeDayIndex.value > maxIndex) activeDayIndex.value = maxIndex
    activePlanPin.value = null
  },
)

const degradedBanner = computed(() => resolveDegradedBanner(plan.value))

const dayCards = computed(() =>
  days.value.map((day) => ({
    day,
    intro: resolveDayIntro(day, plan.value),
    items: (day.items ?? []).map((item, index) => ({
      item,
      index,
      leg: index > 0 ? formatLegSummary(item.leg_from_prev) : null,
      reason: resolveStationReason(item),
    })),
  })),
)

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
  const seq = ++savedSeq
  if (!isLoggedIn.value) {
    savedPlans.value = []
    savedError.value = ''
    loadingSaved.value = false
    return
  }
  loadingSaved.value = true
  savedError.value = ''
  try {
    const page = await fetchMyPlans({ limit: 20 })
    if (pageClosed || seq !== savedSeq || !isLoggedIn.value) return
    savedPlans.value = page.items
  } catch (error) {
    if (pageClosed || seq !== savedSeq || !isLoggedIn.value) return
    savedError.value = describeError(error)
  } finally {
    if (seq === savedSeq) loadingSaved.value = false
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
  convertSeq += 1
  shareSeq += 1
  converting.value = false
  sharing.value = false
  resetPlanEdits()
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
        throw new ApiError(
          502,
          ready.error_code ?? 'PLAN_FAILED',
          planFailureMessage(ready.error_code, '该行程生成失败，请重新规划'),
        )
      }
      plan.value = ready
      if (ready.share_token) sharePath.value = `/plans/shared/${ready.share_token}`
      phase.value = 'result'
    } else if (detail.state === 'FAILED') {
      throw new ApiError(
        502,
        detail.error_code ?? 'PLAN_FAILED',
        planFailureMessage(detail.error_code, '该行程生成失败，请重新规划'),
      )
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
    submitter.reset()
    if (pageClosed || !isLoggedIn.value) return
    savedPlans.value = savedPlans.value.filter((item) => item.id !== planId)
    if (plan.value?.id === planId) {
      backToForm()
    }
  } catch (error) {
    if (pageClosed || !isLoggedIn.value) return
    savedError.value = describeError(error)
  } finally {
    if (deletingPlanId.value === planId) deletingPlanId.value = null
  }
}

async function startPlan(payload: PlanInput, options?: { forceNewKey?: boolean }): Promise<void> {
  const intentKey = submitter.begin(payload, options)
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
    submitter.reset()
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
    // 已拿到后端明确终态（READY / FAILED），释放旧幂等键避免再次提交或重试反复重放旧终态
    submitter.reset()
    if (ready.state === 'FAILED') {
      void loadSavedPlans()
      throw new ApiError(502, ready.error_code ?? 'PLAN_FAILED', planFailureMessage(ready.error_code))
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
  const prepared = prepareRetryPlan(form.value)
  if (!prepared.ok) {
    errorMessage.value = prepared.error
    errorStatus.value = 0
    return
  }
  void startPlan(prepared.payload, { forceNewKey: true })
}

async function convertToDraft(): Promise<void> {
  const targetId = plan.value?.id
  if (!targetId || converting.value || draftId.value !== '' || reorderingDay.value !== null) return
  const seq = ++convertSeq
  converting.value = true
  draftError.value = ''
  try {
    const draft = await api.post<Parameters<typeof draftIdFromResponse>[0]>(
      `/plans/${encodeURIComponent(targetId)}/to-draft`,
    )
    if (pageClosed || seq !== convertSeq || plan.value?.id !== targetId) return
    draftId.value = draftIdFromResponse(draft)
  } catch (error) {
    if (pageClosed || seq !== convertSeq || plan.value?.id !== targetId) return
    draftError.value = describeError(error)
  } finally {
    if (seq === convertSeq) converting.value = false
  }
}

async function copyShareLink(): Promise<void> {
  const targetId = plan.value?.id
  if (!targetId || sharing.value) return
  const seq = ++shareSeq
  sharing.value = true
  shareError.value = ''
  shareNotice.value = ''
  try {
    const res = await sharePlan(targetId)
    if (pageClosed || seq !== shareSeq || plan.value?.id !== targetId) return
    sharePath.value = res.share_path
    const url =
      typeof window !== 'undefined' && window.location?.origin
        ? window.location.origin + res.share_path
        : res.share_path
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(url)
        if (pageClosed || seq !== shareSeq || plan.value?.id !== targetId) return
        shareNotice.value = '分享链接已复制，未登录用户也可只读查看'
      } catch {
        if (pageClosed || seq !== shareSeq || plan.value?.id !== targetId) return
        shareNotice.value = '已生成分享链接，请复制下方地址'
      }
    } else {
      shareNotice.value = '已生成分享链接，请复制下方地址'
    }
  } catch (error) {
    if (pageClosed || seq !== shareSeq || plan.value?.id !== targetId) return
    shareError.value = describeError(error)
  } finally {
    if (seq === shareSeq) sharing.value = false
  }
}

function backToForm(): void {
  planSeq += 1
  clearPollTimer()
  submitter.reset()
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
  // 填表或等待 AI 生成期间提前静默预热高德 SDK，出结果时直接零延迟渲染真地图
  void preloadAmap()
  if (isLoggedIn.value) {
    void loadSavedPlans()
    const queryPlanId = typeof route.query.planId === 'string' ? route.query.planId : ''
    if (queryPlanId) void openSavedPlan(queryPlanId, false)
  }
})

watch(isLoggedIn, (loggedIn) => {
  if (!loggedIn) {
    savedSeq += 1
    loadingSaved.value = false
    deletingPlanId.value = null
    savedPlans.value = []
    savedError.value = ''
    lastPayload.value = null
    backToForm()
    return
  }
  void loadSavedPlans()
  const queryPlanId = typeof route.query.planId === 'string' ? route.query.planId : ''
  if (queryPlanId && plan.value?.id !== queryPlanId) {
    void openSavedPlan(queryPlanId, false)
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
  resetPlanEdits()
})

function stopName(item: PlanDayItem): string {
  return item.place?.name ?? '待定地点'
}

const STOP_ACTION_TEXT: Record<StopEditAction, string> = { up: '上移', down: '下移', remove: '删除' }

function stopBlockReason(day: PlanDay, index: number, action: StopEditAction): string {
  return stopEditBlockReason(
    {
      converting: converting.value,
      draftId: draftId.value,
      reorderingDay: reorderingDay.value,
      dayLength: day.items?.length ?? 0,
      index,
      hasMissingPlace: hasUnresolvedStops(day.items),
    },
    action,
  )
}

function stopAriaLabel(day: PlanDay, item: PlanDayItem, index: number, action: StopEditAction): string {
  return stopActionAriaLabel(STOP_ACTION_TEXT[action], stopName(item), stopBlockReason(day, index, action))
}

function choosePreset(preset: PlanPreset): void {
  form.value = applyPreset(form.value, preset)
}
</script>

<template>
  <div class="planner-workbench">
    <aside class="cockpit">
      <div class="cockpit-head">
        <h1>规划行程</h1>
        <p class="muted">填好条件，四位助手排一版行程，可随时回访、分享或转成自己的草稿。</p>
      </div>

      <div v-if="!isLoggedIn" class="card notice">
        <p class="notice-title"><strong>登录后才能生成行程</strong></p>
        <p class="muted notice-desc">规划接口需要登录态，登录后回来即可开始。</p>
        <RouterLink class="btn small" to="/login">去登录</RouterLink>
      </div>

      <template v-if="phase === 'form'">
        <div class="card presets-card">
          <div class="preset-head">
            <span class="label">灵感预设</span>
            <span class="muted">一键填入条件</span>
          </div>
          <div class="preset-grid">
            <button
              v-for="preset in PLAN_PRESETS"
              :key="preset.label"
              type="button"
              class="preset-btn"
              :disabled="submitting"
              @click="choosePreset(preset)"
            >
              <Icon name="sparkles" :size="12" />
              <span>{{ preset.label }}</span>
            </button>
          </div>
        </div>

        <div v-if="errorMessage" class="card error-card">
          <p class="error-text" role="alert">{{ errorMessage }}</p>
          <div class="row">
            <button
              v-if="lastPayload"
              class="btn small"
              type="button"
              :disabled="submitting"
              @click="retry"
            >
              重试
            </button>
            <RouterLink v-if="errorStatus === 401" class="btn small ghost" to="/login">去登录</RouterLink>
          </div>
        </div>

        <PlannerForm v-model="form" :disabled="submitting" @submit="startPlan" />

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
          <p v-else-if="savedError" class="error-text" role="alert">{{ savedError }}</p>
          <p v-else-if="!savedPlans.length" class="muted saved-empty">
            还没有已保存的行程，在上方填写条件开始第一次规划吧。
          </p>
          <ul v-else class="saved-list">
            <li v-for="item in savedPlans" :key="item.id" class="saved-item">
              <div class="saved-info">
                <div class="row saved-top">
                  <strong class="num">{{ cityName(item.city) }} · {{ item.days }} 天 · {{ item.people }} 人</strong>
                  <span class="badge">{{ planStateLabel(item.state) }}</span>
                </div>
                <p class="muted saved-meta num">
                  预算 {{ budgetYuan(item.budget_total) }} · {{ relativeTime(item.created_at) }}
                </p>
              </div>
              <div class="row saved-ops">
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
      </template>

      <div v-else class="card cockpit-status">
        <p class="section-title flush">{{ phase === 'loading' ? '正在生成专属行程' : '行程已就绪' }}</p>
        <p class="muted cockpit-status-desc">
          {{ phase === 'loading' ? '四步多智能体正在右侧舞台实时运行，请稍候。' : '可在右侧浏览每日安排、生成分享链接或转入创作草稿。' }}
        </p>
        <button v-if="phase === 'result'" class="btn ghost small" type="button" @click="backToForm">
          修改条件再规划
        </button>
      </div>
    </aside>

    <section class="stage">
      <div v-if="phase === 'form'" class="stage-idle">
        <div class="engine-hero">
          <div class="engine-head">
            <span class="engine-pill">
              <Icon name="sparkles" :size="13" />
              四步多智能体规划引擎
            </span>
            <span class="engine-live num">
              {{ form.days }} 天 · {{ form.people }} 人 · 预算 ¥{{ form.budgetYuan }}
            </span>
          </div>
          <h3 class="engine-title">输入偏好，实时追踪四位助手如何排出你的长沙漫步</h3>
          <p class="engine-sub">
            每完成一步都会写入数据库步骤留痕，拒绝黑盒生成；行程可随时回访、生成公开只读链接或一键转成你的创作草稿。
          </p>

          <ol class="pipeline">
            <li v-for="(item, idx) in ENGINE_OVERVIEW" :key="item.agent" class="pipe-node">
              <div class="pipe-top">
                <span class="pipe-badge num">0{{ idx + 1 }}</span>
                <span class="pipe-ico"><Icon :name="item.icon" :size="15" /></span>
                <span class="pipe-agent mono">{{ item.agent }}</span>
              </div>
              <strong class="pipe-stage">{{ item.stage }}</strong>
              <p class="pipe-desc">{{ item.desc }}</p>
            </li>
          </ol>
        </div>

        <div class="card filmstrip-card">
          <div class="row spread film-head">
            <strong class="cap-title">长沙文化地标 · 高德实景库</strong>
            <span class="muted">规划结果自动关联点位实景与核验出处</span>
          </div>
          <div class="film-grid">
            <div v-for="spot in LANDMARK_FILMSTRIP" :key="spot.name" class="film-tile">
              <img
                v-if="!brokenPhotos[spot.photo]"
                :src="spot.photo"
                :alt="spot.name"
                loading="lazy"
                @error="markPhotoBroken(spot.photo)"
              />
              <div v-else class="film-tile-fallback" aria-hidden="true"></div>
              <div class="film-scrim">
                <strong>{{ spot.name }}</strong>
                <span>{{ spot.tag }}</span>
              </div>
            </div>
          </div>
        </div>

        <div class="cap-grid">
          <div v-for="cap in CAPABILITY_CARDS" :key="cap.title" class="card cap-card">
            <span class="cap-ico"><Icon :name="cap.icon" :size="16" /></span>
            <strong class="cap-title">{{ cap.title }}</strong>
            <p class="muted cap-desc">{{ cap.desc }}</p>
          </div>
        </div>
      </div>

      <div v-else-if="phase === 'loading'" class="card loading-stage">
        <div class="row spread">
          <div>
            <p class="section-title flush">助手们正在工作（实时进度）</p>
            <p class="muted stage-hint">每完成一位助手都会实时写入步骤留痕，请稍候。</p>
          </div>
          <button class="btn small" type="button" disabled>生成中…</button>
        </div>

        <div class="progress-bars" aria-hidden="true">
          <div
            v-for="step in displaySteps"
            :key="'bar-' + step.agent"
            class="seg-bar"
            :class="step.state"
          ></div>
        </div>

        <ol class="steps">
          <li v-for="step in displaySteps" :key="step.agent" class="step" :class="step.state">
            <span class="dot" :class="step.state" aria-hidden="true"></span>
            <span class="step-agent mono">{{ step.agent }}</span>
            <span class="step-label">{{ step.label }}</span>
            <span v-if="step.degraded" class="badge step-degraded">已降级兜底</span>
            <span class="muted step-state num">
              {{ stepStateLabel(step.state) }}
              <template v-if="seconds(step.durationMs)"> · {{ seconds(step.durationMs) }}</template>
            </span>
          </li>
        </ol>
      </div>

      <div v-else-if="phase === 'result' && plan" class="stack result-stage">
        <div v-if="degradedBanner.visible" class="degraded-banner" role="status">
          <div class="row spread degraded-head">
            <strong>本次行程启用了降级兜底</strong>
            <button class="btn small" type="button" @click="backToForm">修改条件再规划</button>
          </div>
          <ul class="degraded-list">
            <li v-for="message in degradedBanner.messages" :key="message">{{ message }}</li>
          </ul>
        </div>

        <div class="card result-head-card">
          <div class="row spread">
            <p class="section-title flush">行程结果</p>
            <span class="badge num">{{ cityText }} · {{ plan.days }} 天 · {{ plan.people }} 人</span>
          </div>

          <div class="result-cost num">
            <span>费用区间：</span>
            <strong>{{ costText }}</strong>
            <span v-if="unknownCount" class="muted">（其中 {{ unknownCount }} 个点价格待核实）</span>
          </div>

          <div v-if="plan.steps?.length" class="chips steps-summary num">
            <span v-for="step in plan.steps" :key="step.agent" class="badge step-chip">
              <Icon name="check" :size="12" />
              {{ agentLabel(step.agent) }} · {{ step.status === 'done' ? '完成' : step.status }}
              <template v-if="seconds(step.duration_ms)"> · {{ seconds(step.duration_ms) }}</template>
              <span v-if="step.degraded" class="degraded-inline"> · 已降级兜底</span>
            </span>
          </div>

          <div class="row actions">
            <button
              class="btn small"
              type="button"
              :disabled="converting || draftId !== '' || reorderingDay !== null"
              @click="convertToDraft"
            >
              {{ converting ? '正在转换…' : '转成我的草稿' }}
            </button>
            <button
              v-if="plan.state === 'READY'"
              class="btn ghost small"
              type="button"
              :disabled="undoBlockedReason !== ''"
              :title="undoBlockedReason || (undoLabel ? `撤销：${undoLabel}` : undefined)"
              :aria-label="undoAriaText"
              @click="undoLastEdit"
            >
              撤销上一步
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
          <p v-if="editError" class="error-text" role="alert">{{ editError }}</p>
          <p v-if="draftId" class="ok-text">
            已转成草稿，
            <RouterLink class="link" :to="'/authoring/' + draftId">去编辑这份草稿</RouterLink>
          </p>
        </div>

        <div v-if="days.length" class="card plan-map-card">
          <div class="row spread map-head">
            <p class="section-title flush">行程地图</p>
            <span class="muted">点击点位查看序号，切换天数查看当天动线</span>
          </div>
          <div
            v-if="days.length > 1"
            class="day-tabs"
            role="group"
            aria-label="按天查看行程地图"
          >
            <button
              v-for="(day, dIdx) in days"
              :key="`map-day-${day.day_index ?? dIdx}`"
              type="button"
              class="day-tab"
              :class="{ active: dIdx === activeDayIndex }"
              :aria-pressed="dIdx === activeDayIndex"
              @click="selectMapDay(dIdx)"
            >
              第 {{ day.day_index ?? dIdx + 1 }} 天
            </button>
          </div>
          <RouteMap
            v-if="planMapPins.length"
            :pins="planMapPins"
            :active-pin="activePlanPin"
            :polylines="planMapPolylines"
            @select="selectPlanPin"
          />
          <p v-else class="muted map-empty">这一天还没有带坐标的节点。</p>
        </div>

        <EmptyState
          v-if="!days.length"
          title="这次没有排出日程"
          hint="换个天数或放宽主题，再规划一次试试"
        />

        <section v-for="{ day, intro, items } in dayCards" :key="day.day_index" class="card day-card">
          <div class="row spread day-head-bar">
            <p class="section-title flush">第 {{ day.day_index }} 天</p>
            <span class="badge num">{{ day.items?.length ?? 0 }} 站</span>
          </div>
          <p class="day-intro">
            <span class="badge day-intro-tag">{{ intro.label }}</span>
            {{ intro.text }}
          </p>
          <EmptyState v-if="!day.items?.length" title="这一天还是空的" hint="可以回上一页调整条件" />
          <ol v-else class="items">
            <template v-for="{ item, index, leg, reason } in items" :key="`${day.day_index}-${item.order ?? index}`">
              <li v-if="leg" class="leg-row">
                <span class="leg-text">{{ leg.text }}</span>
                <span v-if="leg.degraded" class="badge leg-estimated">估算</span>
              </li>
              <li class="item item-with-shot">
                <div class="item-body">
                  <div class="row item-head">
                    <span class="order num">{{ item.order ?? index + 1 }}</span>
                    <strong>{{ item.place?.name ?? '待定地点' }}</strong>
                    <span class="badge conf" :class="'conf-' + (item.confidence ?? 'unverified')">
                      {{ confidenceLabel(item.confidence) }}
                    </span>
                  </div>
                  <p class="muted meta num">
                    {{ durationLabel(item.stay_minutes) }} · {{ transportLabel(item.transport) }} ·
                    {{ moneyRange(item.price_min, item.price_max) }}
                  </p>
                  <div class="reason-block">
                    <span class="badge reason-tag" :class="'reason-' + reason.source">
                      {{ reason.label }}
                    </span>
                    <p class="reason">{{ reason.text }}</p>
                  </div>
                  <div v-if="plan.state === 'READY'" class="stop-actions">
                  <button
                    class="stop-action-btn"
                    type="button"
                    :disabled="stopBlockReason(day, index, 'up') !== ''"
                    :title="stopBlockReason(day, index, 'up') || undefined"
                    :aria-label="stopAriaLabel(day, item, index, 'up')"
                    @click="moveStop(day.day_index ?? 0, day.items, index, -1)"
                  >
                    上移
                  </button>
                  <button
                    class="stop-action-btn"
                    type="button"
                    :disabled="stopBlockReason(day, index, 'down') !== ''"
                    :title="stopBlockReason(day, index, 'down') || undefined"
                    :aria-label="stopAriaLabel(day, item, index, 'down')"
                    @click="moveStop(day.day_index ?? 0, day.items, index, 1)"
                  >
                    下移
                  </button>
                  <button
                    class="stop-action-btn danger"
                    type="button"
                    :disabled="stopBlockReason(day, index, 'remove') !== ''"
                    :title="stopBlockReason(day, index, 'remove') || undefined"
                    :aria-label="stopAriaLabel(day, item, index, 'remove')"
                    @click="removeStop(day.day_index ?? 0, day.items, index)"
                  >
                    删除
                  </button>
                </div>
              </div>
              <img
                v-if="stopPhoto(item.place?.name)"
                :src="stopPhoto(item.place?.name)!"
                alt=""
                class="plan-stop-shot"
                loading="lazy"
                @error="markPhotoBroken(stopPhoto(item.place?.name)!)"
              />
            </li>
          </template>
          </ol>
        </section>
      </div>
    </section>
  </div>
</template>

<style scoped>
h1 {
  font-size: 19px;
}

.planner-workbench {
  display: grid;
  grid-template-columns: 380px minmax(0, 1fr);
  gap: 18px;
  align-items: start;
}

.cockpit,
.stage {
  min-width: 0;
}

.cockpit-head {
  margin-bottom: 12px;
}

.cockpit-head p {
  margin: 4px 0 0;
}

.notice {
  border-color: rgba(37, 99, 235, 0.35);
  background: var(--brand-soft);
}

.notice-title {
  margin: 0 0 4px;
}

.notice-desc {
  margin: 0 0 10px;
}

.presets-card {
  padding: 12px 14px;
}

.preset-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.preset-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px;
}

.preset-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 7px 9px;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: #f8fafc;
  color: var(--ink-2);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  text-align: left;
  min-width: 0;
  transition: background-color 140ms ease, border-color 140ms ease, color 140ms ease;
}

.preset-btn span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.preset-btn:hover:not(:disabled) {
  background: var(--brand-soft);
  border-color: rgba(37, 99, 235, 0.35);
  color: var(--brand);
}

.cockpit-status-desc {
  margin: 6px 0 10px;
}

.saved-box {
  margin-bottom: 0;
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
  gap: 8px;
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

.saved-top {
  flex-wrap: wrap;
  gap: 6px;
}

.saved-meta {
  margin: 3px 0 0;
  font-size: 12px;
}

.saved-ops {
  gap: 6px;
}

.error-card {
  border-color: rgba(220, 38, 38, 0.45);
  background: var(--danger-soft);
}

/* 右侧空闲主舞台：深色 4 步引擎导览 */
.stage-idle {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.engine-hero {
  background: linear-gradient(145deg, var(--night) 0%, var(--night-2) 65%, #1e3a8a 100%);
  color: #fff;
  border-radius: 16px;
  padding: 22px 24px;
  box-shadow: var(--shadow-md);
}

.engine-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}

.engine-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 11px;
  border-radius: 999px;
  background: rgba(37, 99, 235, 0.32);
  border: 1px solid rgba(147, 197, 253, 0.45);
  color: #dbeafe;
  font-size: 12px;
  font-weight: 600;
}

.engine-live {
  font-size: 12px;
  color: rgba(226, 232, 240, 0.82);
  padding: 3px 10px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.08);
}

.engine-title {
  margin: 0 0 6px;
  font-size: 20px;
  font-weight: 700;
  color: #fff;
  line-height: 1.35;
}

.engine-sub {
  margin: 0 0 18px;
  font-size: 13.5px;
  color: rgba(226, 232, 240, 0.8);
  line-height: 1.55;
}

.pipeline {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.pipe-node {
  background: rgba(255, 255, 255, 0.06);
  border: 1px solid rgba(255, 255, 255, 0.12);
  border-radius: 12px;
  padding: 13px 14px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.pipe-top {
  display: flex;
  align-items: center;
  gap: 8px;
}

.pipe-badge {
  font-size: 11px;
  font-weight: 700;
  color: #93c5fd;
  padding: 1px 6px;
  border-radius: 6px;
  background: rgba(37, 99, 235, 0.28);
}

.pipe-ico {
  color: #93c5fd;
  display: inline-flex;
}

.pipe-agent {
  margin-left: auto;
  color: rgba(203, 213, 225, 0.72);
  font-size: 11px;
}

.pipe-stage {
  font-size: 14px;
  color: #fff;
}

.pipe-desc {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.5;
  color: rgba(226, 232, 240, 0.76);
}

.cap-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}

.filmstrip-card {
  margin-bottom: 0;
}

.film-head {
  margin-bottom: 10px;
}

.film-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}

.film-tile {
  position: relative;
  height: 98px;
  border-radius: 10px;
  overflow: hidden;
  background: var(--night);
}

.film-tile img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
  transition: transform 220ms ease;
}

.film-tile:hover img {
  transform: scale(1.05);
}

.film-tile-fallback {
  width: 100%;
  height: 100%;
  background: linear-gradient(135deg, #1e293b 0%, #334155 100%);
}

.film-scrim {
  position: absolute;
  inset: auto 0 0 0;
  padding: 16px 9px 7px;
  background: linear-gradient(180deg, transparent 0%, rgba(15, 23, 42, 0.85) 100%);
  color: #fff;
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 6px;
}

.film-scrim strong {
  font-size: 12.5px;
}

.film-scrim span {
  font-size: 11px;
  color: rgba(226, 232, 240, 0.82);
}

.item-with-shot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.item-body {
  flex: 1;
  min-width: 0;
}

.plan-stop-shot {
  width: 108px;
  height: 74px;
  border-radius: 8px;
  object-fit: cover;
  flex-shrink: 0;
  border: 1px solid var(--line-soft);
}

.stop-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 10px;
}

.stop-action-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 44px;
  min-height: 44px;
  padding: 0 12px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: #fff;
  color: var(--ink-2);
  font-size: 13px;
  cursor: pointer;
}

.stop-action-btn:hover:not(:disabled) {
  border-color: var(--brand);
  color: var(--brand);
}

.stop-action-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.stop-action-btn.danger {
  border-color: rgba(220, 38, 38, 0.35);
  color: var(--danger);
}

.stop-action-btn.danger:hover:not(:disabled) {
  background: var(--danger-soft);
  border-color: var(--danger);
}

.cap-card {
  margin-bottom: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.cap-ico {
  width: 30px;
  height: 30px;
  border-radius: 8px;
  background: var(--brand-soft);
  color: var(--brand);
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.cap-title {
  font-size: 14px;
  color: var(--ink);
}

.cap-desc {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.5;
}

/* 加载中 4 段脉冲进度条 */
.loading-stage {
  padding: 20px;
}

.stage-hint {
  margin: 4px 0 0;
}

.progress-bars {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
  margin: 16px 0;
}

.seg-bar {
  height: 6px;
  border-radius: 999px;
  background: var(--line);
}

.seg-bar.done {
  background: var(--ok);
}

.seg-bar.running {
  background: var(--brand);
  animation: pulse 1.1s ease-in-out infinite;
}

.seg-bar.failed {
  background: var(--danger);
}

.steps {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.step {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 10px;
  background: #f8fafc;
  border: 1px solid var(--line-soft);
  font-size: 13.5px;
  flex-wrap: wrap;
}

.step.running {
  border-color: rgba(37, 99, 235, 0.4);
  background: var(--brand-soft);
}

.step.done {
  border-color: rgba(5, 150, 105, 0.25);
  background: var(--ok-soft);
}

.step-agent {
  color: var(--muted);
  min-width: 78px;
}

.step-state {
  margin-left: auto;
}

.dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: #cbd5e1;
  flex: none;
}

.dot.running {
  background: var(--brand);
  animation: pulse 1.1s ease-in-out infinite;
}

.dot.done {
  background: var(--ok);
}

.dot.failed {
  background: var(--danger);
}

@keyframes pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.45;
  }
}

/* 结果看板 */
.section-title.flush,
.ok-text.flush {
  margin: 0;
}

.row.spread {
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.result-cost {
  margin: 10px 0 0;
  font-size: 14px;
}

.steps-summary {
  margin: 10px 0 0;
}

.step-chip {
  background: var(--ok-soft);
  color: var(--ok);
}

.step-degraded {
  background: var(--amber-soft);
  color: var(--amber);
}

.degraded-inline {
  color: var(--amber);
}

.degraded-banner {
  padding: 12px 14px;
  border-radius: 12px;
  background: var(--amber-soft);
  border: 1px solid rgba(217, 119, 6, 0.3);
  color: #92400e;
}

.degraded-head {
  align-items: center;
}

.degraded-head strong {
  font-size: 13.5px;
}

.degraded-list {
  margin: 8px 0 0;
  padding-left: 18px;
  font-size: 13px;
  line-height: 1.6;
}

.row.actions {
  margin: 14px 0 4px;
  flex-wrap: wrap;
}

.share-box {
  margin-top: 8px;
  padding: 9px 12px;
  border-radius: 10px;
  background: #f8fafc;
  border: 1px solid var(--line);
}

.share-url {
  margin: 4px 0 0;
  font-size: 12px;
  word-break: break-all;
}

.ok-text {
  color: var(--ok);
  font-size: 13px;
}

.link {
  color: var(--brand);
  text-decoration: underline;
}

.day-head-bar {
  margin-bottom: 10px;
}

.plan-map-card .map-head {
  margin-bottom: 10px;
}

.day-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 10px;
}

.day-tab {
  border: 1px solid var(--line);
  border-radius: 999px;
  background: #fff;
  color: var(--ink-2);
  padding: 4px 12px;
  font-size: 12.5px;
  cursor: pointer;
}

.day-tab.active {
  background: var(--brand);
  border-color: var(--brand);
  color: #fff;
  font-weight: 600;
}

.map-empty {
  margin: 0;
}

.day-intro {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin: 0 0 12px;
  font-size: 13.5px;
  line-height: 1.6;
  color: var(--ink-2);
}

.day-intro-tag {
  flex: none;
  background: var(--brand-soft);
  color: var(--brand);
}

.leg-row {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-left: 10px;
  font-size: 12.5px;
  color: var(--muted);
  line-height: 1.5;
}

.leg-estimated {
  background: var(--amber-soft);
  color: var(--amber);
}

.reason-block {
  margin-top: 6px;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
}

.reason-block .reason {
  margin-top: 0;
}

.reason-tag {
  background: #f1f5f9;
  color: var(--muted);
}

.reason-tag.reason-ai {
  background: var(--brand-soft);
  color: var(--brand);
}

.reason-tag.reason-rule,
.reason-tag.reason-tags {
  background: var(--amber-soft);
  color: var(--amber);
}

.items {
  list-style: none;
  margin: 0;
  padding: 0 0 0 10px;
  border-left: 2px solid var(--line);
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.item {
  position: relative;
  padding: 10px 12px;
  margin-left: 10px;
  border-radius: 10px;
  background: #f8fafc;
  border: 1px solid var(--line-soft);
}

.item-head {
  flex-wrap: wrap;
  gap: 8px;
}

.order {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 22px;
  height: 22px;
  padding: 0 6px;
  border-radius: 999px;
  background: var(--night);
  color: #fff;
  font-size: 11.5px;
  font-weight: 650;
}

.meta {
  margin: 6px 0 0;
}

.reason {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--ink-2);
  line-height: 1.5;
}

.conf-verified {
  background: var(--ok-soft);
  color: var(--ok);
}

.conf-likely {
  background: var(--amber-soft);
  color: var(--amber);
}

.conf-unverified {
  background: var(--danger-soft);
  color: var(--danger);
}

.danger-btn {
  border-color: rgba(220, 38, 38, 0.35);
  color: var(--danger);
}

.danger-btn:hover:not(:disabled) {
  background: var(--danger-soft);
  border-color: var(--danger);
}

@media (max-width: 1023px) {
  .planner-workbench {
    grid-template-columns: 1fr;
  }

  .pipeline,
  .cap-grid {
    grid-template-columns: 1fr;
  }

  .film-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .plan-stop-shot {
    width: 84px;
    height: 62px;
  }
}

@media (max-width: 639px) {
  .stop-actions .stop-action-btn {
    flex: 1;
  }
}
</style>
