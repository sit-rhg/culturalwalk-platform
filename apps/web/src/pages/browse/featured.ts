import { fetchRoutePage } from '@/api/endpoints'
import type { Schemas } from '@/api/types'
import { computeTopics } from './topics'
import type { HomeTopic } from './topics'

export type { HomeTopic } from './topics'

/**
 * 临时视图类型；PR #279 合入并 pnpm gen 后替换为 Schemas['HomeTheme']。
 */
export type HomeTheme = {
  tag: NonNullable<Schemas['RouteSummary']['theme_tags']>[number]
  route_count: number
}

/**
 * 临时视图类型；PR #279 合入并 pnpm gen 后替换为 Schemas['HomeResponse']。
 */
export type HomeResponse = {
  featured_official: Schemas['RouteSummary'][]
  trending_community: Schemas['RouteSummary'][]
  themes: HomeTheme[]
  topics: HomeTopic[]
}

export interface MarqueeSpot {
  label: string
  tagline: string
  keyword: string
}

/** 首页街区跑马灯词条：点击直接触发搜索 */
export const MARQUEE_SPOTS: readonly MarqueeSpot[] = [
  { label: '岳麓书院', tagline: '千年学府弦歌', keyword: '岳麓书院' },
  { label: '橘子洲头', tagline: '湘江落日江风', keyword: '橘子洲' },
  { label: '潮宗街', tagline: '麻石古巷新店', keyword: '潮宗街' },
  { label: '湖南博物院', tagline: '马王堆汉墓瑰宝', keyword: '博物' },
  { label: '太平老街', tagline: '百年市井烟火', keyword: '太平老街' },
  { label: '天心阁', tagline: '古城墙近代史', keyword: '天心阁' },
]

/**
 * 选出顶部精选宣传橱窗的路线：
 * 1. 优先官方精选（channel === 'official'），按收藏数倒序；
 * 2. 不足 limit 条时用其余路线按收藏数倒序补齐；
 * 3. 按 id 去重，避免重复轮播。
 */
export function pickFeatured(
  routes: readonly Schemas['RouteSummary'][],
  limit = 5,
): Schemas['RouteSummary'][] {
  if (limit <= 0 || !routes.length) return []
  const seen = new Set<string>()
  const unique: Schemas['RouteSummary'][] = []
  for (const item of routes) {
    if (!item?.id || seen.has(item.id)) continue
    seen.add(item.id)
    unique.push(item)
  }
  const byFavDesc = (a: Schemas['RouteSummary'], b: Schemas['RouteSummary']) =>
    (b.favorite_count ?? 0) - (a.favorite_count ?? 0)

  const official = unique.filter((item) => item.channel === 'official').sort(byFavDesc)
  const others = unique.filter((item) => item.channel !== 'official').sort(byFavDesc)
  return [...official, ...others].slice(0, limit)
}

export type QuickTheme = {
  tag: string
  route_count: number | null
}

/**
 * 构造热门主题按钮：只有 data.themes 明确给出的计数才算已知，
 * 未知保持 null，加载中或失败时不能把未知伪装成 0。
 */
export function buildQuickThemes(
  preferredThemes: readonly string[],
  themeCounts: readonly HomeTheme[],
  fallbackThemes: readonly string[],
  limit = 6,
): QuickTheme[] {
  const counts = new Map(themeCounts.map((item) => [item.tag, item.route_count]))
  const base = preferredThemes.length
    ? preferredThemes
    : themeCounts.length
      ? themeCounts.map((item) => item.tag)
      : fallbackThemes
  return base.slice(0, limit).map((tag) => ({
    tag,
    route_count: counts.get(tag) ?? null,
  }))
}

const SHOWCASE_ROUTE_LIMIT = 50
const SHOWCASE_LIMITS = {
  featuredOfficial: 6,
  trendingCommunity: 6,
  themes: 12,
  topics: 5,
} as const

function uniqueRoutes(routes: readonly Schemas['RouteSummary'][]): Schemas['RouteSummary'][] {
  const seen = new Set<string>()
  const unique: Schemas['RouteSummary'][] = []
  for (const item of routes) {
    if (!item?.id || seen.has(item.id)) continue
    seen.add(item.id)
    unique.push(item)
  }
  return unique
}

function byFavoriteCountDesc(
  a: Schemas['RouteSummary'],
  b: Schemas['RouteSummary'],
): number {
  return (b.favorite_count ?? 0) - (a.favorite_count ?? 0)
}

function aggregateThemes(
  routes: readonly Schemas['RouteSummary'][],
  limit: number,
): HomeTheme[] {
  const counts = new Map<string, number>()
  const firstSeen: string[] = []
  for (const route of routes) {
    for (const tag of new Set(route.theme_tags ?? [])) {
      if (!tag) continue
      if (!counts.has(tag)) firstSeen.push(tag)
      counts.set(tag, (counts.get(tag) ?? 0) + 1)
    }
  }
  return [...firstSeen]
    .sort((a, b) => (counts.get(b) ?? 0) - (counts.get(a) ?? 0))
    .slice(0, limit)
    .map((tag) => ({ tag, route_count: counts.get(tag) ?? 0 }))
}

/**
 * 发现页展示数据的单点适配器，返回结构与 B-12 GET /home 同构。
 *
 * 当前 main 仍是 OpenAPI 2.1.6，/home 尚未合入，因此这里用现有 GET /routes
 * 拉一页公开路线并在本地聚合。待 PR #279（OpenAPI 2.1.9）合入后，只需把
 * 下面的 fetchRoutePage 换成 GET /home，并透传 ?city= 与 If-None-Match/ETag；
 * 返回结构保持 HomeResponse 不变，调用方无需改动。
 */
export async function loadShowcaseData(options: { city?: string } = {}): Promise<HomeResponse> {
  const params = new URLSearchParams()
  params.set('limit', String(SHOWCASE_ROUTE_LIMIT))
  const city = options.city?.trim()
  if (city) params.set('city', city)

  const page = await fetchRoutePage(params.toString())
  const routes = uniqueRoutes(page.items)
  const featuredOfficial = routes
    .filter((item) => item.channel === 'official')
    .sort(byFavoriteCountDesc)
    .slice(0, SHOWCASE_LIMITS.featuredOfficial)
  const trendingCommunity = routes
    .filter((item) => item.channel === 'user')
    .sort(byFavoriteCountDesc)
    .slice(0, SHOWCASE_LIMITS.trendingCommunity)

  return {
    featured_official: featuredOfficial,
    trending_community: trendingCommunity,
    themes: aggregateThemes(routes, SHOWCASE_LIMITS.themes),
    topics: computeTopics(routes).slice(0, SHOWCASE_LIMITS.topics),
  }
}
