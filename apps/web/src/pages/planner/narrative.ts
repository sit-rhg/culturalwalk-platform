import type { Schemas } from '@/api/types'

type PlanDetail = Schemas['PlanDetail']
type PlanDay = NonNullable<PlanDetail['days_plan']>[number]
type PlanItem = NonNullable<PlanDay['items']>[number]
type RouteLeg = NonNullable<PlanItem['leg_from_prev']>

interface NarrativePlace {
  name?: string | null
  district?: string | null
  culture_tags?: string[] | null
  summary?: string | null
}

export interface NarrativeItem {
  order?: number
  place?: NarrativePlace | null
  place_missing?: boolean
  stay_minutes?: number
  reason?: string | null
  leg_from_prev?: RouteLeg | null
}

export interface NarrativeDay {
  day_index?: number
  intro?: string | null
  items?: NarrativeItem[]
}

export interface NarrativePlan {
  city?: string | null
  days?: number | null
  degraded?: boolean
  degraded_reason?: string | null
  steps?: { agent?: string | null; status?: string | null; degraded?: boolean }[] | null
  days_plan?: NarrativeDay[] | null
}

export interface DayIntro {
  text: string
  label: 'AI 导语' | '行程摘要'
}

export interface StationReason {
  text: string
  label: 'AI 推荐理由' | '规则编排说明' | '据标签整理' | '暂无推荐说明'
  source: 'ai' | 'rule' | 'tags' | 'none'
}

export interface DegradedBanner {
  visible: boolean
  messages: string[]
  summary: string
}

export interface LegSummary {
  text: string
  degraded: boolean
  label: '估算' | null
}

const RULE_REASON_PATTERNS: RegExp[] = [
  /按主题与顺路度/,
  /按主题/,
  /顺路度编排/,
  /离上一个点/,
  /规则编排|规则兜底|系统编排|默认编排/,
  /门票价格来自|没有价格来源|价格来源.{0,6}待核实/,
  /按你选的.{0,24}主题匹配/,
]

const DEGRADED_REASON_MESSAGES: Record<string, string> = {
  llm_fallback: 'AI 文案服务暂不可用，已切换规则编排兜底',
  map_estimated: '路网耗时为直线估算',
  theme_fallback: '所选主题命中偏少，已为您扩展相近文化点位',
  budget_trimmed: '已按预算上限自动替换部分高票价点位',
  budget_auto_adjusted: '已按预算上限自动替换部分高票价点位',
}

const UNKNOWN_REASON_MESSAGE = '部分安排已启用降级兜底，具体原因暂无法识别，请以现场信息为准'
const GENERIC_DEGRADED_MESSAGE = '本次行程启用了降级兜底，部分内容可能为规则估算，请以现场信息为准'

const STEP_LABELS: Record<string, string> = {
  researcher: '查资料',
  planner: '排行程',
  critic: '挑问题',
  verifier: '核价格',
}

const MODE_LABELS: Record<string, string> = {
  walk: '步行',
  metro: '地铁',
  bus: '公交',
  taxi: '打车',
  bike: '骑行',
}

function cleanText(value: string | null | undefined): string {
  return typeof value === 'string' ? value.trim() : ''
}

function uniqueTexts(values: (string | null | undefined)[]): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const value of values) {
    const text = cleanText(value)
    if (text && !seen.has(text)) {
      seen.add(text)
      out.push(text)
    }
  }
  return out
}

function formatMinutes(totalMinutes: number): string {
  const minutes = Math.round(totalMinutes)
  if (minutes <= 0) return ''
  const hours = Math.floor(minutes / 60)
  const rest = minutes % 60
  if (hours === 0) return `${rest} 分钟`
  if (rest === 0) return `${hours} 小时`
  if (rest === 30) return `${hours}.5 小时`
  return `${hours} 小时 ${rest} 分钟`
}

