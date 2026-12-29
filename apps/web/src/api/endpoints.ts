/**
 * 页面唯一的请求入口：路径、方法、请求体与响应形状都在这里对齐，
 * 页面只拿视图模型，不再自己拼 URL 或读 snake_case。
 */
import { api, request } from '@/shared/api'
import type { paths, Schemas } from '@/api/types'

import {
  type AuditLog,
  type Comment,
  type DecisionAction,
  type Page,
  type PendingPlaceFact,
  type PlaceDetail,
  type PlaceFact,
  type Plan,
  type PlanDetail,
  type PlanShare,
  type Publication,
  type PublicationSummary,
  type ReviewTask,
  type RouteDetail,
  type RouteDraft,
  type RouteDraftDetail,
  type RouteSummary,
  type SharedPlanDetail,
  type Submission,
  type SubmissionDetail,
  type UserProfile,
  applyNotificationRead,
  decisionPayload,
  toPage,
} from './adapters'

type RawPage<T> = { items?: T[]; next_cursor?: string | null }
type User = Schemas['User']

const seg = (value: string): string => encodeURIComponent(value)

/** 发现页：query 由页面用 buildRouteQuery 生成，这里只负责归一成分页模型。 */
export async function fetchRoutePage(query: string): Promise<Page<RouteSummary>> {
  const suffix = query ? `?${query}` : ''
  return toPage(await api.get<RawPage<RouteSummary>>(`/routes${suffix}`))
}

export interface FetchHomeOptions {
  city?: string
  ifNoneMatch?: string | null
  signal?: AbortSignal
}

export interface HomeFetchResult {
  /** 304 时没有响应体，由调用方复用自己缓存的 HomeResponse。 */
  data: Schemas['HomeResponse'] | null
  etag: string | null
  notModified: boolean
}

/** 发现页 GET /home：只做条件请求适配，传输、超时、错误信封与 401 刷新统一由 shared/api 处理。 */
export async function fetchHome(options: FetchHomeOptions = {}): Promise<HomeFetchResult> {
  const params = new URLSearchParams()
  const city = options.city?.trim()
  if (city) params.set('city', city)
  const query = params.toString()
  const suffix = query ? `?${query}` : ''
  const ifNoneMatch = options.ifNoneMatch?.trim()
  const meta = await api.getWithMeta<Schemas['HomeResponse']>(`/home${suffix}`, {
    headers: ifNoneMatch ? { 'If-None-Match': ifNoneMatch } : undefined,
    signal: options.signal,
  })
  if (meta.notModified) {
    return { data: null, etag: meta.etag ?? ifNoneMatch ?? null, notModified: true }
  }
  return { data: meta.data, etag: meta.etag, notModified: false }
}

export async function fetchRouteDetail(routeId: string): Promise<RouteDetail> {
  return api.get<RouteDetail>(`/routes/${seg(routeId)}`)
}

/** Fork 已发布路线：无请求体，靠 Idempotency-Key 让同一确认操作的重试落到同一草稿。 */
export async function forkRoute(
  routeId: string,
  idempotencyKey: string,
): Promise<Schemas['RouteDraft']> {
  return api.post<Schemas['RouteDraft']>(`/routes/${seg(routeId)}/fork`, undefined, { idempotencyKey })
}

/** 收藏 / 取消收藏：后端两个方向都返回 204，没有 body，状态只能在本地翻转。 */
export async function setRouteFavorite(routeId: string, favorited: boolean): Promise<boolean> {
  if (favorited) await api.post<void>(`/routes/${seg(routeId)}/favorite`)
  else await api.del<void>(`/routes/${seg(routeId)}/favorite`)
  return favorited
}

/** 评论一页 20 条（契约默认），下一页靠 next_cursor；sortComments 只保证置顶在前。 */
export async function fetchRouteCommentPage(
  routeId: string,
  params: { cursor?: string; limit?: number } = {},
): Promise<Page<Comment>> {
  const search = new URLSearchParams()
  if (params.cursor) search.set('cursor', params.cursor)
  if (params.limit) search.set('limit', String(params.limit))
  const query = search.toString()
  const suffix = query ? `?${query}` : ''
  return toPage(await api.get<RawPage<Comment>>(`/routes/${seg(routeId)}/comments${suffix}`))
}

