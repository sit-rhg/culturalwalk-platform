import { describe, expect, it, vi } from 'vitest'

import { MockError, handleMock } from './handlers'

interface MockPlan {
  id: string
  people: number
  budget_total: number
  preference_text: string | null
}

type Settled<T> = { ok: true; value: T } | { ok: false; error: unknown }

async function settle<T>(promise: Promise<T>): Promise<Settled<T>> {
  const outcome = promise.then(
    (value) => ({ ok: true as const, value }),
    (error: unknown) => ({ ok: false as const, error }),
  )
  await vi.runAllTimersAsync()
  return outcome
}

function postPlan(body: Record<string, unknown>): Promise<MockPlan> {
  return handleMock<MockPlan>('POST', '/plans', new URLSearchParams(), body, null, { demo: true })
}

describe('mock POST /plans 校验', () => {
  it('对齐后端拒绝 13 人与超过 200 字的偏好，并保留合法 preference_text', async () => {
    vi.useFakeTimers()
    try {
      const tooMany = await settle(
        postPlan({ city: 'changsha', days: 1, people: 13, budget_total: 0 }),
      )
      expect(tooMany.ok).toBe(false)
      if (tooMany.ok) throw new Error('13 人应被拒绝')
      expect(tooMany.error).toBeInstanceOf(MockError)
      expect(tooMany.error).toMatchObject({ status: 422, code: 'VALIDATION_FAILED' })
      expect((tooMany.error as Error).message).toContain('1-12')

      const tooLong = await settle(
        postPlan({
          city: 'changsha',
          days: 1,
          people: 2,
          budget_total: 0,
          preference_text: '文'.repeat(201),
        }),
      )
      expect(tooLong.ok).toBe(false)
      if (tooLong.ok) throw new Error('超长偏好应被拒绝')
      expect(tooLong.error).toBeInstanceOf(MockError)
      expect(tooLong.error).toMatchObject({ status: 422, code: 'VALIDATION_FAILED' })
      expect((tooLong.error as Error).message).toContain('200')

      const created = await settle(
        postPlan({
          city: 'changsha',
          days: 1,
          people: 12,
          budget_total: 0,
          preference_text: '免费逛，避开商业街',
        }),
      )
      if (!created.ok) throw created.error
      expect(created.value).toMatchObject({
        people: 12,
        budget_total: 0,
        preference_text: '免费逛，避开商业街',
      })
    } finally {
      vi.useRealTimers()
    }
  })
})
