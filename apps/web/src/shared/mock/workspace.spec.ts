import { describe, expect, it } from 'vitest'

import { buildPlan } from './workspace'

const INPUT = {
  city: 'changsha',
  days: 2,
  people: 2,
  budget_total: 100000,
  include_lodging: false,
}

describe('mock buildPlan 折线与日序', () => {
  it('leg_from_prev.polyline 按 WGS84 [lat, lon] 顺序生成', () => {
    const plan = buildPlan(INPUT)
    const days = plan.days_plan ?? []
    expect(days.length).toBe(2)

    let legCount = 0
    for (const day of days) {
      const items = day.items ?? []
      expect(items.length).toBeGreaterThan(1)
      expect(items[0]?.leg_from_prev ?? null).toBeNull()

      items.forEach((item, index) => {
        if (index === 0) return
        const prev = items[index - 1].place
        const place = item.place
        if (!prev || !place) throw new Error('mock 应返回完整点位')
        const leg = item.leg_from_prev
        if (!leg) throw new Error('非首站应带 leg_from_prev')
        legCount += 1

        // 后端 geo.py 与 RouteMap extractDayPolylines 均按 [lat, lon] 读取。
        expect(leg.polyline).toEqual([
          [prev.lat, prev.lon],
          [place.lat, place.lon],
        ])
        // 长沙点位纬度约 28、经度约 112，反序会立刻在此暴露。
        expect(leg.polyline[0][0]).toBeLessThan(90)
        expect(leg.polyline[0][1]).toBeGreaterThan(90)
      })
    }
    expect(legCount).toBe(days.length * 2)
  })

  it('day_index 升序并保留每日 intro', () => {
    const plan = buildPlan({ ...INPUT, days: 3 })
    const days = plan.days_plan ?? []
    expect(days.map((day) => day.day_index)).toEqual([1, 2, 3])
    for (const day of days) {
      expect(day.intro?.trim().length ?? 0).toBeGreaterThan(0)
    }
  })

  it('默认生成正常行程，显式 degraded 选项才生成整体降级样例', () => {
    const normal = buildPlan(INPUT)
    expect(normal.degraded).toBe(false)
    expect(normal.degraded_reason ?? null).toBeNull()
    expect((normal.steps ?? []).every((step) => step.degraded !== true)).toBe(true)
    const normalLegs = (normal.days_plan ?? []).flatMap((day) =>
      (day.items ?? []).slice(1).map((item) => item.leg_from_prev),
    )
    expect(normalLegs.length).toBeGreaterThan(0)
    expect(normalLegs.every((leg) => leg?.degraded === false)).toBe(true)

    const degraded = buildPlan(INPUT, { degraded: true })
    expect(degraded.degraded).toBe(true)
    expect(degraded.degraded_reason).toBe('map_estimated')
    expect(degraded.steps?.find((step) => step.agent === 'planner')?.degraded).toBe(true)
    const degradedLegs = (degraded.days_plan ?? []).flatMap((day) =>
      (day.items ?? []).slice(1).map((item) => item.leg_from_prev),
    )
    expect(degradedLegs.length).toBeGreaterThan(0)
    expect(degradedLegs.every((leg) => leg?.degraded === true)).toBe(true)
  })
})