export async function fetchRouteComments(routeId: string): Promise<Comment[]> {
  return (await fetchRouteCommentPage(routeId)).items
}

export async function createRouteComment(routeId: string, body: string): Promise<Comment> {
  return api.post<Comment>(`/routes/${seg(routeId)}/comments`, { body })
}

export async function pinRouteComment(commentId: string): Promise<Comment> {
  return api.post<Comment>(`/comments/${seg(commentId)}/pin`)
}

const MAX_AUTO_PAGES = 10

function appendUniqueById<T extends { id?: string }>(acc: T[], incoming: readonly T[]): void {
  const seen = new Set(acc.map((item) => item.id).filter(Boolean))
  for (const item of incoming) {
    if (item.id && seen.has(item.id)) continue
    if (item.id) seen.add(item.id)
    acc.push(item)
  }
}

export async function fetchReviewTasks(): Promise<ReviewTask[]> {
  const all: ReviewTask[] = []
  let cursor: string | null = null
  for (let pageIndex = 0; pageIndex < MAX_AUTO_PAGES; pageIndex += 1) {
    const path: string = cursor ? `/review/tasks?cursor=${seg(cursor)}` : '/review/tasks'
    const page: Page<ReviewTask> = toPage(await api.get<RawPage<ReviewTask>>(path))
    appendUniqueById(all, page.items)
    if (!page.nextCursor || page.nextCursor === cursor) break
    cursor = page.nextCursor
  }
  return all
}

export async function claimReviewTask(taskId: string): Promise<ReviewTask> {
  return api.post<ReviewTask>(`/review/tasks/${seg(taskId)}/claim`)
}

export async function decideReviewTask(
  taskId: string,
  action: DecisionAction,
  note: string,
): Promise<ReviewTask> {
  return api.post<ReviewTask>(`/review/tasks/${seg(taskId)}/decision`, decisionPayload(action, note))
}

export async function fetchSubmission(submissionId: string): Promise<SubmissionDetail> {
  return api.get<SubmissionDetail>(`/submissions/${seg(submissionId)}`)
}

/**
 * 发布：审核通过之后由编辑/管理员把这一版上线。
 * 契约要求同时提交版本号与内容 hash —— 「发哪一版、内容是什么」两件事都要对上。
 */
export async function publishSubmission(
  submissionId: string,
  version: { version_id: string; content_hash: string },
): Promise<Publication> {
  return api.post<Publication>(`/submissions/${seg(submissionId)}/publish`, {
    version_id: version.version_id,
    content_hash: version.content_hash,
  })
}

export async function fetchPublications(
  params: { state?: Publication['state']; cursor?: string; limit?: number } = {},
): Promise<Page<PublicationSummary>> {
  const search = new URLSearchParams()
  if (params.state) search.set('state', params.state)
  if (params.cursor) search.set('cursor', params.cursor)
  if (params.limit) search.set('limit', String(params.limit))
  const query = search.toString()
  const suffix = query ? `?${query}` : ''
  return toPage(await api.get<RawPage<PublicationSummary>>(`/publications${suffix}`))
}

export async function unpublishRoute(publicationId: string, reason: string): Promise<Publication> {
  return api.post<Publication>(`/publications/${seg(publicationId)}/unpublish`, {
    reason: reason.trim(),
  })
}

export async function fetchAuditLogs(
  params: {
    object_type?: string
    object_id?: string
    actor_id?: string
    cursor?: string
    limit?: number
  } = {},
): Promise<Page<AuditLog>> {
  const search = new URLSearchParams()
  if (params.object_type?.trim()) search.set('object_type', params.object_type.trim())
  if (params.object_id?.trim()) search.set('object_id', params.object_id.trim())
  if (params.actor_id?.trim()) search.set('actor_id', params.actor_id.trim())
  if (params.cursor) search.set('cursor', params.cursor)
  if (params.limit) search.set('limit', String(params.limit))
  const query = search.toString()
  const suffix = query ? `?${query}` : ''
  return toPage(await api.get<RawPage<AuditLog>>(`/audit-logs${suffix}`))
}

