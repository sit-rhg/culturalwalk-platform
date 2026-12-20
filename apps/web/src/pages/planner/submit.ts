/**
 * 规划提交的「一次意图」守卫：双击、回车连按、网络超时重试都不要重复排行程。
 * 表单条件没变且上次请求尚未落到后端终态时复用同一个 Idempotency-Key；
 * 改了条件、上次已到终态（READY / FAILED）或显式点击重试时换发新键，
 * 避免后端幂等重放反复返回同一条已失败的历史行程导致死循环。
 */

import type { paths, PlanInput } from '@/api/types'
import {
  toPlanInput,
  validatePlanForm,
  type PlannerForm,
} from '@/modules/planner-form/plan-form'
import { safeUuid } from '@/shared/uuid'

export interface BeginPlanOptions {
  /** 显式重试时强制换发新的 Idempotency-Key */
  forceNewKey?: boolean
}

export interface PlanSubmitter {
  /** 开始一次提交；已有请求在飞时返回 null，调用方必须直接忽略这次点击 */
  begin(payload: PlanInput, options?: BeginPlanOptions): string | null
  /** 释放上次绑定的幂等键（收到后端 READY / FAILED 终态后调用） */
  reset(): void
  /** 请求结束（成功或失败都算），放开下一次提交 */
  end(): void
}

function randomKey(): string {
  return safeUuid()
}

export function createPlanSubmitter(newKey: () => string = randomKey): PlanSubmitter {
  let inFlight = false
  let lastSignature = ''
  let lastKey = ''

  function keyFor(payload: PlanInput, forceNewKey = false): string {
    const signature = JSON.stringify(payload)
    if (forceNewKey || !lastKey || signature !== lastSignature) {
      lastSignature = signature
      lastKey = newKey()
    }
    return lastKey
  }

  return {
    begin(payload: PlanInput, options?: BeginPlanOptions): string | null {
      if (inFlight) return null
      inFlight = true
      return keyFor(payload, options?.forceNewKey === true)
    },
    reset(): void {
      lastSignature = ''
      lastKey = ''
    },
    end(): void {
      inFlight = false
    },
  }
}

export function planFailureMessage(
  errorCode: string | null | undefined,
  fallback = '行程生成失败，请调整条件后重试',
): string {
  if (errorCode === 'PLAN_EMPTY') {
    return '当前主题或条件下未找到匹配的已核验文化点位，请放宽主题或调整条件后重试'
  }
  if (errorCode === 'BUDGET_EXCEEDED') {
    return '当前预算不足以覆盖行程费用，请适当调高预算或减少天数后重试'
  }
  return fallback
}

export type RetryPreparation =
  | { ok: true; payload: PlanInput }
  | { ok: false; error: string }

/** 重试时优先读取并校验当前最新表单值，避免忽略用户在失败后做出的条件调整 */
export function prepareRetryPlan(form: PlannerForm): RetryPreparation {
  const error = validatePlanForm(form)
  if (error) return { ok: false, error }
  return { ok: true, payload: toPlanInput(form) }
}

type ToDraftResponse = paths['/plans/{plan_id}/to-draft']['post']['responses']['201']['content']['application/json']

export function draftIdFromResponse(response: ToDraftResponse): string {
  return response.draft_id
}
