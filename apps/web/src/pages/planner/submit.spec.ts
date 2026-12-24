import { describe, expect, it } from 'vitest'

import type { PlanInput } from '@/api/types'
import { defaultForm, toPlanInput } from '@/modules/planner-form/plan-form'

import {
  createPlanSubmitter,
  draftIdFromResponse,
  planFailureMessage,
  prepareRetryPlan,
} from './submit'

function payload(overrides: Partial<Parameters<typeof toPlanInput>[0]> = {}): PlanInput {
  return toPlanInput({ ...defaultForm(), ...overrides })
}

function keyGen(): () => string {
  let count = 0
  return () => 'key-' + ++count
}

describe('createPlanSubmitter', () => {
  it('连续两次点击只发一次请求，第二次点击被丢弃', async () => {
    const submitter = createPlanSubmitter(keyGen())
    const sent: PlanInput[] = []
    let release: () => void = () => {}
    const request = (input: PlanInput): Promise<void> =>
      new Promise((resolve) => {
        sent.push(input)
        release = resolve
      })

    /** 与页面里 startPlan 同构：先过守卫，再发请求，finally 放开守卫 */
    async function click(input: PlanInput): Promise<void> {
      const key = submitter.begin(input)
      if (!key) return
      try {
        await request(input)
      } finally {
        submitter.end()
      }
    }

    const first = click(payload())
    const second = click(payload())
    expect(sent).toHaveLength(1)

    release()
    await Promise.all([first, second])

    // 请求结束后再点一次才算新的提交
    const third = click(payload())
    expect(sent).toHaveLength(2)
    release()
    await third
  })

  it('同一次提交意图复用同一个幂等键，改了条件才换新键', () => {
    const submitter = createPlanSubmitter(keyGen())

    const first = submitter.begin(payload())
    submitter.end()
    const sameIntent = submitter.begin(payload())
    submitter.end()

    expect(first).toBe('key-1')
    expect(sameIntent).toBe(first)

    const changed = submitter.begin(payload({ days: 3 }))
    submitter.end()
    expect(changed).toBe('key-2')
  })

  it('收到终态调用 reset() 后，相同条件再次提交必须换发新幂等键（防重放 FAILED 死循环）', () => {
    const submitter = createPlanSubmitter(keyGen())

    const first = submitter.begin(payload())
    submitter.reset()
    submitter.end()

    const retryAfterTerminal = submitter.begin(payload())
    submitter.end()

    expect(first).toBe('key-1')
    expect(retryAfterTerminal).toBe('key-2')
  })

  it('显式 forceNewKey 重试时，即便条件未变也强制换发新幂等键', () => {
    const submitter = createPlanSubmitter(keyGen())

    const first = submitter.begin(payload())
    submitter.end()

    const forced = submitter.begin(payload(), { forceNewKey: true })
    submitter.end()

    expect(first).toBe('key-1')
    expect(forced).toBe('key-2')
  })
})

describe('prepareRetryPlan & planFailureMessage', () => {
  it('重试优先读取并校验当前表单最新条件，而不是沿用失败前的旧快照', () => {
    const updated = { ...defaultForm(), days: 3, themes: ['历史', '民俗'] }
    const prepared = prepareRetryPlan(updated)
    expect(prepared.ok).toBe(true)
    if (prepared.ok) {
      expect(prepared.payload.days).toBe(3)
      expect(prepared.payload.themes).toEqual(['历史', '民俗'])
    }

    const free = prepareRetryPlan({ ...defaultForm(), budgetYuan: 0 })
    expect(free.ok).toBe(true)
    if (free.ok) expect(free.payload.budget_total).toBe(0)

    const invalid = prepareRetryPlan({ ...defaultForm(), budgetYuan: -1 })
    expect(invalid).toEqual({ ok: false, error: '总预算不能小于 0' })
  })

  it('按错误码给出明确中文原因，避免用户看不懂为何失败', () => {
    expect(planFailureMessage('PLAN_EMPTY')).toContain('未找到匹配的已核验文化点位')
    expect(planFailureMessage('BUDGET_EXCEEDED')).toContain('预算不足')
    expect(planFailureMessage('UNKNOWN_ERR')).toBe('行程生成失败，请调整条件后重试')
    expect(planFailureMessage(null, '自定义兜底')).toBe('自定义兜底')
  })
})

describe('draftIdFromResponse', () => {
  it('按契约读取 to-draft 返回的 draft_id', () => {
    expect(draftIdFromResponse({ draft_id: 'draft-187' })).toBe('draft-187')
  })
})
