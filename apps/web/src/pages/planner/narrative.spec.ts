import { describe, expect, it } from 'vitest'

import type { Schemas } from '@/api/types'

import {
  formatLegSummary,
  resolveDayIntro,
  resolveDegradedBanner,
  resolveStationReason,
} from './narrative'

type PlanDetail = Schemas['PlanDetail']
type PlanDay = NonNullable<PlanDetail['days_plan']>[number]
type PlanItem = NonNullable<PlanDay['items']>[number]
type RouteLeg = NonNullable<PlanItem['leg_from_prev']>

function place(name: string, extra: Record<string, unknown> = {}) {
  return { id: name, name, lat: 28.1, lon: 112.9, ...extra } as NonNullable<PlanItem['place']>
}

function item(over: Record<string, unknown> = {}): PlanItem {
  return { place_missing: false, place: place('岳麓山'), ...over } as PlanItem
}

function day(over: Record<string, unknown> = {}): PlanDay {
  return { day_index: 1, items: [item()], ...over } as PlanDay
}

function leg(over: Record<string, unknown> = {}): RouteLeg {
  return {
    from_name: '岳麓山',
    to_name: '爱晚亭',
    mode: 'walk',
    distance_m: 850,
    duration_minutes: 12,
    instruction: '沿登高路南行',
    polyline: [],
    degraded: false,
    ...over,
  } as RouteLeg
}

describe('resolveDayIntro', () => {
  it('优先使用非空 day.intro 并标记为 AI 导语', () => {
    const result = resolveDayIntro(day({ intro: '  今天从岳麓山出发，慢看湖湘文脉。  ' }), null)
    expect(result.label).toBe('AI 导语')
    expect(result.text).toBe('今天从岳麓山出发，慢看湖湘文脉。')
  })

  it('没有 intro 时按站点、片区、标签与时长生成确定性行程摘要', () => {
    const d = day({
      intro: '   ',
      items: [
        item({
          stay_minutes: 60,
          place: place('岳麓山', { district: '岳麓区', culture_tags: ['山水', '书院'] }),
        }),
        item({
          order: 2,
          stay_minutes: 90,
          place: place('爱晚亭', { district: '岳麓区', culture_tags: ['山水', '人文'] }),
        }),
      ],
    })
    const first = resolveDayIntro(d, null)
    const second = resolveDayIntro(d, null)
    expect(first.label).toBe('行程摘要')
    expect(first.text).toBe(second.text)
    expect(first.text.length).toBeGreaterThan(0)
    expect(first.text).toContain('岳麓山')
    expect(first.text).toContain('岳麓区')
    expect(first.text).toMatch(/山水|人文|书院/)
    expect(first.text).toContain('2.5 小时')
    expect(first.text).not.toMatch(/undefined|null/)
  })

  it('站点缺失或字段不全时也能给出可读摘要，永不返回空值', () => {
    const empty = resolveDayIntro(day({ day_index: 2, items: [] }), null)
    expect(empty.label).toBe('行程摘要')
    expect(empty.text.length).toBeGreaterThan(0)
    expect(empty.text).not.toMatch(/undefined|null/)

    const missingPlace = resolveDayIntro(
      day({ items: [item({ place: null, place_missing: true })] }),
      null,
    )
    expect(missingPlace.text.length).toBeGreaterThan(0)
    expect(missingPlace.text).not.toMatch(/undefined|null/)
  })
})

describe('resolveStationReason', () => {
  it('真实 AI 理由保留原文并标注 AI 推荐理由', () => {
    const reason = '岳麓山是湖湘文化的重要发源地，书院与山水在此相映。'
    const result = resolveStationReason(item({ reason }))
    expect(result.label).toBe('AI 推荐理由')
    expect(result.text).toBe(reason)
  })

  it('识别规则兜底占位文案并标注规则编排说明', () => {
    expect(resolveStationReason(item({ reason: '按主题与顺路度编排' })).label).toBe('规则编排说明')
    expect(resolveStationReason(item({ reason: '按主题与顺路度编排，离上一个点步行 12 分钟。' })).label).toBe(
      '规则编排说明',
    )
    expect(resolveStationReason(item({ reason: '门票价格来自已核实来源' })).label).toBe('规则编排说明')
    expect(resolveStationReason(item({ reason: '没有价格来源，待核实' })).label).toBe('规则编排说明')
  })

  it('识别后端真实兜底常量 REASON_UNTRUSTED 与 REASON_PLACE_MISSING', () => {
    const untrusted = resolveStationReason(item({ reason: '价格来源未核实，仅供参考' }))
    expect(untrusted.label).toBe('规则编排说明')
    expect(untrusted.source).toBe('rule')
    expect(untrusted.text).toBe('价格来源未核实，仅供参考')

    const placeMissing = resolveStationReason(item({ reason: '点位资料缺失，待核实' }))
    expect(placeMissing.label).toBe('规则编排说明')
    expect(placeMissing.source).toBe('rule')
    expect(placeMissing.text).toBe('点位资料缺失，待核实')
  })

  it('含「按主题」的真实 AI 理由不得误判为规则编排说明', () => {
    const reason = '你选择按主题深度游览，这条线把湖湘书院与山水串成一段安静的步行。'
    const result = resolveStationReason(item({ reason }))
    expect(result.label).toBe('AI 推荐理由')
    expect(result.source).toBe('ai')
    expect(result.text).toBe(reason)
  })

  it('没有理由时按标签整理，并标注据标签整理', () => {
    const result = resolveStationReason(
      item({ reason: '', place: place('岳麓书院', { culture_tags: ['书院', '湖湘文化'] }) }),
    )
    expect(result.label).toBe('据标签整理')
    expect(result.text).toContain('书院')
    expect(result.text).toContain('湖湘文化')
  })

  it('无理由也无标签时安全兜底，标注暂无推荐说明', () => {
    const result = resolveStationReason(item({ reason: '  ', place: place('某点位', { culture_tags: [] }) }))
    expect(result.label).toBe('暂无推荐说明')
    expect(result.text.length).toBeGreaterThan(0)
    expect(result.text).not.toMatch(/undefined|null/)
  })
})

