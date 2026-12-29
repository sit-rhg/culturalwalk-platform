import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest'

import type { Schemas } from '@/api/types'

type PlanDetail = Schemas['PlanDetail']

interface RecordedCall {
  method: string
  pathname: string
  options?: { demo?: boolean; idempotencyKey?: string | null }
}

const recorded = vi.hoisted((): RecordedCall[] => [])

vi.mock('@/shared/mock/handlers', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/mock/handlers')>()
  return {
    ...actual,
    handleMock: (
      method: string,
      pathname: string,
      query: URLSearchParams,
      body: unknown,
      token: string | null,
      options?: RecordedCall['options'],
    ) => {
      recorded.push({ method, pathname, options })
      return actual.handleMock(method, pathname, query, body, token, options)
    },
  }
})

const UUID = /^[0-9a-f-]{36}$/

const INPUT = {
  city: 'changsha',
  days: 1,
  people: 2,
  budget_total: 60000,
  pace: 'normal',
  transport: ['walk'],
}

let apiMod: typeof import('@/shared/api')

function day1Ids(plan: PlanDetail): string[] {
  return (plan.days_plan?.[0]?.items ?? []).map((item) => item.place?.id ?? '')
}

beforeAll(async () => {
  vi.stubEnv('VITE_USE_MOCK', 'true')
  vi.resetModules()
  apiMod = await import('@/shared/api')
})

afterEach(() => {
  recorded.length = 0
  apiMod.clearSessionTokens()
})

afterAll(() => {
  vi.unstubAllEnvs()
})

describe('mock 请求分支的 Idempotency-Key', () => {
  it('写请求自动生成并转发，显式 key 复用，只读与 idempotent:false 不带', async () => {
    apiMod.setToken('mock-token:u-001')
    const plan = await apiMod.api.post<PlanDetail>('/plans', INPUT)
    const postCall = recorded.find((call) => call.method === 'POST' && call.pathname === '/plans')
    expect(postCall?.options?.idempotencyKey).toMatch(UUID)

    recorded.length = 0
    await apiMod.api.get<PlanDetail>(`/plans/${plan.id}`)
    expect(recorded.find((call) => call.method === 'GET')?.options?.idempotencyKey).toBeNull()

    recorded.length = 0
    await apiMod.api.post<PlanDetail>('/plans', INPUT, { idempotencyKey: 'planner-intent' })
    expect(recorded.find((call) => call.method === 'POST')?.options?.idempotencyKey).toBe(
      'planner-intent',
    )

    const ids = day1Ids(plan)
    const path = `/plans/${plan.id}/days/1`
    const bodyA = { place_ids: [ids[1], ids[0], ids[2]] }
    const bodyB = { place_ids: [ids[2], ids[1], ids[0]] }

    recorded.length = 0
    const first = await apiMod.request<PlanDetail>(path, {
      method: 'PATCH',
      body: JSON.stringify(bodyA),
      idempotencyKey: 'intent-key-1',
    })
    const other = await apiMod.request<PlanDetail>(path, {
      method: 'PATCH',
      body: JSON.stringify(bodyB),
      idempotencyKey: 'intent-key-2',
    })
    const replay = await apiMod.request<PlanDetail>(path, {
      method: 'PATCH',
      body: JSON.stringify(bodyA),
      idempotencyKey: 'intent-key-1',
    })

    expect(recorded.filter((call) => call.method === 'PATCH').map((call) => call.options?.idempotencyKey)).toEqual([
      'intent-key-1',
      'intent-key-2',
      'intent-key-1',
    ])
    expect(replay).toEqual(first)
    expect(day1Ids(replay)).toEqual(bodyA.place_ids)
    expect(day1Ids(other)).toEqual(bodyB.place_ids)

    const current = await apiMod.api.get<PlanDetail>(`/plans/${plan.id}`)
    expect(day1Ids(current)).toEqual(bodyB.place_ids)

    recorded.length = 0
    await apiMod.request<PlanDetail>(path, {
      method: 'PATCH',
      body: JSON.stringify(bodyA),
      idempotent: false,
    })
    expect(recorded.find((call) => call.method === 'PATCH')?.options?.idempotencyKey).toBeNull()

    recorded.length = 0
    await apiMod.request<PlanDetail>(path, {
      method: 'PATCH',
      body: JSON.stringify(bodyB),
    })
    expect(recorded.find((call) => call.method === 'PATCH')?.options?.idempotencyKey).toMatch(UUID)

    recorded.length = 0
    await apiMod.api.post<PlanDetail>('/plans', INPUT)
    await apiMod.api.post<PlanDetail>('/plans', INPUT)
    const autoKeys = recorded
      .filter((call) => call.method === 'POST' && call.pathname === '/plans')
      .map((call) => call.options?.idempotencyKey)
    expect(autoKeys).toHaveLength(2)
    expect(autoKeys[0]).toMatch(UUID)
    expect(autoKeys[1]).toMatch(UUID)
    expect(autoKeys[0]).not.toBe(autoKeys[1])
  }, 30000)
})
