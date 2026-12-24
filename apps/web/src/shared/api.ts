/**
 * 统一请求封装。页面里不要直接 fetch。
 *
 * 约定（见 docs/03-接口契约规范.md）：
 * - 前缀 /api/v1，由 vite 代理到后端
 * - 写操作自动带 Idempotency-Key
 * - 非 2xx 抛 ApiError，页面按 code 分支而不是 message 文案
 * - 访问令牌过期（401）时用 refresh_token 换一次并重试，换不到才清登录态
 */

import { MockError, handleMock } from './mock/handlers'
import { readItem, removeItem, writeItem } from './storage'
import { safeUuid } from './uuid'

export interface ApiErrorBody {
  error: { code: string; message: string; request_id?: string; details?: unknown[] }
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly requestId?: string,
    readonly details?: unknown[],
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

const BASE = '/api/v1'
const TOKEN_KEY = 'cw_token'
/** 与 shared/session.ts 里同一把钥匙：token 存 cw_token，刷新令牌存 cw_refresh_token */
const REFRESH_KEY = 'cw_refresh_token'

/**
 * 假数据开关。开发环境默认开，接口就绪后 `pnpm dev:real`（即 VITE_USE_MOCK=false）走真接口。
 * 页面永远只调 api.get/post/patch/del，不要自己判断 USE_MOCK。
 */
const mockFlag = import.meta.env.VITE_USE_MOCK
export const USE_MOCK =
  mockFlag === 'true' ? true : mockFlag === 'false' ? false : import.meta.env.DEV

function uuid(): string {
  return safeUuid()
}

let accessToken: string | null = readItem(TOKEN_KEY)
/** 单调递增的会话代际号：登出/失效时递增，防止飞行中的 /auth/refresh 完成后把旧会话重新写盘 */
let sessionEpoch = 0

export function setToken(token: string | null): void {
  if (!token) sessionEpoch += 1
  accessToken = token
  if (token) writeItem(TOKEN_KEY, token)
  else removeItem(TOKEN_KEY)
}

/** 刷新令牌也失效时调用，把本地登录态清干净，避免页面反复 401 */
export function clearSessionTokens(): void {
  setToken(null)
  removeItem(REFRESH_KEY)
}

/**
 * 登录态被服务端判定失效时广播：session.ts 收到后把 cw_user 一起清掉。
 * 这里不直接 import session，避免 api ↔ session 循环依赖；页面想跳登录页也监听这个事件。
 */
export const SESSION_EXPIRED_EVENT = 'cw:session-expired'

function expireSession(): void {
  clearSessionTokens()
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT))
  }
}

interface RequestOptions extends RequestInit {
  /** 写操作默认带 Idempotency-Key；只读或后端没要求的请求可以关掉 */
  idempotent?: boolean
  /** 调用方自己握着幂等键：同一份提交意图重试时必须复用，否则后端会记成两单 */
  idempotencyKey?: string
  /** 强制走 shared/mock（接口未接入的页面用），即使已切到真接口 */
  forceMock?: boolean
}

function buildHeaders(init: RequestOptions, token: string | null): Headers {
  const headers = new Headers(init.headers)
  headers.set('Accept', 'application/json')
  if (init.body) headers.set('Content-Type', 'application/json')
  if (token) headers.set('Authorization', `Bearer ${token}`)
  const isWrite = (init.method ?? 'GET').toUpperCase() !== 'GET'
  if (init.idempotencyKey) {
    headers.set('Idempotency-Key', init.idempotencyKey)
  } else if (init.idempotent ?? isWrite) {
    headers.set('Idempotency-Key', uuid())
  }
  return headers
}

async function parseBody<T>(res: Response): Promise<T> {
  if (res.status === 204) return undefined as T

  const text = await res.text()
  let data: unknown = null
  if (text) {
    try {
      data = JSON.parse(text)
    } catch {
      // 网关/nginx 出错时返回的是 HTML，不能让页面崩在 JSON.parse 上
      throw new ApiError(
        res.status,
        'BAD_RESPONSE',
        res.ok ? '响应格式不是 JSON' : `请求失败（${res.status}）`,
      )
    }
  }

  if (!res.ok) {
    // FastAPI 自己的错误体是 {"detail": "Not Found"}，没有 error 信封；
    // 直接取 err.error.code 会抛 TypeError，把真正的状态码埋掉。
    const envelope = (data as ApiErrorBody | null)?.error
    throw new ApiError(
      res.status,
      envelope?.code ?? 'UNKNOWN',
      envelope?.message ?? `请求失败（${res.status}）`,
      envelope?.request_id,
      envelope?.details,
    )
  }
  return data as T
}