describe('resolveDegradedBanner', () => {
  const basePlan = (over: Record<string, unknown> = {}) =>
    ({ id: 'p1', state: 'READY', days_plan: [], ...over }) as PlanDetail

  it('没有降级迹象时不展示', () => {
    const banner = resolveDegradedBanner(basePlan({ steps: [{ agent: 'researcher', status: 'done' }] }))
    expect(banner.visible).toBe(false)
    expect(banner.messages).toEqual([])
    expect(resolveDegradedBanner(null).visible).toBe(false)
  })

  it('按卡面映射 degraded_reason 中的常见原因代码，且不暴露英文', () => {
    const banner = resolveDegradedBanner(
      basePlan({
        degraded: true,
        degraded_reason: 'llm_fallback、map_estimated、theme_fallback、budget_trimmed',
      }),
    )
    expect(banner.visible).toBe(true)
    expect(banner.messages).toContain('AI 文案服务暂不可用，已切换规则编排兜底')
    expect(banner.messages).toContain('路网耗时为直线估算')
    expect(banner.messages).toContain('所选主题命中偏少，已为您扩展相近文化点位')
    expect(banner.messages).toContain('已按预算上限自动替换部分高票价点位')
    expect(banner.summary).not.toMatch(/llm_fallback|map_estimated|theme_fallback|budget_trimmed/)
  })

  it('未知原因代码使用安全中文兜底，不暴露英文与堆栈', () => {
    const banner = resolveDegradedBanner(
      basePlan({ degraded: true, degraded_reason: 'internal_error: TypeError at service.py:42' }),
    )
    expect(banner.visible).toBe(true)
    expect(banner.messages.length).toBeGreaterThan(0)
    expect(banner.summary).not.toMatch(/internal_error|TypeError|service\.py/i)
    expect(banner.summary).toContain('降级')
  })

  it('plan.degraded 为真但无原因时仍给出通用中文提示', () => {
    const banner = resolveDegradedBanner(basePlan({ degraded: true }))
    expect(banner.visible).toBe(true)
    expect(banner.messages.length).toBeGreaterThan(0)
    expect(banner.summary).not.toMatch(/undefined|null/)
  })

  it('步骤 degraded 与 failed 也会触发提示', () => {
    const degraded = resolveDegradedBanner(
      basePlan({ steps: [{ agent: 'planner', status: 'done', degraded: true }] }),
    )
    expect(degraded.visible).toBe(true)
    expect(degraded.summary).toContain('排行程')
    expect(degraded.summary).toContain('降级')

    const failed = resolveDegradedBanner(
      basePlan({ steps: [{ agent: 'verifier', status: 'failed' }] }),
    )
    expect(failed.visible).toBe(true)
    expect(failed.summary).toContain('核价格')
    expect(failed.summary).toContain('失败')
  })
})

describe('formatLegSummary', () => {
  it('输出紧凑路段摘要', () => {
    expect(formatLegSummary(leg())?.text).toBe('步行约 850m · 12 分钟 · 沿登高路南行')
  })

  it('超过 1km 用 km、超过 60 分钟用小时分钟，并映射交通方式', () => {
    const result = formatLegSummary(leg({ mode: 'metro', distance_m: 1200, duration_minutes: 75 }))
    expect(result?.text).toBe('地铁约 1.2km · 1 小时 15 分钟 · 沿登高路南行')
    expect(formatLegSummary(leg({ mode: 'bus' }))?.text.startsWith('公交约 ')).toBe(true)
    expect(formatLegSummary(leg({ mode: 'taxi' }))?.text.startsWith('打车约 ')).toBe(true)
    expect(formatLegSummary(leg({ mode: 'bike' }))?.text.startsWith('骑行约 ')).toBe(true)
  })

  it('没有指示语时不留下多余分隔符', () => {
    expect(formatLegSummary(leg({ instruction: '   ' }))?.text).toBe('步行约 850m · 12 分钟')
  })

  it('degraded 为真时附带估算标签', () => {
    const result = formatLegSummary(leg({ degraded: true }))
    expect(result?.degraded).toBe(true)
    expect(result?.label).toBe('估算')
    expect(formatLegSummary(leg({ degraded: false }))?.label).toBeNull()
  })

  it('没有路段时返回 null', () => {
    expect(formatLegSummary(null)).toBeNull()
    expect(formatLegSummary(undefined)).toBeNull()
  })
})
