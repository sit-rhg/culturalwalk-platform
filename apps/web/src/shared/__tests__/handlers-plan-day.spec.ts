import { describe, expect, it } from 'vitest'

import type { Schemas } from '@/api/types'

import { handleMock, MockError } from '@/shared/mock/handlers'

type PlanDetail = Schemas['PlanDetail']
type PlanItem = NonNullable<NonNullable<NonNullable<PlanDetail['days_plan']>[number]['items']>[number]>

const TOKEN = 'mock-token:u-001'

function call<T>(method: string, path: string, body?: unknown, token: string | null = TOKEN): Promise<T> {
  return handleMock<T>(method, path, new URLSearchParams(), body, token)
}

async function newPlan(days = 1, pace: 'relaxed' | 'normal' | 'packed' = 'normal'): Promise<PlanDetail> {
  return call<PlanDetail>('POST', '/plans', {
    city: 'changsha',
    days,
    people: 2,
    budget_total: 60000,
    pace,
    transport: ['walk'],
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

describe('mock PATCH /plans/:plan_id/days/:day_index', () => {
  it('调序后 order=1..N、重算 leg_from_prev，费用不变且详情/分享读取最新顺序', async () => {
    const plan = await newPlan()
    const originalIds = idsOf(itemsOf(plan))
    expect(originalIds).toHaveLength(3)
    expect(plan.cost?.min_total).toBe(4000)
    expect(plan.cost?.max_total).toBe(9000)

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
    for (let i = 1; i < reorderedItems.length; i += 1) {
      const leg = reorderedItems[i].leg_from_prev
      expect(leg).toBeTruthy()
      expect(leg?.from_name).toBe(reorderedItems[i - 1].place?.name)
      expect(leg?.to_name).toBe(reorderedItems[i].place?.name)
      expect(['walk', 'metro', 'bus', 'taxi', 'bike']).toContain(leg?.mode)
      expect(leg?.distance_m).toBeGreaterThan(0)
      expect(leg?.duration_minutes).toBeGreaterThanOrEqual(1)
      expect(leg?.instruction).toContain(reorderedItems[i - 1].place?.name ?? '')
      expect(leg?.polyline).toHaveLength(2)
      expect(leg?.degraded).toBe(false)
    }
    expect(reordered.cost?.min_total).toBe(4000)
    expect(reordered.cost?.max_total).toBe(9000)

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
    expect(shrunk.cost?.min_total).toBe(4000)
    expect(shrunk.cost?.max_total).toBe(5000)

    const share = await call<{ share_token: string; share_path: string }>(
      'POST',
      `/plans/${plan.id}/share`,
    )
    const shared = await call<Schemas['SharedPlanDetail']>(
      'GET',
      `/plans/shared/${share.share_token}`,
    )
    expect(shared.days_plan?.[0]?.items?.map((item) => item.place?.id)).toEqual(keptIds)
    expect(shared.cost?.max_total).toBe(5000)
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
