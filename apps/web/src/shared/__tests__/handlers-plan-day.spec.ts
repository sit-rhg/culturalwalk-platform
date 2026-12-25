import { describe, expect, it } from 'vitest'

import type { Schemas } from '@/api/types'

import { handleMock, MockError } from '@/shared/mock/handlers'

type PlanDetail = Schemas['PlanDetail']
type PlanInput = Schemas['PlanInput']
type PlanItem = NonNullable<NonNullable<NonNullable<PlanDetail['days_plan']>[number]['items']>[number]>

const TOKEN = 'mock-token:u-001'

function call<T>(method: string, path: string, body?: unknown, token: string | null = TOKEN): Promise<T> {
  return handleMock<T>(method, path, new URLSearchParams(), body, token)
}

async function newPlan(
  days = 1,
  pace: 'relaxed' | 'normal' | 'packed' = 'normal',
  extra: Partial<PlanInput> = {},
): Promise<PlanDetail> {
  return call<PlanDetail>('POST', '/plans', {
    city: 'changsha',
    days,
    people: 2,
    budget_total: 60000,
    pace,
    transport: ['walk'],
    ...extra,
  })
}

function itemsOf(plan: PlanDetail, dayIndex = 1): PlanItem[] {
  const day = (plan.days_plan ?? []).find((entry) => entry.day_index === dayIndex)
  if (!day) throw new Error('test plan is missing day ' + dayIndex)
  return day.items ?? []
}

function idsOf(items: PlanItem[]): string[] {
  return items.map((item) => item.place?.id ?? '')
}

function expectCostInvariant(plan: PlanDetail): void {
  const cost = plan.cost
  expect(cost).toBeTruthy()
  expect(cost?.min_total).toBeGreaterThanOrEqual(0)
  expect(cost?.max_total).toBeGreaterThanOrEqual(cost?.min_total ?? 0)
}