export async function fetchMyDrafts(): Promise<RouteDraft[]> {
  const all: RouteDraft[] = []
  let cursor: string | null = null
  for (let pageIndex = 0; pageIndex < MAX_AUTO_PAGES; pageIndex += 1) {
    const path: string = cursor ? `/route-drafts?cursor=${seg(cursor)}` : '/route-drafts'
    const page: Page<RouteDraft> = toPage(await api.get<RawPage<RouteDraft>>(path))
    appendUniqueById(all, page.items)
    if (!page.nextCursor || page.nextCursor === cursor) break
    cursor = page.nextCursor
  }
  return all
}

/** 创作页选点：自动循游标拉齐全部已核验点位（兼容 >50 点的长沙全量点位库）。 */
export async function fetchAllPlaces(): Promise<Schemas['Place'][]> {
  const all: Schemas['Place'][] = []
  let cursor: string | null = null
  for (let pageIndex = 0; pageIndex < MAX_AUTO_PAGES; pageIndex += 1) {
    const path: string = cursor ? `/places?limit=50&cursor=${seg(cursor)}` : '/places?limit=50'
    const page: Page<Schemas['Place']> = toPage(await api.get<RawPage<Schemas['Place']>>(path))
    appendUniqueById(all, page.items)
    if (!page.nextCursor || page.nextCursor === cursor) break
    cursor = page.nextCursor
  }
  return all
}

export async function createDraft(input: Schemas['RouteDraftCreate']): Promise<RouteDraft> {
  return api.post<RouteDraft>('/route-drafts', input)
}

export async function fetchDraftDetail(draftId: string): Promise<RouteDraftDetail> {
  return api.get<RouteDraftDetail>(`/route-drafts/${seg(draftId)}`)
}

export async function patchDraft(
  draftId: string,
  patch: Schemas['RouteDraftPatch'],
  lockVersion: number,
): Promise<RouteDraft> {
  return api.patch<RouteDraft>(`/route-drafts/${seg(draftId)}`, patch, lockVersion)
}

export async function deleteDraft(draftId: string): Promise<void> {
  await api.del<void>(`/route-drafts/${seg(draftId)}`)
}

export async function fetchPlaceDetail(placeId: string): Promise<PlaceDetail> {
  return api.get<PlaceDetail>(`/places/${seg(placeId)}`)
}

export async function contributePlaceFact(
  placeId: string,
  input: Schemas['PlaceContributionInput'],
): Promise<PlaceFact> {
  return api.post<PlaceFact>(`/places/${seg(placeId)}/contributions`, input)
}

export async function askPlaceQa(
  placeId: string,
  question: string,
): Promise<Schemas['PlaceQaOutput']> {
  return api.post<Schemas['PlaceQaOutput']>(`/places/${seg(placeId)}/qa`, {
    question: question.trim(),
  })
}

export async function fetchPendingFacts(
  params: { status?: 'pending' | 'verified' | 'rejected'; q?: string; cursor?: string; limit?: number } = {},
): Promise<Page<PendingPlaceFact>> {
  const search = new URLSearchParams()
  if (params.status) search.set('status', params.status)
  if (params.q) search.set('q', params.q)
  if (params.cursor) search.set('cursor', params.cursor)
  if (params.limit != null) search.set('limit', String(params.limit))
  const query = search.toString()
  const suffix = query ? `?${query}` : ''
  return toPage(await api.get<RawPage<PendingPlaceFact>>(`/places/facts/pending${suffix}`))
}

export async function moderatePlaceFact(
  placeId: string,
  factId: string,
  input: Schemas['PlaceFactModerationInput'],
): Promise<PendingPlaceFact> {
  return api.patch<PendingPlaceFact>(
    `/places/${seg(placeId)}/facts/${seg(factId)}`,
    input,
  )
}

/**
 * 整表替换草稿节点。契约把 If-Match 标成必填：不带就是 422，
 * 带了但落后于库里的 lock_version 是 412 STALE_DRAFT_VERSION。
 */
