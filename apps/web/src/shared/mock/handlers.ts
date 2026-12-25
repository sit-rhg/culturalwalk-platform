/**
 * 假数据分发器。仅在 USE_MOCK 时被 shared/api.ts 调用，接口就绪后关开关即可。
 *
 * 只在内存里改数据：刷新页面恢复初始 fixtures（前端演示够用，也不需要后端）。
 */

import type { Schemas } from '@/api/types'

import { PLACES, PLACE_MAP } from './places'
import { COMMENTS, ROUTES, buildRouteDetail } from './routes'
import {
  DEMO_PASSWORD,
  DRAFTS,
  DRAFT_NODES,
  NOTIFICATIONS,
  REVIEW_QUEUE,
  REVIEW_TASKS,
  SUBMISSIONS,
  USERS,
  USER_MAP,
  buildPlan,
  buildProfile,
  makeId,
} from './workspace'

type Comment = Schemas['Comment']
type Notification = Schemas['Notification']
type PendingPlaceFact = Schemas['PendingPlaceFact']
type Place = Schemas['Place']
type PlaceFact = Schemas['PlaceFact']
type PlanInput = Schemas['PlanInput']
type ReviewTask = Schemas['ReviewTask']
type RouteDraft = Schemas['RouteDraft']
type RouteDraftDetail = Schemas['RouteDraftDetail']
type RouteSummary = Schemas['RouteSummary']
type Submission = Schemas['Submission']
type TokenPair = Schemas['TokenPair']
type User = Schemas['User']

export class MockError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message)
    this.name = 'MockError'
  }
}

const TOKEN_PREFIX = 'mock-token:'

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

function tokenFor(userId: string): string {
  return TOKEN_PREFIX + userId
}

function userFromToken(token: string | null): User | null {
  if (!token || !token.startsWith(TOKEN_PREFIX)) return null
  return USER_MAP[token.slice(TOKEN_PREFIX.length)] ?? null
}

/**
 * 演示用户：api.mock 在真接口模式下没有 mock-token，退回审核编辑（权限最全），
 * 否则「接口未接入」的页面只能看到 401，连演示都演示不了。
 */
const DEMO_USER = USERS.find((user) => user.role === 'admin') ?? USERS[0]

function tokenPair(user: User): TokenPair {
  return {
    access_token: tokenFor(user.id),
    refresh_token: tokenFor(user.id),
    expires_in: 7200,
    user,
  }
}

/* ---------------- 内存状态（刷新即还原） ---------------- */

const state = {
  routes: [...ROUTES],
  comments: [...COMMENTS],
  drafts: [...DRAFTS],
  draftNodes: JSON.parse(JSON.stringify(DRAFT_NODES)) as typeof DRAFT_NODES,
  submissions: [...SUBMISSIONS],
  submissionDrafts: new Map<string, string>(),
  reviewTasks: REVIEW_TASKS.map((task) => ({ ...task })),
  notifications: [...NOTIFICATIONS],
  favorites: new Set<string>(),
  plans: new Map<string, Schemas['PlanDetail']>(),
  rejectedFacts: [] as PendingPlaceFact[],
}

const DEFAULT_FACT_UPDATED_AT = '2026-04-01T00:00:00Z'

interface FactMeta {
  submitted_by: string | null
  review_note: string | null
  reject_reason: string | null
  updated_at: string
}

const factMeta = new Map<string, FactMeta>([
  [
    'f-004',
    {
      submitted_by: '陈游客',
      review_note: null,
      reject_reason: null,
      updated_at: '2026-05-02T09:00:00Z',
    },
  ],
  [
    'f-101',
    {
      submitted_by: '林溪',
      review_note: null,
      reject_reason: null,
      updated_at: '2026-05-05T10:30:00Z',
    },
  ],
])

const clueSeedPlace = PLACE_MAP['p-yuelushuyuan']
if (clueSeedPlace && !(clueSeedPlace.facts ?? []).some((fact) => fact.id === 'f-101')) {
  clueSeedPlace.facts = [
    ...(clueSeedPlace.facts ?? []),
    {
      id: 'f-101',
      claim: '“自卑亭”一名取自《中庸》“登高必自卑，行远必自迩”。',
      confidence: 'unverified',
      sources: [
        {
          id: 'src-101',
          title: '岳麓书院 · 自卑亭',
          url: 'https://example.org/yuelu-zibei',
          publisher: '岳麓书院',
        },
      ],
    },
  ]
}

function costOf(nodes: NonNullable<RouteDraftDetail['nodes']>) {
  let min = 0
  let max = 0
  let unknown = 0
  for (const node of nodes) {
    if (node.price_min == null && node.price_max == null) {
      unknown += 1
      continue
    }
    min += node.price_min ?? node.price_max ?? 0
    max += node.price_max ?? node.price_min ?? 0
  }
  return { min_total: min, max_total: max, currency: 'CNY', unknown_count: unknown }
}

