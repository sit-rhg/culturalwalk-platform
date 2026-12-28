/**
 * 假数据分发器。仅在 USE_MOCK 时被 shared/api.ts 调用，接口就绪后关开关即可。
 *
 * 只在内存里改数据：刷新页面恢复初始 fixtures（前端演示够用，也不需要后端）。
 */

import type { Schemas } from '@/api/types'

import {
  MockMediaError,
  applyMockDraftCover,
  completeMockMedia,
  createMockMediaIntent,
  deleteMockMedia,
  getMockMediaAsset,
  getMockMediaSnapshot,
  writeMockDraftCover,
} from './media'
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
  summarizePlanCost,
  type MockPlanDetail,
} from './workspace'

type Comment = Schemas['Comment']
type Notification = Schemas['Notification']
type Place = Schemas['Place']
type PlaceDetail = Schemas['PlaceDetail']

/** 只接受 PLACE_MAP 自有键，避免 constructor/toString 等原型链键被当成景点。 */
function getPlace(placeId: string): Schemas['PlaceDetail'] | undefined {
  return Object.hasOwn(PLACE_MAP, placeId) ? PLACE_MAP[placeId] : undefined
}
type PlanDetail = Schemas['PlanDetail']
type PlanInput = Schemas['PlanInput']
type PlanDayItem = NonNullable<NonNullable<PlanDetail['days_plan']>[number]['items']>[number]
type RouteLeg = Schemas['RouteLeg']
type ReviewTask = Schemas['ReviewTask']
type RouteDraft = Schemas['RouteDraft']
type RouteDraftDetail = Schemas['RouteDraftDetail']
type RouteSummary = Schemas['RouteSummary']
type Submission = Schemas['Submission']
type TokenPair = Schemas['TokenPair']
type User = Schemas['User']

interface RoutePoint {
  name: string
  lat: number
  lon: number
}

interface PlanPreferences {
  startPoint: RoutePoint | null
  transports: string[]
}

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
  plans: new Map<string, MockPlanDetail>(),
  // 种子时间固定，首页排序测试才可复现；发布时由 publish 写成真实 nowIso。
  routePublishedAt: new Map<string, string>(
    ROUTES.map((route, index) => [
      route.id,
      new Date(Date.UTC(2026, 0, 1, 0, index)).toISOString(),
    ]),
  ),
  planPreferences: new Map<string, PlanPreferences>(),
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
  return applyMockDraftCover({
    ...draft,
    nodes: nodes.map((node) => ({ ...node })),
    cost: costOf(nodes),
  })
}

/** mock 媒体模块不直接依赖 handlers 的 MockError，统一在这里转成 api 层认识的错误。 */
function mediaFail(error: unknown): never {
  if (error instanceof MockMediaError) {
    throw new MockError(error.status, error.code, error.message)
  }
  throw error
}

function nowIso(): string {
  return new Date().toISOString()
}

const LEG_MODES = ['walk', 'metro', 'bus', 'taxi', 'bike'] as const
type LegMode = (typeof LEG_MODES)[number]

function isLegMode(value: unknown): value is LegMode {
  return typeof value === 'string' && (LEG_MODES as readonly string[]).includes(value)
}

function haversineMeters(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const toRad = (deg: number): number => (deg * Math.PI) / 180
  const dLat = toRad(lat2 - lat1)
  const dLon = toRad(lon2 - lon1)
  const a =
    Math.sin(dLat / 2) ** 2 + Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2
  return 2 * 6371000 * Math.asin(Math.min(1, Math.sqrt(a)))
}

function normalizeTransports(raw: unknown): LegMode[] {
  if (!Array.isArray(raw)) return []
  const modes: LegMode[] = []
  for (const value of raw) {
    if (isLegMode(value) && !modes.includes(value)) modes.push(value)
  }
  return modes
}

function parseStartPoint(raw: PlanInput['start_point']): RoutePoint | null {
  if (!raw || typeof raw !== 'object') return null
  if (typeof raw.lat !== 'number' || !Number.isFinite(raw.lat)) return null
  if (typeof raw.lon !== 'number' || !Number.isFinite(raw.lon)) return null
  const label = typeof raw.label === 'string' ? raw.label.trim() : ''
  return { name: label || '出发地', lat: raw.lat, lon: raw.lon }
}

