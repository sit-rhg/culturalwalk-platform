import type { Schemas } from '@/api/types'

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
