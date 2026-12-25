import type { Schemas } from '@/api/types'
import { BASE_BROWSE_THEMES } from './filters'

type ThemeTag = (typeof BASE_BROWSE_THEMES)[number]
type RouteWithThemes = Pick<Schemas['RouteSummary'], 'theme_tags'>

export type TopicSeed = {
  id: string
  title: string
  subtitle: string
  theme: ThemeTag
}

/**
 * 临时视图类型；PR #279 合入并 pnpm gen 后替换为 Schemas['HomeTopic']。
 */
export type HomeTopic = TopicSeed & {
  route_count: number
}

/** 长沙文化策展专题：theme 必须落在 BASE_BROWSE_THEMES 的真实标签内。 */
export const TOPIC_SEEDS: readonly TopicSeed[] = [
  {
    id: 'academies',
    title: '书院文脉',
    subtitle: '循着岳麓书院与城南书院的讲学余韵',
    theme: '教育',
  },
  {
    id: 'old-streets',
    title: '老街市井',
    subtitle: '走进潮宗街、太平街的麻石巷与人间烟火',
    theme: '民俗',
  },
  {
    id: 'xiang-river-nature',
    title: '湘江自然',
    subtitle: '沿江洲与岳麓山，读一城山水',
    theme: '自然',
  },
  {
    id: 'modern-changsha',
    title: '近代风云',
    subtitle: '从开埠到抗战，重走长沙近代现场',
    theme: '近代史',
  },
  {
    id: 'red-memory',
    title: '红色印记',
    subtitle: '寻访革命旧址与城市红色记忆',
    theme: '红色',
  },
]

/** 按路线 theme_tags 统计专题命中数；没有命中的专题不展示。 */
export function computeTopics(routes: readonly RouteWithThemes[]): HomeTopic[] {
  return TOPIC_SEEDS.map((topic) => ({
    ...topic,
    route_count: routes.filter((route) => route.theme_tags?.includes(topic.theme)).length,
  })).filter((topic) => topic.route_count >= 1)
}