function findDraft(id: string): RouteDraft | undefined {
  return state.drafts.find((draft) => draft.id === id)
}

function requireDraft(id: string): RouteDraft {
  const draft = findDraft(id)
  if (!draft) throw new MockError(404, 'DRAFT_NOT_FOUND', '草稿不存在')
  return draft
}

function editable(draft: RouteDraft): void {
  if (draft.state !== 'EDITING') {
    throw new MockError(409, 'DRAFT_LOCKED', '草稿已提交审核，不能再改')
  }
}

function draftWithNodes(id: string): RouteDraftDetail {
  const draft = requireDraft(id)
  const nodes = state.draftNodes[id] ?? []
  return { ...draft, nodes: nodes.map((node) => ({ ...node })), cost: costOf(nodes) }
}

function nowIso(): string {
  return new Date().toISOString()
}

function requireModerator(user: User | null): User {
  if (!user) throw new MockError(401, 'UNAUTHORIZED', '请先登录')
  if (user.role !== 'admin' && user.role !== 'editor') {
    throw new MockError(403, 'FORBIDDEN', '需要审核权限')
  }
  return user
}

function ensureFactMeta(factId: string): FactMeta {
  let meta = factMeta.get(factId)
  if (!meta) {
    meta = {
      submitted_by: null,
      review_note: null,
      reject_reason: null,
      updated_at: DEFAULT_FACT_UPDATED_AT,
    }
    factMeta.set(factId, meta)
  }
  return meta
}

function pendingFactView(place: Place, fact: PlaceFact): PendingPlaceFact {
  const meta = factMeta.get(fact.id)
  return {
    fact_id: fact.id,
    place_id: place.id,
    place_name: place.name,
    topic: place.culture_tags?.[0] ?? null,
    claim: fact.claim,
    confidence: fact.confidence,
    source: fact.sources?.[0] ? { ...fact.sources[0] } : null,
    submitted_by: meta?.submitted_by ?? null,
    review_note: meta?.review_note ?? null,
    reject_reason: meta?.reject_reason ?? null,
    updated_at: meta?.updated_at ?? DEFAULT_FACT_UPDATED_AT,
  }
}

function collectClues(status: 'pending' | 'verified' | 'rejected'): PendingPlaceFact[] {
  let items: PendingPlaceFact[]
  if (status === 'rejected') {
    items = state.rejectedFacts.map((item) => ({
      ...item,
      source: item.source ? { ...item.source } : null,
    }))
  } else {
    items = []
    for (const place of PLACES) {
      for (const fact of place.facts ?? []) {
        const matched =
          status === 'pending'
            ? fact.confidence === 'unverified'
            : fact.confidence === 'verified' || fact.confidence === 'likely'
        if (matched) items.push(pendingFactView(place, fact))
      }
    }
  }
  items.sort(
    (a, b) => b.updated_at.localeCompare(a.updated_at) || a.fact_id.localeCompare(b.fact_id),
  )
  return items
}

function matchesClueQuery(item: PendingPlaceFact, q: string): boolean {
  if (!q) return true
  return [item.place_name, item.claim, item.source?.title, item.submitted_by, item.reject_reason]
    .filter((part): part is string => typeof part === 'string')
    .some((part) => part.toLowerCase().includes(q))
}

function cloneClue(item: PendingPlaceFact): PendingPlaceFact {
  return { ...item, source: item.source ? { ...item.source } : null }
}

interface ClueCursor {
  updated_at: string
  fact_id: string
}

function encodeClueCursor(item: PendingPlaceFact): string {
  const encoded = btoa(JSON.stringify({ updated_at: item.updated_at, fact_id: item.fact_id }))
  return encoded.replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
}

function decodeClueCursor(raw: string): ClueCursor {
  try {
    const base64 = raw.replace(/-/g, '+').replace(/_/g, '/')
    const padded = base64 + '='.repeat((4 - (base64.length % 4)) % 4)
    const parsed = JSON.parse(atob(padded)) as Partial<ClueCursor>
    if (
      typeof parsed.updated_at !== 'string' ||
      typeof parsed.fact_id !== 'string' ||
      !parsed.fact_id ||
      Number.isNaN(Date.parse(parsed.updated_at))
    ) {
      throw new Error('invalid cursor')
    }
    return { updated_at: parsed.updated_at, fact_id: parsed.fact_id }
  } catch {
    throw new MockError(400, 'BAD_REQUEST', '分页游标不合法')
  }
}

function isAfterClueCursor(item: PendingPlaceFact, cursor: ClueCursor): boolean {
  const timeOrder = item.updated_at.localeCompare(cursor.updated_at)
  if (timeOrder !== 0) return timeOrder < 0
  return item.fact_id.localeCompare(cursor.fact_id) > 0
}

function bump(draft: RouteDraft): void {
  draft.lock_version += 1
  draft.updated_at = nowIso()
}

function durationIn(range: string, minutes: number | null | undefined): boolean {
  if (minutes == null) return false
  const [from, to] = range.split('-')
  const lo = Number(from || 0)
  const hi = to ? Number(to) : Number.POSITIVE_INFINITY
  return minutes >= lo && minutes <= hi
}