const LEG_MODE_PRIORITY: LegMode[] = ['metro', 'bus', 'taxi', 'bike', 'walk']

/** 与后端 spatial.choose_leg_mode 一致：按直线距离阈值与可选交通方式选路。 */
function chooseLegMode(distanceMeters: number, modes: LegMode[]): LegMode {
  const allowed: LegMode[] = []
  for (const mode of modes) {
    if (isLegMode(mode) && !allowed.includes(mode)) allowed.push(mode)
  }
  if (allowed.length === 0) return 'walk'
  if (allowed.length === 1) return allowed[0]
  if (distanceMeters < 1500 && allowed.includes('walk')) return 'walk'
  if (distanceMeters < 3000 && allowed.includes('bike')) return 'bike'
  return LEG_MODE_PRIORITY.find((mode) => allowed.includes(mode)) ?? allowed[0]
}

/** mock 没有地图服务：按直线距离估算相邻站点路段，用 degraded 标明估算结果。 */
function approximateLeg(from: RoutePoint, to: RoutePoint, modes: LegMode[]): RouteLeg {
  const straight = haversineMeters(from.lat, from.lon, to.lat, to.lon)
  const mode = chooseLegMode(straight, modes)
  const distance = Math.max(1, Math.round(straight * 1.25))
  const metersPerMinute: Record<LegMode, number> = { walk: 80, bike: 250, metro: 500, bus: 300, taxi: 400 }
  const overheadMinutes: Record<LegMode, number> = { walk: 0, bike: 0, metro: 6, bus: 8, taxi: 4 }
  return {
    from_name: from.name,
    to_name: to.name,
    mode,
    distance_m: distance,
    duration_minutes: Math.max(1, Math.ceil(distance / metersPerMinute[mode]) + overheadMinutes[mode]),
    instruction: '从' + from.name + '前往' + to.name,
    polyline: [
      [from.lat, from.lon],
      [to.lat, to.lon],
    ],
    degraded: true,
  }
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


/* ---------------- 首页聚合（与 B-12 GET /home 同一口径） ---------------- */

const MOCK_HOME_CITY_ALIASES = new Set(['changsha', '长沙', '长沙市'])

interface MockTopicDefinition {
  readonly id: string
  readonly title: string
  readonly tags: readonly string[]
  readonly theme: string
  readonly fallback?: string
}

const MOCK_HOME_TOPIC_DEFINITIONS: readonly MockTopicDefinition[] = [
  { id: 'shuyuan', title: '书院与文脉', tags: ['书院', '历史', '教育'], theme: '书院', fallback: '历史' },
  { id: 'jiangjing', title: '江景与傍晚', tags: ['江景', '散步', '夜景'], theme: '江景' },
  { id: 'shijing', title: '市井与老街', tags: ['街巷', '市井', '古建'], theme: '街巷' },
  { id: 'bowuguan', title: '室内半日', tags: ['博物馆', '历史'], theme: '博物馆' },
  { id: 'qinzi', title: '亲子同行', tags: ['亲子', '博物馆', '教育'], theme: '亲子' },
  { id: 'yeshi', title: '夜晚路线', tags: ['夜景', '市井', '街巷'], theme: '夜景' },
]

export function buildMockHome(
  query: URLSearchParams,
  routes: RouteSummary[] = state.routes,
  publishedAt: ReadonlyMap<string, string> = state.routePublishedAt,
): Schemas['HomeResponse'] {
  const city = (query.get('city') ?? '').trim()
  if (city && !MOCK_HOME_CITY_ALIASES.has(city.toLowerCase())) {
    return { featured_official: [], trending_community: [], themes: [], topics: [] }
  }

  const publishedOf = (route: RouteSummary): string => publishedAt.get(route.id) ?? ''
  const descending = (a: string, b: string): number => (a < b ? 1 : a > b ? -1 : 0)
  const byRank = (a: RouteSummary, b: RouteSummary) =>
    (b.favorite_count ?? 0) - (a.favorite_count ?? 0) ||
    descending(publishedOf(a), publishedOf(b)) ||
    descending(a.id, b.id)
  const featuredOfficial = routes
    .filter((route) => route.channel === 'official')
    .sort(byRank)
    .slice(0, 6)
  const trendingCommunity = routes
    .filter((route) => route.channel === 'user')
    .sort(byRank)
    .slice(0, 6)

  const counts = new Map<string, number>()
  const rowTags = new Map<RouteSummary, Set<string>>()
  for (const route of routes) {
    const tags = new Set(
      (route.theme_tags ?? []).map((tag) => tag.trim()).filter((tag) => tag.length > 0),
    )
    rowTags.set(route, tags)
    for (const tag of tags) counts.set(tag, (counts.get(tag) ?? 0) + 1)
  }
  const themes: Schemas['HomeTheme'][] = [...counts.entries()]
    .sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0))
    .slice(0, 12)
    .map(([tag, route_count]) => ({ tag, route_count }))

  const topics: Schemas['HomeTopic'][] = []
  for (const definition of MOCK_HOME_TOPIC_DEFINITIONS) {
    const matching = new Set(definition.tags)
    const route_count = [...rowTags.values()].filter((tags) =>
      [...tags].some((tag) => matching.has(tag)),
    ).length
    if (route_count < 1) continue
    let theme: string = definition.theme
    if (!counts.has(theme)) {
      if (definition.fallback && counts.has(definition.fallback)) {
        theme = definition.fallback
      } else {
        theme = definition.tags.find((tag) => counts.has(tag)) ?? theme
      }
    }
    topics.push({
      id: definition.id,
      title: definition.title,
      subtitle: `${definition.tags.join(' · ')}　共 ${route_count} 条`,
      theme,
      route_count,
    })
  }
  topics.sort((a, b) => b.route_count - a.route_count)

  return {
    featured_official: featuredOfficial,
    trending_community: trendingCommunity,
    themes,
    topics: topics.slice(0, 5),
  }
}