/**
 * 默认 15s 超时：接口慢到这一步页面早就该给重试入口了，
 * 继续挂着只会留下一个永远转圈的 loading。
 */
export const REQUEST_TIMEOUT_MS = 15_000

/**
 * 一次请求 = 一个 AbortController：
 * - 计时器到点 → 主动 abort，并标记 timedOut，外面看到的一定是 TIMEOUT；
 * - 调用方传了 init.signal → 把它的 abort 转发进来，且不会被误判成超时；
 * - 无论哪条路结束都清掉计时器与监听，组件卸载后不留悬挂请求。
 */
export interface ApiResponseMeta<T> {
  data: T | null
  status: number
  etag: string | null
  notModified: boolean
}

async function sendRaw<T>(
  path: string,
  init: RequestOptions,
  token: string | null,
): Promise<ApiResponseMeta<T>> {
  const controller = new AbortController()
  const external = init.signal
  let timedOut = false

  const timer = setTimeout(() => {
    timedOut = true
    controller.abort()
  }, REQUEST_TIMEOUT_MS)

  const forwardAbort = (): void => controller.abort()
  if (external) {
    if (external.aborted) controller.abort()
    else external.addEventListener('abort', forwardAbort, { once: true })
  }

  try {
    const res = await fetch(BASE + path, {
      method: init.method,
      body: init.body,
      headers: buildHeaders(init, token),
      signal: controller.signal,
    })
    const etag = res.headers.get('ETag')
    if (res.status === 304) {
      return { data: null, status: 304, etag, notModified: true }
    }
    return { data: await parseBody<T>(res), status: res.status, etag, notModified: false }
  } catch (error) {
    if (timedOut) {
      throw new ApiError(408, 'TIMEOUT', '请求超时（15 秒），请稍后重试')
    }
    // 外部取消是正常流程（切页/卸载），不能包装成网络错误让页面弹红条
    if (external?.aborted) {
      throw new ApiError(0, 'ABORTED', '请求已取消')
    }
    if (error instanceof ApiError) throw error
    throw new ApiError(0, 'NETWORK_ERROR', '网络连接失败，请检查网络后重试')
  } finally {
    clearTimeout(timer)
    external?.removeEventListener('abort', forwardAbort)
  }
}

interface RefreshResponse {
  access_token?: string
  refresh_token?: string
  error?: { code?: string; message?: string }
}

/** 多个请求同时撞上 401 时只发一次刷新，其余等同一个 promise */
let refreshing: Promise<string> | null = null

async function refreshAccessToken(failedToken: string | null): Promise<string> {
  // 并发 401 保护：若前序请求已经把令牌换新，直接复用新令牌重试，
  // 绝不能拿新 refresh_token 再刷一次（后端严格轮换会当场吊销刚换出来的新会话）。
  if (accessToken && accessToken !== failedToken) return accessToken
  if (refreshing) return refreshing
  const refreshToken = readItem(REFRESH_KEY)
  if (!refreshToken) {
    expireSession()
    throw new ApiError(401, 'UNAUTHORIZED', '登录已失效，请重新登录')
  }
  const epochAtStart = sessionEpoch

  const pending = (async () => {
    const controller = new AbortController()
    let timedOut = false
    const timer = setTimeout(() => {
      timedOut = true
      controller.abort()
    }, REQUEST_TIMEOUT_MS)

    let res: Response
    try {
      res = await fetch(BASE + '/auth/refresh', {
        method: 'POST',
        headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: refreshToken }),
        signal: controller.signal,
      })
    } catch {
      if (timedOut) {
        throw new ApiError(408, 'TIMEOUT', '刷新登录态超时，请稍后重试')
      }
      throw new ApiError(0, 'NETWORK_ERROR', '网络连接失败，请检查网络后重试')
    } finally {
      clearTimeout(timer)
    }

    let data: RefreshResponse | null = null
    try {
      data = (await res.json()) as RefreshResponse
    } catch {
      data = null
    }

    // 刷新飞行期间若用户主动登出或会话已被清空，丢弃响应防止把旧 token 回写。
    if (epochAtStart !== sessionEpoch) {
      throw new ApiError(401, 'UNAUTHORIZED', '登录已失效，请重新登录')
    }

    if (!res.ok || !data?.access_token) {
      // 只有服务端明确拒绝（401/403）才清登录态：5xx 或网关错误时保留凭证，
      // 否则一次网络抖动就把用户踢下线。
      if (res.status === 401 || res.status === 403) expireSession()
      throw new ApiError(
        res.status,
        data?.error?.code ?? 'UNAUTHORIZED',
        data?.error?.message ?? '登录已失效，请重新登录',
      )
    }
    setToken(data.access_token)
    if (data.refresh_token) writeItem(REFRESH_KEY, data.refresh_token)
    return data.access_token
  })()

  refreshing = pending
  try {
    return await pending
  } finally {
    refreshing = null
  }
}