function filteredRoutes(query: URLSearchParams): RouteSummary[] {
  const q = (query.get('q') ?? '').trim().toLowerCase()
  const theme = query.get('theme') ?? ''
  const audience = query.get('audience') ?? ''
  const duration = query.get('duration') ?? ''
  const channel = query.get('channel') ?? ''
  const budgetMaxRaw = query.get('budget_max')
  const budgetMax = budgetMaxRaw !== null && budgetMaxRaw !== '' ? Number(budgetMaxRaw) : null
  return state.routes.filter((route) => {
    if (theme && !(route.theme_tags ?? []).includes(theme)) return false
    if (audience && !(route.audience ?? []).includes(audience as never)) return false
    if (channel && route.channel !== channel) return false
    if (duration && !durationIn(duration, route.duration_minutes)) return false
    if (budgetMax !== null && Number.isFinite(budgetMax)) {
      const minCost = route.cost?.min_total ?? 0
      if (minCost > budgetMax) return false
    }
    if (q) {
      const hay = (route.title + ' ' + (route.summary ?? '') + ' ' + (route.theme_tags ?? []).join(' ')).toLowerCase()
      if (!hay.includes(q)) return false
    }
    return true
  })
}

/* ---------------- 路由表 ---------------- */

interface Ctx {
  query: URLSearchParams
  body: Record<string, unknown>
  user: User | null
}

type Handler = (ctx: Ctx, params: Record<string, string>) => unknown | Promise<unknown>