/* ---------------- 路由表 ---------------- */

interface Ctx {
  query: URLSearchParams
  body: Record<string, unknown>
  user: User | null
}

type Handler = (ctx: Ctx, params: Record<string, string>) => unknown | Promise<unknown>

function qaKeywords(question: string): string[] {
  const compact = question.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '')
  if (compact.length < 2) return []
  const found = new Set<string>()
  for (let index = 0; index < compact.length - 1; index += 1) {
    found.add(compact.slice(index, index + 2))
  }
  return [...found]
}

function trustedQaFacts(place: PlaceDetail): Schemas['PlaceFact'][] {
  return (place.facts ?? []).filter(
    (fact) =>
      (fact.confidence === 'verified' || fact.confidence === 'likely') &&
      (fact.sources?.length ?? 0) > 0,
  )
}

function matchQaFacts(place: PlaceDetail, question: string): Schemas['PlaceFact'][] {
  const keywords = qaKeywords(question)
  if (!keywords.length) return []
  return trustedQaFacts(place)
    .map((fact, index) => {
      const claim = fact.claim.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '')
      const score = keywords.reduce((total, keyword) => total + Number(claim.includes(keyword)), 0)
      return { fact, index, score }
    })
    .filter((item) => item.score > 0)
    .sort((left, right) => right.score - left.score || left.index - right.index)
    .slice(0, 3)
    .map((item) => item.fact)
}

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

  ['GET', '/places/:place_id', (_ctx, params) => {
    const place = getPlace(params.place_id)
    if (!place) throw new MockError(404, 'PLACE_NOT_FOUND', '地点不存在')
    return place
  }],

  ['POST', '/places/:place_id/contributions', ({ body, user }, params) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '请先登录')
    const place = getPlace(params.place_id)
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
    return fact
  }],

  ['POST', '/places/:place_id/qa', ({ body }, params) => {
    const place = Object.hasOwn(PLACE_MAP, params.place_id) ? PLACE_MAP[params.place_id] : undefined
    if (!place) throw new MockError(404, 'PLACE_NOT_FOUND', '地点不存在')
    const question = String(body.question ?? '').trim()
    if (question.length < 2 || question.length > 120) {
      throw new MockError(422, 'VALIDATION_FAILED', '问题需为 2–120 个字')
    }
    const citations = matchQaFacts(place, question)
    if (!citations.length) {
      return {
        answer: '现有已核实文献暂未记载该问题相关史实。',
        citations: [],
        grounded: false,
        degraded: false,
      }
    }
    return {
      answer: '根据本站已核实史料：' + citations.map((fact) => fact.claim).join('；'),
      citations,
      grounded: true,
      degraded: false,
    }
  }],

  ['GET', '/routes', ({ query }) => {
    const limit = Math.max(1, Math.min(Number(query.get('limit') ?? 20), 50))
    const offset = Number(query.get('cursor') ?? 0) || 0
    const all = filteredRoutes(query)
    const items = all.slice(offset, offset + limit)
    const next = offset + limit < all.length ? String(offset + limit) : null
    return { items, next_cursor: next }
  }],

  ['GET', '/home', ({ query }) => buildMockHome(query)],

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
    const matched = wanted
      ? state.drafts.filter((draft) => draft.state === wanted)
      : state.drafts
    const items = matched.map((draft) => applyMockDraftCover(draft))
    return { items, next_cursor: null }
  }],

  ['POST', '/media/intent', ({ body, user }) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '请先登录')
    try {
      return createMockMediaIntent(
        {
          filename: String(body.filename ?? ''),
          mime: String(body.mime ?? ''),
          size: Number(body.size ?? 0),
        },
        user.id,
      )
    } catch (error) {
      mediaFail(error)
    }
  }],

  ['POST', '/media/:media_id/complete', ({ user }, params) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '请先登录')
    try {
      return completeMockMedia(params.media_id)
    } catch (error) {
      mediaFail(error)
    }
  }],

  ['GET', '/media/:media_id', (_ctx, params) => {
    try {
      return getMockMediaAsset(params.media_id)
    } catch (error) {
      mediaFail(error)
    }
  }],

  ['DELETE', '/media/:media_id', ({ user }, params) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '请先登录')
    try {
      deleteMockMedia(params.media_id)
      return undefined
    } catch (error) {
      mediaFail(error)
    }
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
    // B-05 字段在契约生成前只存在于 mock：body 没带它时不能动已有封面绑定。
    if ('cover_asset_id' in body) {
      const raw = body.cover_asset_id
      if (raw === null) {
        writeMockDraftCover(draft.id, null)
      } else if (typeof raw === 'string' && raw.trim()) {
        const asset = getMockMediaSnapshot(raw)
        if (!asset) throw new MockError(422, 'VALIDATION_FAILED', '封面图片不存在或已失效')
        if (asset.scan_state !== 'clean' || !asset.url) {
          throw new MockError(422, 'VALIDATION_FAILED', '封面图片尚未通过安全检查')
        }
        writeMockDraftCover(draft.id, { cover_asset_id: raw, cover_url: asset.url })
      } else {
        throw new MockError(422, 'VALIDATION_FAILED', 'cover_asset_id 格式不正确')
      }
    }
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
      const place = getPlace(placeId)
      return {
        position: index + 1,
        place_missing: !place,
        place,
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
    const publishedAt = nowIso()
    state.routePublishedAt.set(routeId, publishedAt)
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
      published_at: publishedAt,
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
    if (!input.people || input.people < 1 || input.people > 12) {
      throw new MockError(422, 'VALIDATION_FAILED', '人数需要在 1-12 之间')
    }
    if (typeof input.preference_text === 'string' && input.preference_text.length > 200) {
      throw new MockError(422, 'VALIDATION_FAILED', '偏好说明请控制在 200 字以内')
    }
    await sleep(900)
    const plan = buildPlan(input)
    state.plans.set(plan.id, plan)
    state.planPreferences.set(plan.id, {
      startPoint: parseStartPoint(input.start_point),
      transports: normalizeTransports(input.transport),
    })
    return plan
  }],

  ['GET', '/plans/:plan_id', (_ctx, params) => {
    const plan = state.plans.get(params.plan_id)
    if (!plan) throw new MockError(404, 'PLAN_NOT_FOUND', '行程不存在')
    return plan
  }],

  ['PATCH', '/plans/:plan_id/days/:day_index', ({ body, user }, params) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '请先登录')
    const plan = state.plans.get(params.plan_id)
    if (!plan) throw new MockError(404, 'PLAN_NOT_FOUND', '行程不存在')
    if (plan.state !== 'READY') {
      throw new MockError(409, 'PLAN_NOT_READY', '这份行程还没生成完，暂时不能微调')
    }

    const dayIndex = Number(params.day_index)
    const daysPlan = plan.days_plan ?? []
    const totalDays = plan.days ?? daysPlan.length
    if (!Number.isInteger(dayIndex) || dayIndex < 1 || dayIndex > totalDays) {
      throw new MockError(404, 'DAY_NOT_FOUND', '指定日期不存在')
    }
    const targetDay = daysPlan.find((day) => day.day_index === dayIndex)
    if (!targetDay) throw new MockError(404, 'DAY_NOT_FOUND', '指定日期不存在')

    const rawIds = body.place_ids
    if (!Array.isArray(rawIds)) throw new MockError(422, 'VALIDATION_FAILED', 'place_ids 必须是数组')
    if (rawIds.length < 1) throw new MockError(422, 'VALIDATION_FAILED', '每天至少保留 1 站')
    if (rawIds.length > 6) throw new MockError(422, 'VALIDATION_FAILED', '每天最多安排 6 站')
    if (!rawIds.every((id): id is string => typeof id === 'string' && id.length > 0)) {
      throw new MockError(422, 'VALIDATION_FAILED', 'place_ids 必须是非空的景点 ID 列表')
    }
    const placeIds: string[] = rawIds
    if (new Set(placeIds).size !== placeIds.length) {
      throw new MockError(422, 'VALIDATION_FAILED', '同一天不能重复安排相同景点')
    }

    const existingById = new Map<string, PlanDayItem>()
    for (const item of targetDay.items ?? []) {
      if (item.place?.id) existingById.set(item.place.id, item)
    }
    const resolved: Array<{ item: PlanDayItem; place: Place }> = []
    for (const placeId of placeIds) {
      const old = existingById.get(placeId)
      const place = getPlace(placeId)
      if (!place || place.status === 'draft') {
        throw new MockError(422, 'VALIDATION_FAILED', '包含不存在或尚未核验的景点')
      }
      const item: PlanDayItem = old ?? {
        order: 0,
        place_missing: false,
        place,
        stay_minutes: 90,
        transport: 'walk',
        price_min: 0,
        price_max: 4000,
        confidence: 'likely',
        reason: '按新的安排加入的站点。',
      }
      resolved.push({ item, place })
    }

    const prefs = state.planPreferences.get(plan.id)
    const storedTransports = normalizeTransports(prefs?.transports ?? [])
    const transports: LegMode[] = storedTransports.length > 0 ? storedTransports : ['walk']
    let previous: RoutePoint | null =
      dayIndex === 1 && prefs?.startPoint ? { ...prefs.startPoint } : null
    const items: PlanDayItem[] = resolved.map(({ item, place }, index) => {
      const current: RoutePoint = { name: place.name, lat: place.lat, lon: place.lon }
      const legFromPrev = previous ? approximateLeg(previous, current, transports) : null
      previous = current
      return {
        ...item,
        order: index + 1,
        place,
        place_missing: false,
        transport: legFromPrev?.mode ?? transports[0],
        leg_from_prev: legFromPrev,
      }
    })
    const nextDaysPlan = daysPlan.map((day) => (day === targetDay ? { ...day, items } : day))

    const updated: MockPlanDetail = {
      ...plan,
      days_plan: nextDaysPlan,
      cost: summarizePlanCost(
        nextDaysPlan.flatMap((day) => day.items ?? []),
        plan.people ?? 1,
      ),
    }
    state.plans.set(plan.id, updated)
    return updated
  }],

  ['DELETE', '/plans/:plan_id', ({ user }, params) => {
    if (!user) throw new MockError(401, 'UNAUTHORIZED', '请先登录')
    if (!state.plans.delete(params.plan_id)) throw new MockError(404, 'PLAN_NOT_FOUND', '行程不存在')
    state.planPreferences.delete(params.plan_id)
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

export function mockRoutePublishedAt(routeId: string): string | undefined {
  return state.routePublishedAt.get(routeId)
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
