import { fetchHome } from '@/api/endpoints'
import type { Schemas } from '@/api/types'

export type HomeTheme = Schemas['HomeTheme']
export type HomeResponse = Schemas['HomeResponse']
export type HomeTopic = Schemas['HomeTopic']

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

interface ShowcaseCacheEntry {
  city: string
  etag: string | null
  data: HomeResponse
}

let showcaseCache: ShowcaseCacheEntry | null = null

/** 测试与显式刷新用；正常加载复用同一城市的 ETag 缓存。 */
export function resetShowcaseCache(): void {
  showcaseCache = null
}

/**
 * 发现页展示数据：直接消费 B-12 GET /home（PR #279），不再在本地拼装首页结构。
 * 同一城市第二次请求会带上一次响应的 ETag；服务端返回 304 时复用缓存数据。
 */
export async function loadShowcaseData(
  options: { city?: string; signal?: AbortSignal } = {},
): Promise<HomeResponse> {
  const city = options.city?.trim() ?? ''
  const cached = showcaseCache?.city === city ? showcaseCache : null
  const result = await fetchHome({
    city: city || undefined,
    ifNoneMatch: cached?.etag ?? undefined,
    signal: options.signal,
  })
  if (result.notModified) {
    if (!cached) throw new Error('首页数据返回 304，但本地没有可复用的缓存')
    return cached.data
  }
  if (!result.data) throw new Error('首页接口没有返回数据')
  showcaseCache = { city, etag: result.etag, data: result.data }
  return result.data
}