const table: Array<[string, string, Handler]> = [
  ['POST', '/auth/register', ({ body }) => {
    const username = String(body.username ?? '').trim()
    const password = String(body.password ?? '')
    if (username.length < 2) throw new MockError(422, 'VALIDATION_FAILED', '用户名至少 2 个字')
    if (password.length < 6) throw new MockError(422, 'VALIDATION_FAILED', '密码至少 6 位')
    const existing = USERS.find((user) => user.username === username)
    if (existing) throw new MockError(409, 'USERNAME_TAKEN', '这个用户名已经被用了')
    const user: User = { id: makeId('u'), username, role: 'user', bio: '', created_at: nowIso() }
    USERS.push(user)
    USER_MAP[user.id] = user
    return tokenPair(user)
  }],

  ['POST', '/auth/login', ({ body }) => {
    const username = String(body.username ?? '').trim()
    const password = String(body.password ?? '')
    const user = USERS.find((item) => item.username === username)
    if (!user || (password !== DEMO_PASSWORD && password !== 'admin123')) {
      throw new MockError(401, 'INVALID_CREDENTIALS', '用户名或密码不对（演示密码 cw123456）')
    }
    return tokenPair(user)
  }],

  ['POST', '/auth/refresh', ({ body }) => {
    const user = userFromToken(String(body.refresh_token ?? ''))
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '登录已失效，请重新登录')
    return tokenPair(user)
  }],

  ['POST', '/auth/logout', () => undefined],

  ['GET', '/users/me', ({ user }) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '请先登录')
    return user
  }],

  ['PATCH', '/users/me', ({ user, body }) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '请先登录')
    const raw = body.bio
    if (raw != null && typeof raw !== 'string') {
      throw new MockError(422, 'VALIDATION_ERROR', '简介格式不正确')
    }
    const cleaned = typeof raw === 'string' ? raw.trim() : ''
    if (cleaned.length > 200) {
      throw new MockError(422, 'VALIDATION_ERROR', '简介不能超过 200 字')
    }
    user.bio = cleaned || null
    return { ...user }
  }],

  ['GET', '/users/:user_id/profile', (_ctx, params) => {
    const profile = buildProfile(params.user_id)
    if (!profile) throw new MockError(404, 'USER_NOT_FOUND', '用户不存在')
    return profile
  }],

  ['GET', '/places', ({ query }) => {
    const q = (query.get('q') ?? '').trim()
    const items: Place[] = q ? PLACES.filter((place) => place.name.includes(q)) : PLACES
    return { items, next_cursor: null }
  }],

  ['GET', '/places/facts/pending', ({ query, user }) => {
    requireModerator(user)
    const status = query.get('status') ?? 'pending'
    if (status !== 'pending' && status !== 'verified' && status !== 'rejected') {
      throw new MockError(422, 'VALIDATION_FAILED', '状态参数不合法')
    }
    const rawQ = query.get('q') ?? ''
    if (rawQ.length > 80) {
      throw new MockError(422, 'VALIDATION_FAILED', '关键词不能超过 80 个字符')
    }
    const q = rawQ.trim().toLowerCase()
    const limitParam = query.get('limit')
    let limit = 20
    if (limitParam !== null) {
      if (!/^\d+$/.test(limitParam)) {
        throw new MockError(422, 'VALIDATION_FAILED', '分页参数 limit 必须在 1 到 50 之间')
      }
      limit = Number(limitParam)
      if (limit < 1 || limit > 50) {
        throw new MockError(422, 'VALIDATION_FAILED', '分页参数 limit 必须在 1 到 50 之间')
      }
    }
    const cursorParam = query.get('cursor')
    const cursor = cursorParam === null ? null : decodeClueCursor(cursorParam)
    const all = collectClues(status)
      .filter((item) => matchesClueQuery(item, q))
      .filter((item) => !cursor || isAfterClueCursor(item, cursor))
    const items = all.slice(0, limit).map(cloneClue)
    const next = all.length > limit ? encodeClueCursor(all[limit - 1]) : null
    return { items, next_cursor: next }
  }],

  ['GET', '/places/:place_id', (_ctx, params) => {
    const place = PLACE_MAP[params.place_id]
    if (!place) throw new MockError(404, 'PLACE_NOT_FOUND', '地点不存在')
    return place
  }],

  ['POST', '/places/:place_id/contributions', ({ body, user }, params) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '请先登录')
    const place = PLACE_MAP[params.place_id]
    if (!place) throw new MockError(404, 'PLACE_NOT_FOUND', '地点不存在')
    const claim = String(body.claim ?? '').trim()
    const sourceObj = (body.source ?? {}) as Record<string, unknown>
    const title = String(sourceObj.title ?? '').trim()
    if (!claim || !title) throw new MockError(422, 'VALIDATION_FAILED', '说明和来源标题必填')
    const fact: Schemas['PlaceFact'] = {
      id: makeId('f'),
      claim,
      confidence: 'unverified',
      sources: [
        {
          id: makeId('src'),
          title,
          url: typeof sourceObj.url === 'string' ? sourceObj.url : null,
          publisher: typeof sourceObj.publisher === 'string' ? sourceObj.publisher : null,
        },
      ],
    }
    place.facts = [...(place.facts ?? []), fact]
    factMeta.set(fact.id, {
      submitted_by: user.username,
      review_note: null,
      reject_reason: null,
      updated_at: nowIso(),
    })
    return fact
  }],

  ['PATCH', '/places/:place_id/facts/:fact_id', ({ body, user }, params) => {
    requireModerator(user)
    const place = PLACE_MAP[params.place_id]
    if (!place) throw new MockError(404, 'PLACE_NOT_FOUND', '地点不存在')
    const facts = place.facts ?? []
    const fact = facts.find((item) => item.id === params.fact_id)
    if (!fact) throw new MockError(404, 'FACT_NOT_FOUND', '文化线索不存在')

    const action = body.action
    if (action === 'approve') {
      const target = body.target_confidence ?? 'verified'
      if (target !== 'verified' && target !== 'likely') {
        throw new MockError(422, 'VALIDATION_FAILED', '目标可信度不合法')
      }
      const rawNote = body.verify_note
      if (rawNote != null && typeof rawNote !== 'string') {
        throw new MockError(422, 'VALIDATION_FAILED', '核验说明格式不合法')
      }
      if (typeof rawNote === 'string' && rawNote.length > 200) {
        throw new MockError(422, 'VALIDATION_FAILED', '核验说明不能超过 200 字')
      }
      if (target === 'verified' && !fact.sources?.[0]) {
        throw new MockError(422, 'VALIDATION_FAILED', '已核实的说法必须带来源')
      }
      const meta = ensureFactMeta(fact.id)
      const noteProvided = typeof rawNote === 'string'
      if (fact.confidence !== target || noteProvided) {
        fact.confidence = target
        if (noteProvided) meta.review_note = rawNote.trim() || null
        meta.updated_at = nowIso()
      }
      return pendingFactView(place, fact)
    }

    if (action === 'reject') {
      const rawReason = body.reject_reason
      if (typeof rawReason !== 'string') {
        throw new MockError(422, 'VALIDATION_FAILED', '驳回理由至少需要 5 个字符')
      }
      if (rawReason.length > 200) {
        throw new MockError(422, 'VALIDATION_FAILED', '驳回理由不能超过 200 个字')
      }
      const reason = rawReason.trim()
      if (reason.length < 5) {
        throw new MockError(422, 'VALIDATION_FAILED', '驳回理由至少需要 5 个字符')
      }
      if (fact.confidence === 'verified') {
        throw new MockError(
          409,
          'FACT_ALREADY_VERIFIED',
          '已核实的核心史实不可通过此接口直接驳回删除',
        )
      }
      const meta = ensureFactMeta(fact.id)
      const snapshot: PendingPlaceFact = {
        ...pendingFactView(place, fact),
        reject_reason: reason,
        review_note: null,
        updated_at: nowIso(),
      }
      meta.reject_reason = reason
      meta.review_note = null
      meta.updated_at = snapshot.updated_at
      place.facts = facts.filter((item) => item.id !== fact.id)
      state.rejectedFacts.unshift(snapshot)
      return cloneClue(snapshot)
    }

    throw new MockError(422, 'VALIDATION_FAILED', '审核动作只能是 approve 或 reject')
  }],

  ['GET', '/routes', ({ query }) => {
    const limit = Math.max(1, Math.min(Number(query.get('limit') ?? 20), 50))
    const offset = Number(query.get('cursor') ?? 0) || 0
    const all = filteredRoutes(query)
    const items = all.slice(offset, offset + limit)
    const next = offset + limit < all.length ? String(offset + limit) : null
    return { items, next_cursor: next }
  }],

  ['GET', '/routes/:route_id', ({ user }, params) => {
    const detail = buildRouteDetail(params.route_id)
    if (!detail) throw new MockError(404, 'ROUTE_NOT_FOUND', '路线不存在')
    return { ...detail, is_favorited: state.favorites.has(params.route_id), comment_count: state.comments.filter((c) => c.route_id === params.route_id).length || detail.comment_count, viewer: user ? user.username : null }
  }],

  ['GET', '/routes/:route_id/comments', (_ctx, params) => {
    const items = state.comments
      .filter((comment) => comment.route_id === params.route_id)
      .sort((a, b) => Number(b.pinned) - Number(a.pinned))
    return { items, next_cursor: null, total: items.length }
  }],

  ['POST', '/routes/:route_id/comments', ({ body, user }, params) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '登录后才能评论')
    const text = String(body.body ?? '').trim()
    if (!text) throw new MockError(422, 'VALIDATION_FAILED', '评论不能为空')
    const comment: Comment = {
      id: makeId('c'),
      route_id: params.route_id,
      body: text,
      pinned: false,
      author: { id: user.id, username: user.username },
      created_at: nowIso(),
    }
    state.comments.unshift(comment)
    return comment
  }],

  ['POST', '/comments/:comment_id/pin', (_ctx, params) => {
    const comment = state.comments.find((item) => item.id === params.comment_id)
    if (!comment) throw new MockError(404, 'COMMENT_NOT_FOUND', '评论不存在')
    for (const item of state.comments) {
      if (item.route_id === comment.route_id) item.pinned = false
    }
    comment.pinned = true
    return comment
  }],

  ['POST', '/routes/:route_id/favorite', (_ctx, params) => {
    state.favorites.add(params.route_id)
    return undefined
  }],

  ['DELETE', '/routes/:route_id/favorite', (_ctx, params) => {
    state.favorites.delete(params.route_id)
    return undefined
  }],

  ['GET', '/route-drafts', ({ query, user }) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '请先登录')
    const wanted = query.get('state')
    const items: RouteDraft[] = wanted
      ? state.drafts.filter((draft) => draft.state === wanted)
      : state.drafts
    return { items, next_cursor: null }
  }],

  ['POST', '/route-drafts', ({ body, user }) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '请先登录')
    const title = String(body.title ?? '').trim()
    if (!title) throw new MockError(422, 'VALIDATION_FAILED', '先给路线起个名字')
    const draft: RouteDraft = {
      id: makeId('d'),
      title,
      summary: typeof body.summary === 'string' ? body.summary : null,
      theme_tags: Array.isArray(body.theme_tags) ? body.theme_tags.map(String) : [],
      duration_minutes: typeof body.duration_minutes === 'number' ? body.duration_minutes : null,
      audience: Array.isArray(body.audience) ? (body.audience as Schemas['Audience'][]) : [],
      state: 'EDITING',
      lock_version: 1,
      base_version_id: null,
      updated_at: nowIso(),
    }
    state.drafts.unshift(draft)
    state.draftNodes[draft.id] = []
    return draftWithNodes(draft.id)
  }],

  ['GET', '/route-drafts/:draft_id', (_ctx, params) => draftWithNodes(params.draft_id)],

  ['PATCH', '/route-drafts/:draft_id', ({ body }, params) => {
    const draft = requireDraft(params.draft_id)
    editable(draft)
    if (typeof body.title === 'string') draft.title = body.title
    if (body.summary === null || typeof body.summary === 'string') draft.summary = body.summary
    if (Array.isArray(body.theme_tags)) draft.theme_tags = body.theme_tags.map(String)
    if (body.duration_minutes === null || typeof body.duration_minutes === 'number') {
      draft.duration_minutes = body.duration_minutes
    }
    if (Array.isArray(body.audience)) draft.audience = body.audience as Schemas['Audience'][]
    bump(draft)
    return draftWithNodes(draft.id)
  }],

  ['DELETE', '/route-drafts/:draft_id', (_ctx, params) => {
    const draft = requireDraft(params.draft_id)
    editable(draft)
    state.drafts = state.drafts.filter((item) => item.id !== draft.id)
    delete state.draftNodes[draft.id]
    return undefined
  }],

  ['PUT', '/route-drafts/:draft_id/nodes', ({ body }, params) => {
    const draft = requireDraft(params.draft_id)
    editable(draft)
    const incoming = Array.isArray(body.nodes) ? body.nodes : []
    state.draftNodes[draft.id] = incoming.map((raw, index) => {
      const node = raw as Record<string, unknown>
      const placeId = String(node.place_id ?? '')
      return {
        position: index + 1,
        place_missing: !PLACE_MAP[placeId],
        place: PLACE_MAP[placeId],
        stay_minutes: Number(node.stay_minutes ?? 60),
        transport: node.transport as Schemas['RouteNodeInput']['transport'],
        note: typeof node.note === 'string' ? node.note : null,
        price_min: node.price_min == null ? null : Number(node.price_min),
        price_max: node.price_max == null ? null : Number(node.price_max),
        source_ids: Array.isArray(node.source_ids) ? node.source_ids.map(String) : [],
      }
    })
    bump(draft)
    return draftWithNodes(draft.id)
  }],

  ['POST', '/route-drafts/:draft_id/submit', ({ body }, params) => {
    const draft = requireDraft(params.draft_id)
    editable(draft)
    const nodes = state.draftNodes[draft.id] ?? []
    if (nodes.length < 2) throw new MockError(422, 'VALIDATION_FAILED', '至少要放 2 个节点才能提交')
    const submission: Submission = {
      id: makeId('s'),
      version_id: makeId('v'),
      content_hash: 'sha256:mock-' + draft.id,
      state: 'PENDING_REVIEW',
      note: String(body.note ?? '') || null,
      created_at: nowIso(),
    }
    state.submissions.unshift(submission)
    state.submissionDrafts.set(submission.id, draft.id)
    draft.state = 'SUBMITTED_LOCKED'
    bump(draft)
    state.reviewTasks.unshift({
      id: makeId('t'),
      submission_id: submission.id,
      state: 'OPEN',
      assignee_id: null,
      lease_expires_at: null,
      completed_action: null,
      created_at: nowIso(),
    })
    REVIEW_QUEUE.unshift({
      task: state.reviewTasks[0],
      submission,
      routeTitle: draft.title,
      authorName: '文化漫步者',
      before: '（上一版快照缺失，mock 里只展示本次内容）',
      after: nodes.map((node) => (node.place?.name ?? '未知地点') + ' ' + (node.stay_minutes ?? 60) + ' 分钟').join(' → '),
    })
    return submission
  }],

  ['POST', '/route-drafts/:draft_id/withdraw', (_ctx, params) => {
    const draft = requireDraft(params.draft_id)
    if (draft.state !== 'SUBMITTED_LOCKED') {
      throw new MockError(409, 'DRAFT_NOT_SUBMITTED', '草稿当前不在审核中')
    }
    draft.state = 'EDITING'
    bump(draft)
    for (const sub of state.submissions) {
      if (state.submissionDrafts.get(sub.id) === draft.id && sub.state === 'PENDING_REVIEW') {
        sub.state = 'WITHDRAWN'
        const task = state.reviewTasks.find((t) => t.submission_id === sub.id && t.state === 'OPEN')
        if (task) task.state = 'CANCELLED'
      }
    }
    return draft
  }],

  ['POST', '/submissions/:submission_id/publish', ({ user }, params) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '请先登录')
    const submission = state.submissions.find((item) => item.id === params.submission_id)
    if (!submission) throw new MockError(404, 'SUBMISSION_NOT_FOUND', '提交不存在')
    if (submission.state !== 'APPROVED') {
      throw new MockError(409, 'SUBMISSION_NOT_APPROVED', '投稿尚未通过审核，不能发布')
    }
    const routeId = submission.route_id ?? makeId('r')
    submission.route_id = routeId
    const draftId = state.submissionDrafts.get(submission.id)
    const draft = draftId ? findDraft(draftId) : undefined
    if (draft) {
      draft.state = 'APPROVED_LOCKED'
      draft.route_id = routeId
    }
    if (!state.routes.some((r) => r.id === routeId)) {
      state.routes.unshift({
        id: routeId,
        title: draft?.title ?? '新发布路线',
        summary: draft?.summary ?? '',
        channel: 'user',
        author: { id: user.id, username: user.username },
        theme_tags: draft?.theme_tags ?? [],
        audience: draft?.audience ?? [],
        duration_minutes: draft?.duration_minutes ?? 120,
        cost: costOf(draftId ? (state.draftNodes[draftId] ?? []) : []),
        comment_count: 0,
        favorite_count: 0,
      })
    }
    return {
      id: 'pub-' + routeId,
      route_id: routeId,
      version_id: submission.version_id ?? makeId('v'),
      content_hash: submission.content_hash ?? 'mock-hash',
      state: 'PUBLISHED',
      published_at: nowIso(),
      unpublished_reason: null,
    }
  }],

  ['GET', '/submissions/:submission_id', (_ctx, params) => {
    const submission = state.submissions.find((item) => item.id === params.submission_id)
    if (!submission) throw new MockError(404, 'SUBMISSION_NOT_FOUND', '提交不存在')
    const queue = REVIEW_QUEUE.find((item) => item.submission.id === params.submission_id)
    return {
      ...submission,
      snapshot: { title: queue?.routeTitle ?? '未命名路线', content: queue?.after ?? '' },
      previous_snapshot: queue ? { content: queue.before } : null,
      author: { id: 'u-001', username: queue?.authorName ?? '文化漫步者' },
    }
  }],

  ['GET', '/review/tasks', ({ query }) => {
    const wanted = query.get('state')
    const items = wanted
      ? state.reviewTasks.filter((task) => task.state === wanted)
      : state.reviewTasks
    return { items, next_cursor: null }
  }],

  ['POST', '/review/tasks/:task_id/claim', ({ user }, params) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '请先登录')
    const task = state.reviewTasks.find((item) => item.id === params.task_id)
    if (!task) throw new MockError(404, 'TASK_NOT_FOUND', '审核任务不存在')
    task.state = 'CLAIMED'
    task.assignee_id = user.id
    task.lease_expires_at = new Date(Date.now() + 15 * 60 * 1000).toISOString()
    return task
  }],

  ['POST', '/review/tasks/:task_id/decision', ({ body }, params) => {
    const task = state.reviewTasks.find((item) => item.id === params.task_id) as ReviewTask | undefined
    if (!task) throw new MockError(404, 'TASK_NOT_FOUND', '审核任务不存在')
    const action = String(body.action ?? '')
    // 对齐真实契约 DecisionRequest.reason（兼容旧调用方传 note）
    const note = String(body.reason ?? body.note ?? '').trim()
    if (action !== 'approve' && action !== 'request_changes' && action !== 'reject') {
      throw new MockError(422, 'VALIDATION_FAILED', 'action 只能是 approve / request_changes / reject')
    }
    if (action !== 'approve' && !note) {
      throw new MockError(422, 'REVIEW_REASON_REQUIRED', '退回必须写理由')
    }
    task.state = 'COMPLETED'
    task.completed_action = action
    task.lease_expires_at = null
    const submission = state.submissions.find((item) => item.id === task.submission_id)
    if (submission) {
      submission.state = action === 'approve' ? 'APPROVED' : action === 'reject' ? 'REJECTED' : 'CHANGES_REQUESTED'
      if (note) submission.note = note
      const linkedDraftId = state.submissionDrafts.get(submission.id)
      const draft = linkedDraftId
        ? findDraft(linkedDraftId)
        : state.drafts.find((item) => item.state === 'SUBMITTED_LOCKED' && submission.version_id?.includes(item.id))
      if (draft && action !== 'approve') draft.state = 'EDITING'
    }
    state.notifications.unshift({
      id: makeId('n'),
      type: action === 'approve' ? 'review_approved' : action === 'reject' ? 'review_rejected' : 'review_request_changes',
      payload: { reason: note, task: task.id },
      read_at: null,
      created_at: nowIso(),
    })
    return task
  }],

  ['GET', '/notifications', ({ query }) => {
    const limit = Math.max(1, Math.min(Number(query.get('limit') ?? 20), 50))
    const items: Notification[] = state.notifications.slice(0, limit)
    return { items, next_cursor: null }
  }],

  ['GET', '/publications', ({ query }) => {
    const wanted = query.get('state')
    const items: Schemas['PublicationSummary'][] = state.routes.map((route) => ({
      id: 'pub-' + route.id,
      route_id: route.id,
      version_id: 'ver-' + route.id,
      content_hash: 'mock-' + route.id,
      state: 'PUBLISHED',
      published_at: nowIso(),
      unpublished_reason: null,
      title: route.title,
      channel: route.channel,
      author: route.author?.id && route.author?.username ? { id: route.author.id, username: route.author.username } : null,
    }))
    return {
      items: wanted ? items.filter((item) => item.state === wanted) : items,
      next_cursor: null,
    }
  }],

  ['POST', '/publications/:publication_id/unpublish', ({ body }, params) => {
    const reason = String(body.reason ?? '').trim()
    if (reason.length < 5) throw new MockError(422, 'VALIDATION_FAILED', '下线原因至少 5 字')
    const routeId = params.publication_id.replace(/^pub-/, '')
    state.routes = state.routes.filter((route) => route.id !== routeId)
    return {
      id: params.publication_id,
      route_id: routeId,
      state: 'UNPUBLISHED',
      unpublished_reason: reason,
    }
  }],

  ['GET', '/audit-logs', ({ user }) => {
    if (!user || user.role !== 'admin') throw new MockError(403, 'FORBIDDEN', '需要管理员权限')
    return { items: [], next_cursor: null }
  }],

  ['POST', '/notifications/:notification_id/read', (_ctx, params) => {
    const found = state.notifications.find((item) => item.id === params.notification_id)
    if (!found) throw new MockError(404, 'NOTIFICATION_NOT_FOUND', '通知不存在')
    found.read_at = nowIso()
    return found
  }],

  ['GET', '/plans', ({ user }) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '请先登录')
    return { items: Array.from(state.plans.values()), next_cursor: null }
  }],

  ['GET', '/plans/shared/:share_token', (_ctx, params) => {
    for (const plan of state.plans.values()) {
      if (plan.share_token === params.share_token) {
        return {
          city: plan.city ?? 'changsha',
          days: plan.days ?? 1,
          people: plan.people ?? 1,
          budget_total: plan.budget_total ?? 0,
          cost: plan.cost ?? { min_total: 0, max_total: 0, currency: 'CNY', unknown_count: 0 },
          days_plan: plan.days_plan ?? [],
          created_at: plan.created_at ?? nowIso(),
        }
      }
    }
    throw new MockError(404, 'NOT_FOUND', '分享链接无效或已失效')
  }],

  ['POST', '/plans', async ({ body, user }) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '登录后才能生成行程')
    const input = body as unknown as PlanInput
    if (!input.city) throw new MockError(422, 'VALIDATION_FAILED', '请选择城市')
    if (!input.days || input.days < 1) throw new MockError(422, 'VALIDATION_FAILED', '天数至少 1 天')
    if (!input.people || input.people < 1) throw new MockError(422, 'VALIDATION_FAILED', '人数至少 1 人')
    await sleep(900)
    const plan = buildPlan(input)
    state.plans.set(plan.id, plan)
    return plan
  }],

  ['GET', '/plans/:plan_id', (_ctx, params) => {
    const plan = state.plans.get(params.plan_id)
    if (!plan) throw new MockError(404, 'PLAN_NOT_FOUND', '行程不存在')
    return plan
  }],

  ['DELETE', '/plans/:plan_id', ({ user }, params) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '请先登录')
    if (!state.plans.delete(params.plan_id)) throw new MockError(404, 'PLAN_NOT_FOUND', '行程不存在')
    return undefined
  }],

  ['POST', '/plans/:plan_id/share', ({ user }, params) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '请先登录')
    const plan = state.plans.get(params.plan_id)
    if (!plan) throw new MockError(404, 'PLAN_NOT_FOUND', '行程不存在')
    if (!plan.share_token) plan.share_token = 'mocksharetoken' + makeId('s')
    return { share_token: plan.share_token, share_path: '/plans/shared/' + plan.share_token }
  }],

  ['POST', '/plans/:plan_id/to-draft', ({ user }, params) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '请先登录')
    const plan = state.plans.get(params.plan_id)
    if (!plan) throw new MockError(404, 'PLAN_NOT_FOUND', '行程不存在')
    const allItems = (plan.days_plan ?? []).flatMap((day) => day.items ?? [])
    const draft: RouteDraft = {
      id: makeId('d'),
      title: plan.city + ' ' + (plan.days ?? 1) + ' 日行程',
      summary: '由规划助手生成，可直接继续编辑。',
      state: 'EDITING',
      lock_version: 1,
      base_version_id: null,
      updated_at: nowIso(),
    }
    state.drafts.unshift(draft)
    state.draftNodes[draft.id] = allItems.map((item, index) => ({
      position: index + 1,
      place_missing: item.place == null,
      // 规划结果里的点位查不到时是 null；草稿节点用「没有 place」表达同一件事
      place: item.place ?? undefined,
      stay_minutes: item.stay_minutes ?? 60,
      transport: (item.transport ?? 'walk') as Schemas['RouteNodeInput']['transport'],
      note: null,
      price_min: item.price_min ?? null,
      price_max: item.price_max ?? null,
      source_ids:
        'source_ids' in item && Array.isArray(item.source_ids)
          ? item.source_ids.map(String)
          : [],
    }))
    return { draft_id: draft.id }
  }],
]