async function requestWithMeta<T>(
  path: string,
  init: RequestOptions = {},
): Promise<ApiResponseMeta<T>> {
  const method = (init.method ?? 'GET').toUpperCase()

  if (USE_MOCK || init.forceMock) {
    const [pathname, search] = path.split('?')
    const query = new URLSearchParams(search ?? '')
    const body = init.body ? JSON.parse(String(init.body)) : undefined
    const idempotencyKey =
      init.idempotencyKey ?? ((init.idempotent ?? method !== 'GET') ? uuid() : undefined)
    try {
      const data = await handleMock<T>(method, pathname, query, body, accessToken, {
        demo: Boolean(init.forceMock),
        idempotencyKey,
      })
      return { data, status: 200, etag: null, notModified: false }
    } catch (error) {
      if (error instanceof MockError) {
        throw new ApiError(error.status, error.code, error.message)
      }
      throw error
    }
  }

  const sentToken = accessToken
  try {
    return await sendRaw<T>(path, init, sentToken)
  } catch (error) {
    // 登录/注册/刷新自己返回的 401 是业务结果（密码错、刷新令牌过期），
    // 不能再拿去换令牌：否则 INVALID_CREDENTIALS 会被换成「登录已失效」。
    const isAuthEntry = path.startsWith('/auth/')
    const expired = error instanceof ApiError && error.status === 401
    if (!expired || isAuthEntry) throw error
    const fresh = await refreshAccessToken(sentToken)
    return sendRaw<T>(path, init, fresh)
  }
}

export async function request<T>(path: string, init: RequestOptions = {}): Promise<T> {
  const meta = await requestWithMeta<T>(path, init)
  if (meta.notModified) {
    throw new ApiError(304, 'UNKNOWN', '请求失败（304）')
  }
  return meta.data as T
}

export const api = {
  get: <T>(path: string, init?: RequestInit) => request<T>(path, init),
  /** 需要读取 ETag 或把 304 当作正常结果的 GET；其余请求仍走普通 api.get */
  getWithMeta: <T>(path: string, init?: RequestInit) =>
    requestWithMeta<T>(path, { ...init, method: 'GET' }),
  /** options.idempotencyKey：同一次提交意图重试时复用同一个键，后端才会去重 */
  post: <T>(path: string, body?: unknown, options?: { idempotencyKey?: string }) =>
    request<T>(path, {
      method: 'POST',
      body: body ? JSON.stringify(body) : undefined,
      idempotencyKey: options?.idempotencyKey,
    }),
  patch: <T>(path: string, body: unknown, lockVersion?: number) =>
    request<T>(path, {
      method: 'PATCH',
      body: JSON.stringify(body),
      headers: lockVersion !== undefined ? { 'If-Match': String(lockVersion) } : undefined,
    }),
  /** PUT 是整表替换（如草稿节点），同样靠 If-Match 做乐观锁 */
  put: <T>(path: string, body: unknown, lockVersion: number) =>
    request<T>(path, {
      method: 'PUT',
      body: JSON.stringify(body),
      headers: { 'If-Match': String(lockVersion) },
    }),
  del: <T>(path: string) => request<T>(path, { method: 'DELETE' }),

  /**
   * 接口尚未实现的页面专用：不管 USE_MOCK 与否，都从 shared/mock 取演示数据，
   * 这样切到真接口后这些页面不会 404。后端补上端点后把 api.mock 改回 api 即可。
   */
  mock: {
    get: <T>(path: string) => request<T>(path, { forceMock: true }),
    post: <T>(path: string, body?: unknown) =>
      request<T>(path, {
        method: 'POST',
        body: body ? JSON.stringify(body) : undefined,
        forceMock: true,
      }),
    patch: <T>(path: string, body: unknown, lockVersion: number) =>
      request<T>(path, {
        method: 'PATCH',
        body: JSON.stringify(body),
        headers: { 'If-Match': String(lockVersion) },
        forceMock: true,
      }),
    del: <T>(path: string) => request<T>(path, { method: 'DELETE', forceMock: true }),
  },
}