export function resolveDayIntro(day: NarrativeDay | null | undefined, _plan?: NarrativePlan | null): DayIntro {
  const intro = cleanText(day?.intro)
  if (intro) return { text: intro, label: 'AI 导语' }

  const dayIndex = typeof day?.day_index === 'number' && Number.isFinite(day.day_index) ? day.day_index : 1
  const items = Array.isArray(day?.items) ? day.items : []
  const count = items.length
  if (count === 0) {
    return {
      text: `第 ${dayIndex} 天暂未安排具体站点，可结合城市漫步与周边文化点位灵活探索。`,
      label: '行程摘要',
    }
  }

  const names = uniqueTexts(items.map((item) => item.place?.name))
  const districts = uniqueTexts(items.map((item) => item.place?.district))
  const tags = uniqueTexts(items.flatMap((item) => item.place?.culture_tags ?? []))
  const totalMinutes = items.reduce((sum, item) => {
    const stay = Number(item.stay_minutes)
    return Number.isFinite(stay) && stay > 0 ? sum + stay : sum
  }, 0)

  const durationText = formatMinutes(totalMinutes)
  const districtText = districts.slice(0, 2).join('、')
  const tagText = tags.length ? `，主题侧重${tags.slice(0, 3).join('、')}` : ''
  const durationPhrase = durationText ? `，预计停留约 ${durationText}` : ''

  if (names.length === 0) {
    const place = districtText ? `位于${districtText}` : '具体地点待确认'
    return {
      text: `第 ${dayIndex} 天安排了 ${count} 站文化点位，${place}${tagText}${durationPhrase}。`,
      label: '行程摘要',
    }
  }

  if (names.length === 1) {
    const districtPhrase = districtText ? `，位于${districtText}` : ''
    return {
      text: `第 ${dayIndex} 天主要游览${names[0]}${districtPhrase}${tagText}${durationPhrase}。`,
      label: '行程摘要',
    }
  }

  const districtPhrase = districtText ? `，覆盖${districtText}` : ''
  return {
    text: `第 ${dayIndex} 天从${names[0]}出发，串联${names.slice(1, 4).join('、')}等 ${count} 站${districtPhrase}${tagText}${durationPhrase}。`,
    label: '行程摘要',
  }
}

export function resolveStationReason(item: NarrativeItem | null | undefined): StationReason {
  const raw = cleanText(item?.reason)
  if (raw) {
    if (RULE_REASON_PATTERNS.some((pattern) => pattern.test(raw))) {
      return { text: raw, label: '规则编排说明', source: 'rule' }
    }
    return { text: raw, label: 'AI 推荐理由', source: 'ai' }
  }

  const tags = uniqueTexts(item?.place?.culture_tags ?? [])
  if (tags.length > 0) {
    const name = cleanText(item?.place?.name)
    const nameText = name ? `「${name}」的` : ''
    return {
      text: `结合${nameText}${tags.slice(0, 3).join('、')}文化标签整理，适合按兴趣重点游览。`,
      label: '据标签整理',
      source: 'tags',
    }
  }

  return {
    text: '该站暂无推荐说明，建议结合现场导览了解。',
    label: '暂无推荐说明',
    source: 'none',
  }
}

export function resolveDegradedBanner(plan: NarrativePlan | null | undefined): DegradedBanner {
  if (!plan) return { visible: false, messages: [], summary: '' }

  const messages: string[] = []
  const push = (message: string) => {
    if (message && !messages.includes(message)) messages.push(message)
  }

  const rawReason = cleanText(plan.degraded_reason)
  const tokens = rawReason
    .split(/[、,，;；\n]+/)
    .map((token) => token.trim())
    .filter(Boolean)
  for (const token of tokens) {
    push(DEGRADED_REASON_MESSAGES[token] ?? UNKNOWN_REASON_MESSAGE)
  }
  if (plan.degraded === true && messages.length === 0) {
    push(GENERIC_DEGRADED_MESSAGE)
  }

  const steps = Array.isArray(plan.steps) ? plan.steps : []
  for (const step of steps) {
    const agent = cleanText(step.agent)
    const label = STEP_LABELS[agent] ?? '行程'
    if (step.degraded === true) {
      push(`「${label}」环节已降级兜底`)
    }
    if (step.status === 'failed') {
      push(`「${label}」环节执行失败，结果可能不完整`)
    }
  }

  return {
    visible: messages.length > 0,
    messages,
    summary: messages.join('；'),
  }
}

export function formatLegSummary(leg: RouteLeg | null | undefined): LegSummary | null {
  if (!leg) return null

  const parts: string[] = []
  const mode = MODE_LABELS[cleanText(leg.mode)] ?? '前往'
  const distance = Number(leg.distance_m)
  if (Number.isFinite(distance) && distance > 0) {
    const distanceText = distance >= 1000 ? `${(distance / 1000).toFixed(1)}km` : `${Math.round(distance)}m`
    parts.push(`${mode}约 ${distanceText}`)
  }
  const minutes = Number(leg.duration_minutes)
  if (Number.isFinite(minutes) && minutes > 0) {
    parts.push(formatMinutes(minutes))
  }
  const instruction = cleanText(leg.instruction)
  if (instruction) parts.push(instruction)

  if (parts.length === 0) parts.push('前往下一站')

  const degraded = leg.degraded === true
  return {
    text: parts.join(' · '),
    degraded,
    label: degraded ? '估算' : null,
  }
}