function match(pattern: string, pathname: string): Record<string, string> | null {
  const want = pattern.split('/')
  const got = pathname.split('/')
  if (want.length !== got.length) return null
  const params: Record<string, string> = {}
  for (let i = 0; i < want.length; i += 1) {
    const segment = want[i]
    if (segment.startsWith(':')) {
      if (!got[i]) return null
      params[segment.slice(1)] = decodeURIComponent(got[i])
      continue
    }
    if (segment !== got[i]) return null
  }
  return params
}

export async function handleMock<T>(
  method: string,
  pathname: string,
  query: URLSearchParams,
  body: unknown,
  token: string | null,
  /** demo：来自 api.mock，真接口模式下也允许用演示身份走这条假数据链 */
  options: { demo?: boolean } = {},
): Promise<T> {
  await sleep(180 + Math.random() * 220)
  const user = userFromToken(token) ?? (options.demo ? DEMO_USER : null)
  const ctx: Ctx = {
    query,
    body: (body && typeof body === 'object' ? body : {}) as Record<string, unknown>,
    user,
  }
  for (const [verb, pattern, handler] of table) {
    if (verb !== method.toUpperCase()) continue
    const params = match(pattern, pathname)
    if (!params) continue
    const result = await handler(ctx, params)
    return result as T
  }
  throw new MockError(404, 'MOCK_ROUTE_MISSING', 'mock 没有实现 ' + method + ' ' + pathname)
}