export async function replaceDraftNodes(
  draftId: string,
  nodes: Schemas['RouteNodeInput'][],
  lockVersion: number,
): Promise<RouteDraftDetail> {
  return api.put<RouteDraftDetail>(`/route-drafts/${seg(draftId)}/nodes`, { nodes }, lockVersion)
}

export async function submitDraft(draftId: string, note?: string): Promise<Submission> {
  const body = note?.trim() ? { note: note.trim() } : {}
  return api.post<Submission>(`/route-drafts/${seg(draftId)}/submit`, body)
}

export async function withdrawDraft(draftId: string): Promise<RouteDraft> {
  return api.post<RouteDraft>(`/route-drafts/${seg(draftId)}/withdraw`)
}

/** 通知已读：204 无 body，返回值只是把本地那份补上 read_at。 */
export async function markNotificationRead(notification: { id?: string; read_at?: string | null }) {
  if (!notification.id) return notification
  await api.post<void>(`/notifications/${seg(notification.id)}/read`)
  return applyNotificationRead(notification)
}

export async function fetchUserProfile(userId: string): Promise<UserProfile> {
  return api.get<UserProfile>(`/users/${seg(userId)}/profile`)
}

export async function updateMyBio(bio: string | null): Promise<User> {
  return api.patch<User>('/users/me', { bio })
}

export async function fetchMyPlans(
  params: { cursor?: string; limit?: number } = {},
): Promise<Page<Plan>> {
  const search = new URLSearchParams()
  if (params.cursor) search.set('cursor', params.cursor)
  if (params.limit) search.set('limit', String(params.limit))
  const query = search.toString()
  const suffix = query ? `?${query}` : ''
  return toPage(await api.get<RawPage<Plan>>(`/plans${suffix}`))
}

export async function fetchPlanDetail(planId: string): Promise<PlanDetail> {
  return api.get<PlanDetail>(`/plans/${seg(planId)}`)
}

export async function deletePlan(planId: string): Promise<void> {
  await api.del<void>(`/plans/${seg(planId)}`)
}

/**
 * 单日调序/删点：直接 PATCH 当天最新的 place_ids，返回重算后的完整 PlanDetail。
 * 不能用 api.patch——它的第三个参数是草稿锁版本 If-Match，这里按写请求自动带幂等键。
 */
export async function reorderPlanDay(
  planId: string,
  dayIndex: number,
  placeIds: string[],
  idempotencyKey?: string,
): Promise<PlanDetail> {
  return request<PlanDetail>(`/plans/${seg(planId)}/days/${encodeURIComponent(String(dayIndex))}`, {
    method: 'PATCH',
    body: JSON.stringify({ place_ids: placeIds }),
    idempotencyKey,
  })
}

export async function sharePlan(planId: string): Promise<PlanShare> {
  return api.post<PlanShare>(`/plans/${seg(planId)}/share`)
}

export async function fetchSharedPlan(shareToken: string): Promise<SharedPlanDetail> {
  return api.get<SharedPlanDetail>(`/plans/shared/${seg(shareToken)}`)
}

/** /media/intent 的请求体在契约里是内联类型，没有独立的 schema 名字。 */
export type MediaIntentInput =
  paths['/media/intent']['post']['requestBody']['content']['application/json']

export async function createMediaIntent(
  input: MediaIntentInput,
  idempotencyKey?: string,
): Promise<Schemas['MediaIntent']> {
  return api.post<Schemas['MediaIntent']>(
    '/media/intent',
    input,
    idempotencyKey ? { idempotencyKey } : undefined,
  )
}

export async function completeMediaUpload(mediaId: string): Promise<Schemas['MediaAsset']> {
  return api.post<Schemas['MediaAsset']>(`/media/${seg(mediaId)}/complete`)
}

export async function fetchMediaAsset(
  mediaId: string,
  signal?: AbortSignal,
): Promise<Schemas['MediaAsset']> {
  return api.get<Schemas['MediaAsset']>(`/media/${seg(mediaId)}`, signal ? { signal } : undefined)
}

/** 只供后台清理使用；解除封面绑定不能调用它。 */
export async function deleteMediaAsset(mediaId: string): Promise<void> {
  await api.del<void>(`/media/${seg(mediaId)}`)
}