describe('mock PATCH /plans/:plan_id/days/:day_index', () => {
  it('调序后 order=1..N、重算 leg_from_prev 与费用，详情/分享读取最新顺序', async () => {
    const plan = await newPlan()
    const originalIds = idsOf(itemsOf(plan))
    expect(originalIds).toHaveLength(3)
    expect(plan.cost).toMatchObject({ min_total: 0, max_total: 24000, unknown_count: 0 })
    expectCostInvariant(plan)

    const swappedIds = [originalIds[1], originalIds[0], originalIds[2]]
    const reordered = await call<PlanDetail>('PATCH', `/plans/${plan.id}/days/1`, {
      place_ids: swappedIds,
    })

    const reorderedItems = itemsOf(reordered)
    expect(reordered.state).toBe('READY')
    expect(reorderedItems.map((item) => item.order)).toEqual([1, 2, 3])
    expect(idsOf(reorderedItems)).toEqual(swappedIds)
    expect(reorderedItems.every((item) => item.place_missing === false)).toBe(true)
    expect(reorderedItems[0].leg_from_prev).toBeNull()
    expect(reorderedItems[0].transport).toBe('walk')
    for (let i = 1; i < reorderedItems.length; i += 1) {
      const leg = reorderedItems[i].leg_from_prev
      expect(leg).toBeTruthy()
      expect(leg?.from_name).toBe(reorderedItems[i - 1].place?.name)
      expect(leg?.to_name).toBe(reorderedItems[i].place?.name)
      expect(['walk', 'metro', 'bus', 'taxi', 'bike']).toContain(leg?.mode)
      expect(leg?.distance_m).toBeGreaterThan(0)
      expect(leg?.duration_minutes).toBeGreaterThanOrEqual(1)
      expect(leg?.instruction).toContain(reorderedItems[i - 1].place?.name ?? '')
      expect(leg?.polyline).toEqual([
        [reorderedItems[i - 1].place?.lat, reorderedItems[i - 1].place?.lon],
        [reorderedItems[i].place?.lat, reorderedItems[i].place?.lon],
      ])
      expect(leg?.degraded).toBe(true)
      expect(reorderedItems[i].transport).toBe(leg?.mode)
    }
    expect(reordered.cost).toMatchObject({ min_total: 0, max_total: 24000, unknown_count: 0 })
    expectCostInvariant(reordered)

    const refreshed = await call<PlanDetail>('GET', `/plans/${plan.id}`)
    expect(idsOf(itemsOf(refreshed))).toEqual(swappedIds)

    const keptIds = [swappedIds[0], swappedIds[1]]
    const shrunk = await call<PlanDetail>('PATCH', `/plans/${plan.id}/days/1`, {
      place_ids: keptIds,
    })
    const shrunkItems = itemsOf(shrunk)
    expect(shrunkItems.map((item) => item.order)).toEqual([1, 2])
    expect(idsOf(shrunkItems)).toEqual(keptIds)
    expect(shrunkItems[0].leg_from_prev).toBeNull()
    expect(shrunkItems[1].leg_from_prev?.from_name).toBe(shrunkItems[0].place?.name)
    expect(shrunk.cost).toMatchObject({ min_total: 0, max_total: 16000, unknown_count: 0 })
    expectCostInvariant(shrunk)

    const share = await call<{ share_token: string; share_path: string }>(
      'POST',
      `/plans/${plan.id}/share`,
    )
    const shared = await call<Schemas['SharedPlanDetail']>(
      'GET',
      `/plans/shared/${share.share_token}`,
    )
    expect(shared.days_plan?.[0]?.items?.map((item) => item.place?.id)).toEqual(keptIds)
    expect(shared.cost).toMatchObject({ min_total: 0, max_total: 16000 })

    const single = await call<PlanDetail>('PATCH', `/plans/${plan.id}/days/1`, {
      place_ids: [keptIds[0]],
    })
    expect(itemsOf(single)).toHaveLength(1)
    expect(single.cost).toMatchObject({ min_total: 0, max_total: 8000, unknown_count: 0 })
    expectCostInvariant(single)
  }, 15000)

  it('packed 档连续重排/删除与跨天行程均全量重算，始终保持 min_total <= max_total', async () => {
    const packed = await newPlan(1, 'packed')
    expect(idsOf(itemsOf(packed))).toHaveLength(4)
    expect(packed.cost).toMatchObject({ min_total: 0, max_total: 32000 })
    expectCostInvariant(packed)

    let ids = idsOf(itemsOf(packed))
    let current = packed
    while (ids.length > 2) {
      ids = ids.slice(1)
      current = await call<PlanDetail>('PATCH', `/plans/${packed.id}/days/1`, { place_ids: ids })
      expect(itemsOf(current)).toHaveLength(ids.length)
      expect(current.cost?.min_total).toBe(0)
      expect(current.cost?.max_total).toBe(ids.length * 4000 * 2)
      expectCostInvariant(current)
    }
    expect(current.cost).toMatchObject({ min_total: 0, max_total: 16000 })

    const swapped = [ids[1], ids[0]]
    current = await call<PlanDetail>('PATCH', `/plans/${packed.id}/days/1`, { place_ids: swapped })
    expect(current.cost).toMatchObject({ min_total: 0, max_total: 16000 })
    expectCostInvariant(current)

    current = await call<PlanDetail>('PATCH', `/plans/${packed.id}/days/1`, {
      place_ids: [swapped[1]],
    })
    expect(itemsOf(current)).toHaveLength(1)
    expect(current.cost).toMatchObject({ min_total: 0, max_total: 8000 })
    expectCostInvariant(current)

    const multi = await newPlan(2, 'normal')
    expect(multi.cost).toMatchObject({ min_total: 0, max_total: 48000 })
    expectCostInvariant(multi)

    const nextDay1 = idsOf(itemsOf(multi, 1)).slice(1)
    const afterMulti = await call<PlanDetail>('PATCH', `/plans/${multi.id}/days/1`, {
      place_ids: nextDay1,
    })
    expect(idsOf(itemsOf(afterMulti, 1))).toEqual(nextDay1)
    expect(itemsOf(afterMulti, 2)).toHaveLength(3)
    expect(afterMulti.cost).toMatchObject({ min_total: 0, max_total: 40000, unknown_count: 0 })
    expectCostInvariant(afterMulti)
  }, 15000)

  it('未知费用项按后端口径单独计数，重排/删除后 unknown_count 与金额一起重算', async () => {
    const plan = await newPlan()
    const items = itemsOf(plan)
    items[1].price_min = null
    items[1].price_max = null

    const reordered = await call<PlanDetail>('PATCH', `/plans/${plan.id}/days/1`, {
      place_ids: idsOf(items),
    })
    expect(reordered.cost).toMatchObject({ min_total: 0, max_total: 16000, unknown_count: 1 })
    expectCostInvariant(reordered)

    const knownIds = idsOf(items).filter((_, index) => index !== 1)
    const withoutUnknown = await call<PlanDetail>('PATCH', `/plans/${plan.id}/days/1`, {
      place_ids: knownIds,
    })
    expect(withoutUnknown.cost).toMatchObject({ min_total: 0, max_total: 16000, unknown_count: 0 })
    expectCostInvariant(withoutUnknown)

    const partial = await newPlan()
    const partialItems = itemsOf(partial)
    partialItems[0].price_min = null
    const afterPartial = await call<PlanDetail>('PATCH', `/plans/${partial.id}/days/1`, {
      place_ids: idsOf(partialItems),
    })
    expect(afterPartial.cost).toMatchObject({ min_total: 0, max_total: 16000, unknown_count: 1 })
    expectCostInvariant(afterPartial)
  }, 15000)

  it('第 1 天首站按出发点生成路线并回写 transport，第 2 天首站不复用出发点', async () => {
    const plan = await newPlan(2, 'normal', {
      start_point: { lat: 28.3, lon: 113.1, label: ' 火车站 ' },
      transport: ['walk', 'metro'],
    })
    const day1 = itemsOf(plan, 1)
    const patched1 = await call<PlanDetail>('PATCH', `/plans/${plan.id}/days/1`, {
      place_ids: idsOf(day1),
    })
    const items1 = itemsOf(patched1, 1)
    const firstLeg = items1[0].leg_from_prev
    expect(firstLeg).toBeTruthy()
    expect(firstLeg?.from_name).toBe('火车站')
    expect(firstLeg?.to_name).toBe(items1[0].place?.name)
    expect(firstLeg?.mode).toBe('metro')
    expect(firstLeg?.polyline).toEqual([
      [28.3, 113.1],
      [items1[0].place?.lat, items1[0].place?.lon],
    ])
    expect(firstLeg?.degraded).toBe(true)
    expect(items1[0].transport).toBe('metro')
    expect(items1[1].leg_from_prev?.from_name).toBe(items1[0].place?.name)
    expect(items1[1].leg_from_prev?.degraded).toBe(true)
    expect(items1[1].transport).toBe(items1[1].leg_from_prev?.mode)
    expect(items1[1].transport).toBe('walk')

    const day2 = itemsOf(plan, 2)
    const patched2 = await call<PlanDetail>('PATCH', `/plans/${plan.id}/days/2`, {
      place_ids: idsOf(day2),
    })
    const items2 = itemsOf(patched2, 2)
    expect(items2[0].leg_from_prev).toBeNull()
    expect(items2[0].transport).toBe('walk')
    expect(items2[1].leg_from_prev?.from_name).toBe(items2[0].place?.name)
    expect(items2[1].leg_from_prev?.polyline).toEqual([
      [items2[0].place?.lat, items2[0].place?.lon],
      [items2[1].place?.lat, items2[1].place?.lon],
    ])
    expect(items2[1].leg_from_prev?.degraded).toBe(true)
    expect(items2[1].transport).toBe(items2[1].leg_from_prev?.mode)
  }, 15000)

  it('非法 place_ids（空/超 6/重复/不存在/类型错误）返回 422 且不改动行程', async () => {
    const plan = await newPlan()
    const originalIds = idsOf(itemsOf(plan))
    const path = `/plans/${plan.id}/days/1`

    const invalidPayloads: unknown[] = [
      { place_ids: [] },
      { place_ids: ['a', 'b', 'c', 'd', 'e', 'f', 'g'] },
      { place_ids: [originalIds[0], originalIds[0]] },
      { place_ids: ['no-such-place'] },
      { place_ids: [123] },
      {},
    ]
    for (const payload of invalidPayloads) {
      await expect(call('PATCH', path, payload)).rejects.toMatchObject({
        status: 422,
        code: 'VALIDATION_FAILED',
      } satisfies Partial<MockError>)
    }

    const stored = await call<PlanDetail>('GET', `/plans/${plan.id}`)
    expect(idsOf(itemsOf(stored))).toEqual(originalIds)
  }, 15000)

  it('原型键 place_ids 返回 422，不得绕过校验写入函数对象', async () => {
    const plan = await newPlan()
    const originalIds = idsOf(itemsOf(plan))

    for (const key of ['constructor', 'toString', '__proto__', 'hasOwnProperty']) {
      await expect(
        call('PATCH', `/plans/${plan.id}/days/1`, { place_ids: [key] }),
      ).rejects.toMatchObject({ status: 422, code: 'VALIDATION_FAILED' })
    }

    const stored = await call<PlanDetail>('GET', `/plans/${plan.id}`)
    expect(idsOf(itemsOf(stored))).toEqual(originalIds)
    for (const item of itemsOf(stored)) {
      expect(item.place_missing).toBe(false)
      expect(typeof item.place).toBe('object')
      expect(item.place).not.toBeNull()
      expect(item.place?.id).toBeTruthy()
      expect(typeof item.place?.status).toBe('string')
    }
  }, 15000)

  it('非 READY 返回 409，日期或行程不存在返回 404，未登录返回 401', async () => {
    const plan = await newPlan()
    const path = `/plans/${plan.id}/days/1`

    await expect(
      call('PATCH', '/plans/missing-plan/days/1', { place_ids: ['p-yuelushuyuan'] }),
    ).rejects.toMatchObject({ status: 404, code: 'PLAN_NOT_FOUND' })

    await expect(
      call('PATCH', `/plans/${plan.id}/days/2`, { place_ids: ['p-yuelushuyuan'] }),
    ).rejects.toMatchObject({ status: 404, code: 'DAY_NOT_FOUND' })
    await expect(
      call('PATCH', `/plans/${plan.id}/days/abc`, { place_ids: ['p-yuelushuyuan'] }),
    ).rejects.toMatchObject({ status: 404, code: 'DAY_NOT_FOUND' })

    plan.state = 'GENERATING'
    await expect(
      call('PATCH', path, { place_ids: ['p-yuelushuyuan'] }),
    ).rejects.toMatchObject({ status: 409, code: 'PLAN_NOT_READY' })

    await expect(
      call('PATCH', path, { place_ids: ['p-yuelushuyuan'] }, null),
    ).rejects.toMatchObject({ status: 401, code: 'UNAUTHORIZED' })
  }, 15000)
})
