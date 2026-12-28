import { computed, readonly, ref } from 'vue'
import { useRoute, useRouter, type RouteLocationRaw, type Router } from 'vue-router'

import { forkRoute as requestForkRoute } from '@/api/endpoints'
import type { Schemas } from '@/api/types'
import { ApiError } from '@/shared/api'
import { isLoggedIn as sessionLoggedIn } from '@/shared/session'
import { safeUuid } from '@/shared/uuid'

type RouteDraft = Schemas['RouteDraft']

export type ForkOutcome = 'revision' | 'independent'

export interface ForkTarget {
  routeId: string
  isAuthor: boolean
}

export interface ForkRouteOptions {
  router?: Pick<Router, 'push'>
  currentPath?: string
  fork?: (routeId: string, idempotencyKey: string) => Promise<RouteDraft>
  loggedIn?: () => boolean
  generateKey?: () => string
}

export function forkActionLabel(isAuthor: boolean): string {
  return isAuthor ? '修订新版' : '复制为草稿'
}

export function forkConfirmMessage(isAuthor: boolean): string {
  return isAuthor
    ? '将基于当前线上版本生成新草稿并关联原路线，修改提审发布后更新线上版本；审发前线上版本不受影响。'
    : '将复制为你的独立新草稿（不含原路线评论、收藏、封面与原作者节点配图），原路线不受影响。'
}

export function forkOutcome(draft: Pick<RouteDraft, 'route_id'>): ForkOutcome {
  return typeof draft.route_id === 'string' && draft.route_id.length > 0 ? 'revision' : 'independent'
}

export function forkOutcomeMessage(outcome: ForkOutcome): string {
  return outcome === 'revision'
    ? '已基于线上版本创建新版草稿，审发前线上版本不受影响。'
    : '已创建独立新草稿，原路线不受影响。'
}

export function forkDestination(draft: Pick<RouteDraft, 'id'>): string {
  return `/authoring/${encodeURIComponent(draft.id)}`
}

export function forkErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 409 && error.code === 'IDEMPOTENCY_KEY_REUSED') {
      return '这次确认的 Idempotency-Key 已用于另一条路线，请关闭后重新发起确认。'
    }
    if (error.status === 409) return error.message || '当前状态无法创建草稿，请稍后重试。'
    if (error.status === 401) return '登录已失效，请重新登录后再试。'
    if (error.status === 404) return error.message || '原路线不存在或已下线，无法创建草稿。'
    if (error.status === 0 || error.code === 'NETWORK_ERROR') return '网络异常，请检查网络后重试。'
    if (error.status === 408 || error.code === 'TIMEOUT') return '请求超时，请稍后重试。'
    return error.message || '创建草稿失败，请稍后重试。'
  }
  if (error instanceof TypeError) return '网络异常，请检查网络后重试。'
  if (error instanceof Error && error.message) return error.message
  return '创建草稿失败，请稍后重试。'
}

export function useForkRoute(options: ForkRouteOptions = {}) {
  const router: Pick<Router, 'push'> = options.router ?? useRouter()
  const liveRoute = options.router && options.currentPath !== undefined ? null : useRoute()
  const currentPath = (): string => options.currentPath ?? liveRoute?.fullPath ?? '/'
  const runFork = options.fork ?? requestForkRoute
  const loggedIn = options.loggedIn ?? (() => sessionLoggedIn.value)
  const generateKey = options.generateKey ?? safeUuid

  const isOpen = ref(false)
  const submitting = ref(false)
  const errorText = ref('')
  const errorCode = ref<string | null>(null)
  const activeRouteId = ref<string | null>(null)
  const activeIsAuthor = ref(false)
  const idempotencyKey = ref<string | null>(null)
  const outcome = ref<ForkOutcome | null>(null)
  const outcomeText = ref('')

  const confirmMessage = computed(() => forkConfirmMessage(activeIsAuthor.value))
  const isKeyReused = computed(() => errorCode.value === 'IDEMPOTENCY_KEY_REUSED')

  function open(target: ForkTarget): void {
    if (submitting.value) return
    if (!loggedIn()) {
      void router.push({ path: '/login', query: { redirect: currentPath() } })
      return
    }
    // 确认框已打开时不换目标也不换 key；只能先关闭，再发起新的确认。
    if (isOpen.value) return
    activeRouteId.value = target.routeId
    activeIsAuthor.value = target.isAuthor
    idempotencyKey.value = generateKey()
    errorText.value = ''
    errorCode.value = null
    outcome.value = null
    outcomeText.value = ''
    isOpen.value = true
  }

  function close(): void {
    if (submitting.value) return
    isOpen.value = false
    errorText.value = ''
    errorCode.value = null
    activeRouteId.value = null
    activeIsAuthor.value = false
    idempotencyKey.value = null
    outcome.value = null
    outcomeText.value = ''
  }

  async function confirm(): Promise<void> {
    const routeId = activeRouteId.value
    const key = idempotencyKey.value
    if (!isOpen.value || submitting.value || !routeId || !key || isKeyReused.value) return
    submitting.value = true
    errorText.value = ''
    errorCode.value = null
    let draft: RouteDraft
    try {
      draft = await runFork(routeId, key)
    } catch (error) {
      errorText.value = forkErrorMessage(error)
      errorCode.value = error instanceof ApiError ? error.code : null
      submitting.value = false
      return
    }
    const result = forkOutcome(draft)
    outcome.value = result
    outcomeText.value = forkOutcomeMessage(result)
    isOpen.value = false
    try {
      await router.push(forkDestination(draft) as RouteLocationRaw)
    } catch {
      // 草稿已经创建，跳转失败不能伪装成创建失败去重试出第二份草稿。
    } finally {
      submitting.value = false
      idempotencyKey.value = null
      activeRouteId.value = null
      activeIsAuthor.value = false
    }
  }

  return {
    isOpen: readonly(isOpen),
    submitting: readonly(submitting),
    errorText: readonly(errorText),
    errorCode: readonly(errorCode),
    isKeyReused,
    activeRouteId: readonly(activeRouteId),
    activeIsAuthor: readonly(activeIsAuthor),
    confirmMessage,
    outcome: readonly(outcome),
    outcomeText: readonly(outcomeText),
    open,
    close,
    confirm,
  }
}
