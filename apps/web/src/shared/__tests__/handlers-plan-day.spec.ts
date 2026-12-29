import { describe, expect, it } from 'vitest'

import type { Schemas } from '@/api/types'

import { handleMock, MockError } from '@/shared/mock/handlers'

type PlanDetail = Schemas['PlanDetail']
type PlanInput = Schemas['PlanInput']
type PlanItem = NonNullable<NonNullable<NonNullable<PlanDetail['days_plan']>[number]['items']>[number]>

const TOKEN = 'mock-token:u-001'

function call<T>(
  method: string,
  path: string,
  body?: unknown,
  token: string | null = TOKEN,
  options: { demo?: boolean; idempotencyKey?: string | null } = {},
): Promise<T> {
  const [pathname, search] = path.split('?')
  return handleMock<T>(
    method,
    pathname,
    new URLSearchParams(search ?? ''),
    body,
    token,
    options,
  )
}

async function newPlan(
  days = 1,
  pace: 'relaxed' | 'normal' | 'packed' = 'normal',
  extra: Partial<PlanInput> = {},
  token: string | null = TOKEN,
): Promise<PlanDetail> {
  return call<PlanDetail>(
    'POST',
    '/plans',
    {
      city: 'changsha',
      days,
      people: 2,
      budget_total: 60000,
      pace,
      transport: ['walk'],
      ...extra,
    },
    token,
  )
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
      expect(leg?.degraded).toBe(false)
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
    expect(firstLeg?.degraded).toBe(false)
    expect(items1[0].transport).toBe('metro')
    expect(items1[1].leg_from_prev?.from_name).toBe(items1[0].place?.name)
    expect(items1[1].leg_from_prev?.degraded).toBe(false)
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
    expect(items2[1].leg_from_prev?.degraded).toBe(false)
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

  it('默认行程与分享响应为正常样例，mock_degraded=1 时整体降级并在分享中透传', async () => {
    const input = {
      city: 'changsha',
      days: 2,
      people: 2,
      budget_total: 60000,
      pace: 'normal',
      transport: ['walk'],
    }
    const normal = await call<PlanDetail>('POST', '/plans', input)
    expect(normal.degraded).toBe(false)
    expect(normal.degraded_reason ?? null).toBeNull()
    expect((normal.steps ?? []).every((step) => step.degraded !== true)).toBe(true)

    const normalLegs = (normal.days_plan ?? []).flatMap((day) =>
      (day.items ?? []).slice(1).map((item) => item.leg_from_prev),
    )
    expect(normalLegs.length).toBeGreaterThan(0)
    expect(normalLegs.every((leg) => leg?.degraded === false)).toBe(true)

    const normalShare = await call<{ share_token: string }>(
      'POST',
      `/plans/${normal.id}/share`,
    )
    const normalShared = await call<Schemas['SharedPlanDetail']>(
      'GET',
      `/plans/shared/${normalShare.share_token}`,
    )
    expect(normalShared.degraded).toBe(false)
    expect(normalShared.degraded_reason ?? null).toBeNull()
    expect('steps' in normalShared).toBe(false)
    const sharedNormalLegs = (normalShared.days_plan ?? []).flatMap((day) =>
      (day.items ?? []).slice(1).map((item) => item.leg_from_prev),
    )
    expect(sharedNormalLegs.length).toBeGreaterThan(0)
    expect(sharedNormalLegs.every((leg) => leg?.degraded === false)).toBe(true)

    const degraded = await call<PlanDetail>('POST', '/plans?mock_degraded=1', input)
    expect(degraded.degraded).toBe(true)
    expect(degraded.degraded_reason).toBe('map_estimated')
    expect(degraded.steps?.find((step) => step.agent === 'planner')?.degraded).toBe(true)

    const degradedLegs = (degraded.days_plan ?? []).flatMap((day) =>
      (day.items ?? []).slice(1).map((item) => item.leg_from_prev),
    )
    expect(degradedLegs.length).toBeGreaterThan(0)
    expect(degradedLegs.every((leg) => leg?.degraded === true)).toBe(true)

    const degradedOrder = idsOf(itemsOf(degraded, 1))
    const degradedPatched = await call<PlanDetail>(
      'PATCH',
      `/plans/${degraded.id}/days/1`,
      { place_ids: [degradedOrder[1], degradedOrder[0], degradedOrder[2]] },
    )
    expect(
      degradedPatched.days_plan?.[0]?.items
        ?.slice(1)
        .every((item) => item.leg_from_prev?.degraded === true),
    ).toBe(true)

    const degradedShare = await call<{ share_token: string }>(
      'POST',
      `/plans/${degraded.id}/share`,
    )
    const degradedShared = await call<Schemas['SharedPlanDetail']>(
      'GET',
      `/plans/shared/${degradedShare.share_token}`,
    )
    expect(degradedShared.degraded).toBe(true)
    expect(degradedShared.degraded_reason).toBe('map_estimated')
    expect('steps' in degradedShared).toBe(false)
    const sharedDegradedLegs = (degradedShared.days_plan ?? []).flatMap((day) =>
      (day.items ?? []).slice(1).map((item) => item.leg_from_prev),
    )
    expect(sharedDegradedLegs.length).toBeGreaterThan(0)
    expect(sharedDegradedLegs.every((leg) => leg?.degraded === true)).toBe(true)
  }, 30000)

  it('Idempotency-Key 同键同 payload 返回首次成功快照，同键异 payload 409，不同键或无键正常执行', async () => {
    const plan = await newPlan()
    const original = idsOf(itemsOf(plan))
    const path = `/plans/${plan.id}/days/1`
    const bodyA = { place_ids: [original[1], original[0], original[2]] }
    const bodyB = { place_ids: [original[2], original[1], original[0]] }

    const first = await call<PlanDetail>('PATCH', path, bodyA, TOKEN, {
      idempotencyKey: 'day-key-1',
    })
    expect(idsOf(itemsOf(first))).toEqual(bodyA.place_ids)

    const other = await call<PlanDetail>('PATCH', path, bodyB, TOKEN, {
      idempotencyKey: 'day-key-2',
    })
    expect(idsOf(itemsOf(other))).toEqual(bodyB.place_ids)

    const replay = await call<PlanDetail>('PATCH', path, bodyA, TOKEN, {
      idempotencyKey: 'day-key-1',
    })
    expect(replay).toEqual(first)

    const current = await call<PlanDetail>('GET', `/plans/${plan.id}`)
    expect(idsOf(itemsOf(current))).toEqual(bodyB.place_ids)

    // 调用方改返回值不能污染缓存快照
    const mutable = replay.days_plan?.[0]?.items
    expect(mutable?.length).toBe(3)
    mutable?.reverse()
    if (replay.cost) replay.cost.min_total = 999999
    const replayAgain = await call<PlanDetail>('PATCH', path, bodyA, TOKEN, {
      idempotencyKey: 'day-key-1',
    })
    expect(replayAgain).toEqual(first)

    // 契约 additionalProperties:false：额外字段是非法请求，即使幂等键已占用也返回 422
    const extraField = await call(
      'PATCH',
      path,
      { ...bodyA, ignored: 'ignored' },
      TOKEN,
      { idempotencyKey: 'day-key-1' },
    ).catch((error: unknown) => error)
    expect(extraField).toBeInstanceOf(MockError)
    expect(extraField).toMatchObject({
      status: 422,
      code: 'VALIDATION_FAILED',
    } satisfies Partial<MockError>)

    // 同一幂等键用于不同顺序（数组顺序不同即不同请求）返回 409
    const reorderedPayload = {
      place_ids: [bodyA.place_ids[0], bodyA.place_ids[2], bodyA.place_ids[1]],
    }
    const conflict = await call('PATCH', path, reorderedPayload, TOKEN, {
      idempotencyKey: 'day-key-1',
    }).catch((error: unknown) => error)
    expect(conflict).toBeInstanceOf(MockError)
    expect(conflict).toMatchObject({
      status: 409,
      code: 'IDEMPOTENCY_KEY_REUSED',
    } satisfies Partial<MockError>)
    expect((conflict as MockError).message).toMatch(/幂等键/)
    const afterConflict = await call<PlanDetail>('GET', `/plans/${plan.id}`)
    expect(idsOf(itemsOf(afterConflict))).toEqual(bodyB.place_ids)

    // 不同键正常执行
    const freshKey = await call<PlanDetail>('PATCH', path, bodyA, TOKEN, {
      idempotencyKey: 'day-key-3',
    })
    expect(idsOf(itemsOf(freshKey))).toEqual(bodyA.place_ids)

    // 无键保持现有行为：每次都是新请求
    const noKeyA = await call<PlanDetail>('PATCH', path, bodyB)
    expect(idsOf(itemsOf(noKeyA))).toEqual(bodyB.place_ids)
    const noKeyB = await call<PlanDetail>('PATCH', path, bodyA)
    expect(idsOf(itemsOf(noKeyB))).toEqual(bodyA.place_ids)
  }, 30000)

  it('Idempotency-Key 错误不缓存，同用户跨天/跨计划复用同键 409，跨用户同键互不影响', async () => {
    const planA = await newPlan(2)
    const day1 = idsOf(itemsOf(planA, 1))
    const day2 = idsOf(itemsOf(planA, 2))
    const path1 = `/plans/${planA.id}/days/1`
    const path2 = `/plans/${planA.id}/days/2`

    // 失败不缓存：同一键失败后可重新成功
    await expect(
      call('PATCH', path1, { place_ids: ['no-such-place'] }, TOKEN, {
        idempotencyKey: 'retry-key',
      }),
    ).rejects.toMatchObject({ status: 422, code: 'VALIDATION_FAILED' } satisfies Partial<MockError>)
    const retried = await call<PlanDetail>(
      'PATCH',
      path1,
      { place_ids: [day1[1], day1[0], day1[2]] },
      TOKEN,
      { idempotencyKey: 'retry-key' },
    )
    expect(idsOf(itemsOf(retried, 1))).toEqual([day1[1], day1[0], day1[2]])

    // 同用户同键跨天复用必须 409，且第二天保持原顺序
    const day1Body = { place_ids: [day1[2], day1[1], day1[0]] }
    const day1Patched = await call<PlanDetail>('PATCH', path1, day1Body, TOKEN, {
      idempotencyKey: 'scope-key',
    })
    expect(idsOf(itemsOf(day1Patched, 1))).toEqual(day1Body.place_ids)

    const day2Body = { place_ids: [day2[1], day2[0], day2[2]] }
    const day2Conflict = await call('PATCH', path2, day2Body, TOKEN, {
      idempotencyKey: 'scope-key',
    }).catch((error: unknown) => error)
    expect(day2Conflict).toBeInstanceOf(MockError)
    expect(day2Conflict).toMatchObject({
      status: 409,
      code: 'IDEMPOTENCY_KEY_REUSED',
    } satisfies Partial<MockError>)
    const afterDay2Conflict = await call<PlanDetail>('GET', `/plans/${planA.id}`)
    expect(idsOf(itemsOf(afterDay2Conflict, 1))).toEqual(day1Body.place_ids)
    expect(idsOf(itemsOf(afterDay2Conflict, 2))).toEqual(day2)

    // 同用户同键跨计划复用必须 409，且新计划不被改写
    const planB = await newPlan()
    const planBIds = idsOf(itemsOf(planB))
    const planBBody = { place_ids: [planBIds[1], planBIds[0], planBIds[2]] }
    const planBConflict = await call(
      'PATCH',
      `/plans/${planB.id}/days/1`,
      planBBody,
      TOKEN,
      { idempotencyKey: 'scope-key' },
    ).catch((error: unknown) => error)
    expect(planBConflict).toBeInstanceOf(MockError)
    expect(planBConflict).toMatchObject({
      status: 409,
      code: 'IDEMPOTENCY_KEY_REUSED',
    } satisfies Partial<MockError>)
    const planBAfter = await call<PlanDetail>('GET', `/plans/${planB.id}`)
    expect(idsOf(itemsOf(planBAfter, 1))).toEqual(planBIds)

    // 同键跨用户不串：u-002 用自己的行程复用同一键，不能回放 u-001 的快照
    const planC = await newPlan()
    const planCIds = idsOf(itemsOf(planC))
    const planCBody = { place_ids: [planCIds[1], planCIds[0], planCIds[2]] }
    const user1First = await call<PlanDetail>(
      'PATCH',
      `/plans/${planC.id}/days/1`,
      planCBody,
      TOKEN,
      { idempotencyKey: 'user-scope-key' },
    )
    expect(user1First.share_token ?? null).toBeNull()
    const share = await call<{ share_token: string }>('POST', `/plans/${planC.id}/share`)
    expect(share.share_token).toBeTruthy()

    const USER2 = 'mock-token:u-002'
    const planD = await newPlan(1, 'normal', {}, USER2)
    expect(planD.id).not.toBe(planC.id)
    const planDIds = idsOf(itemsOf(planD))
    const planDBody = { place_ids: [planDIds[2], planDIds[1], planDIds[0]] }
    const user2 = await call<PlanDetail>(
      'PATCH',
      `/plans/${planD.id}/days/1`,
      planDBody,
      USER2,
      { idempotencyKey: 'user-scope-key' },
    )
    expect(user2.id).toBe(planD.id)
    expect(user2.share_token ?? null).toBeNull()
    expect(idsOf(itemsOf(user2, 1))).toEqual(planDBody.place_ids)

    const user1List = await call<{ items: PlanDetail[] }>('GET', '/plans')
    const user2List = await call<{ items: PlanDetail[] }>('GET', '/plans', undefined, USER2)
    expect(user1List.items.map((item) => item.id)).toContain(planC.id)
    expect(user1List.items.map((item) => item.id)).not.toContain(planD.id)
    expect(user2List.items.map((item) => item.id)).toContain(planD.id)
    expect(user2List.items.map((item) => item.id)).not.toContain(planC.id)
  }, 30000)

  it('行程归属校验：GET/PATCH/share/to-draft 非 owner 403，DELETE 非 owner 与不存在统一 404，未登录 401', async () => {
    const plan = await newPlan()
    const ids = idsOf(itemsOf(plan))
    const path = `/plans/${plan.id}`
    const other = 'mock-token:u-002'
    const body = { place_ids: [ids[1], ids[0], ids[2]] }

    await expect(call('GET', path, undefined, other)).rejects.toMatchObject({
      status: 403,
      code: 'FORBIDDEN',
    } satisfies Partial<MockError>)
    await expect(
      call('PATCH', `${path}/days/1`, body, other, { idempotencyKey: 'other-user-key' }),
    ).rejects.toMatchObject({ status: 403, code: 'FORBIDDEN' } satisfies Partial<MockError>)
    await expect(call('POST', `${path}/share`, undefined, other)).rejects.toMatchObject({
      status: 403,
      code: 'FORBIDDEN',
    } satisfies Partial<MockError>)
    await expect(call('POST', `${path}/to-draft`, undefined, other)).rejects.toMatchObject({
      status: 403,
      code: 'FORBIDDEN',
    } satisfies Partial<MockError>)
    await expect(call('DELETE', path, undefined, other)).rejects.toMatchObject({
      status: 404,
      code: 'PLAN_NOT_FOUND',
    } satisfies Partial<MockError>)

    for (const [method, target] of [
      ['GET', path],
      ['POST', `${path}/share`],
      ['POST', `${path}/to-draft`],
      ['DELETE', path],
    ] as const) {
      await expect(call(method, target, undefined, null)).rejects.toMatchObject({
        status: 401,
        code: 'UNAUTHORIZED',
      } satisfies Partial<MockError>)
    }

    const missingPath = '/plans/plan-missing-u04'
    for (const [method, target] of [
      ['POST', `${missingPath}/share`],
      ['POST', `${missingPath}/to-draft`],
      ['DELETE', missingPath],
    ] as const) {
      await expect(call(method, target)).rejects.toMatchObject({
        status: 404,
        code: 'PLAN_NOT_FOUND',
      } satisfies Partial<MockError>)
    }

    const still = await call<PlanDetail>('GET', path)
    expect(idsOf(itemsOf(still))).toEqual(ids)
  }, 30000)

  it('PATCH 形状校验拒绝额外字段、空数组、非数组、重复项与缺失字段，且已占用键不被污染', async () => {
    const plan = await newPlan()
    const ids = idsOf(itemsOf(plan))
    const path = `/plans/${plan.id}/days/1`
    const bodyA = { place_ids: [ids[1], ids[0], ids[2]] }
    const bodyB = { place_ids: [ids[2], ids[1], ids[0]] }
    const key = 'shape-key-1'

    const first = await call<PlanDetail>('PATCH', path, bodyA, TOKEN, { idempotencyKey: key })
    expect(idsOf(itemsOf(first))).toEqual(bodyA.place_ids)
    await call<PlanDetail>('PATCH', path, bodyB, TOKEN, { idempotencyKey: 'shape-key-2' })

    const invalidBodies: unknown[] = [
      { ...bodyA, ignored: 'ignored' },
      { place_ids: [] },
      { place_ids: 'not-an-array' },
      { place_ids: [bodyA.place_ids[0], bodyA.place_ids[0]] },
      {},
    ]
    for (const invalid of invalidBodies) {
      const error = await call('PATCH', path, invalid, TOKEN, { idempotencyKey: key }).catch(
        (reason: unknown) => reason,
      )
      expect(error).toBeInstanceOf(MockError)
      expect(error).toMatchObject({
        status: 422,
        code: 'VALIDATION_FAILED',
      } satisfies Partial<MockError>)
    }

    const current = await call<PlanDetail>('GET', `/plans/${plan.id}`)
    expect(idsOf(itemsOf(current))).toEqual(bodyB.place_ids)
    const replay = await call<PlanDetail>('PATCH', path, bodyA, TOKEN, { idempotencyKey: key })
    expect(replay).toEqual(first)
  }, 30000)

  it('Idempotency-Key 按 trim 后同键重放，长度按 Unicode 码点校验（含 emoji 边界），显式空白/短键/超长键 422，仅未传 key 放行', async () => {
    const plan = await newPlan()
    const ids = idsOf(itemsOf(plan))
    const path = `/plans/${plan.id}/days/1`
    const bodyA = { place_ids: [ids[1], ids[0], ids[2]] }
    const bodyB = { place_ids: [ids[2], ids[1], ids[0]] }

    const first = await call<PlanDetail>('PATCH', path, bodyA, TOKEN, {
      idempotencyKey: '  trim-key-1  ',
    })
    expect(idsOf(itemsOf(first))).toEqual(bodyA.place_ids)
    await call<PlanDetail>('PATCH', path, bodyB, TOKEN, { idempotencyKey: 'trim-key-2' })
    const replay = await call<PlanDetail>('PATCH', path, bodyA, TOKEN, {
      idempotencyKey: 'trim-key-1',
    })
    expect(replay).toEqual(first)
    const current = await call<PlanDetail>('GET', `/plans/${plan.id}`)
    expect(idsOf(itemsOf(current))).toEqual(bodyB.place_ids)

    for (const badKey of ['short', 'x'.repeat(65)]) {
      const error = await call('PATCH', path, bodyA, TOKEN, { idempotencyKey: badKey }).catch(
        (reason: unknown) => reason,
      )
      expect(error).toBeInstanceOf(MockError)
      expect(error).toMatchObject({
        status: 422,
        code: 'VALIDATION_FAILED',
      } satisfies Partial<MockError>)
      expect((error as MockError).message).toContain('8-64')
    }
    const afterBadKeys = await call<PlanDetail>('GET', `/plans/${plan.id}`)
    expect(idsOf(itemsOf(afterBadKeys))).toEqual(bodyB.place_ids)

    for (const blankKey of ['', '   ']) {
      const error = await call('PATCH', path, bodyA, TOKEN, { idempotencyKey: blankKey }).catch(
        (reason: unknown) => reason,
      )
      expect(error).toBeInstanceOf(MockError)
      expect(error).toMatchObject({
        status: 422,
        code: 'VALIDATION_FAILED',
      } satisfies Partial<MockError>)
      expect((error as MockError).message).toContain('8-64')
    }
    const afterBlankKeys = await call<PlanDetail>('GET', `/plans/${plan.id}`)
    expect(idsOf(itemsOf(afterBlankKeys))).toEqual(bodyB.place_ids)

    const omittedKey = await call<PlanDetail>('PATCH', path, bodyA, TOKEN)
    expect(idsOf(itemsOf(omittedKey))).toEqual(bodyA.place_ids)
    const nullKey = await call<PlanDetail>('PATCH', path, bodyB, TOKEN, {
      idempotencyKey: null,
    })
    expect(idsOf(itemsOf(nullKey))).toEqual(bodyB.place_ids)

    const emojiPayloads = [
      { key: '😀'.repeat(33), body: bodyB },
      { key: '😀'.repeat(64), body: bodyA },
    ]
    for (const { key: emojiKey, body: payload } of emojiPayloads) {
      expect(emojiKey.length).toBeGreaterThan(64)
      const response = await call<PlanDetail>('PATCH', path, payload, TOKEN, {
        idempotencyKey: emojiKey,
      })
      expect(idsOf(itemsOf(response))).toEqual(payload.place_ids)
    }
    const beforeBadEmoji = await call<PlanDetail>('GET', `/plans/${plan.id}`)
    for (const badEmojiKey of ['😀'.repeat(7), '😀'.repeat(65)]) {
      const error = await call('PATCH', path, bodyB, TOKEN, { idempotencyKey: badEmojiKey }).catch(
        (reason: unknown) => reason,
      )
      expect(error).toBeInstanceOf(MockError)
      expect(error).toMatchObject({
        status: 422,
        code: 'VALIDATION_FAILED',
      } satisfies Partial<MockError>)
    }
    const afterBadEmoji = await call<PlanDetail>('GET', `/plans/${plan.id}`)
    expect(idsOf(itemsOf(afterBadEmoji))).toEqual(idsOf(itemsOf(beforeBadEmoji)))
  }, 30000)
})
