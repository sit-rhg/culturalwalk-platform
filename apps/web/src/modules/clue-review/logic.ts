/**
 * 文化线索核验的纯逻辑：筛选、分页竞态、输入约束与请求体构造。
 * 页面和单测共用，避免校验规则散在模板里。
 */
import type { PendingPlaceFact, PlaceFactModerationInput } from '@/api/adapters'

export type ClueStatus = 'pending' | 'verified' | 'rejected'
export type ApproveTarget = 'verified' | 'likely'

export interface ClueStatusOption {
  value: ClueStatus
  label: string
}

export const CLUE_STATUS_OPTIONS: readonly ClueStatusOption[] = [
  { value: 'pending', label: '待核验 (pending)' },
  { value: 'verified', label: '已通过 (verified)' },
  { value: 'rejected', label: '已驳回 (rejected)' },
]

export const SEARCH_DEBOUNCE_MS = 200
export const MAX_QUERY_LENGTH = 80
export const MIN_REJECT_REASON_LENGTH = 5
export const MAX_REJECT_REASON_LENGTH = 200
export const MAX_VERIFY_NOTE_LENGTH = 200
export const NO_SOURCE_VERIFIED_HINT = '无权威出处链接仅可设为较可信（likely）'

export function statusLabel(status: ClueStatus): string {
  if (status === 'pending') return '待核验'
  if (status === 'verified') return '已通过'
  return '已驳回'
}

export function emptyTitle(status: ClueStatus): string {
  if (status === 'pending') return '暂无待核验线索'
  if (status === 'verified') return '暂无已通过线索'
  return '暂无已驳回线索'
}

export function clueCountText(count: number): string {
  return `已加载 ${count} 条`
}

/** 输入框计数按用户实际输入截断，不悄悄删空格。 */
export function limitQueryInput(value: string): string {
  return value.slice(0, MAX_QUERY_LENGTH)
}

/** 真正发请求前再去掉首尾空白，并保证不超过契约上限。 */
export function searchQuery(value: string): string {
  return value.trim().slice(0, MAX_QUERY_LENGTH)
}

export interface RequestGuard {
  next(): number
  isCurrent(sequence: number): boolean
}

/** 只认最后一次请求的序号，防止慢响应覆盖新筛选结果。 */
export function createRequestGuard(): RequestGuard {
  let current = 0
  return {
    next() {
      current += 1
      return current
    },
    isCurrent(sequence: number) {
      return sequence === current
    },
  }
}

export function hasSource(fact: PendingPlaceFact): boolean {
  return fact.source != null
}

export function defaultApproveTarget(fact: PendingPlaceFact): ApproveTarget {
  return hasSource(fact) ? 'verified' : 'likely'
}

export function isApproveTargetDisabled(fact: PendingPlaceFact, target: ApproveTarget): boolean {
  return target === 'verified' && !hasSource(fact)
}

/** 只把 http(s) 地址做成外链，避免把 javascript: 之类的字段直接放进 href。 */
export function sourceHref(source: PendingPlaceFact['source']): string {
  const url = source?.url?.trim() ?? ''
  return /^https?:\/\//i.test(url) ? url : ''
}

export function sourceLinkLabel(source: PendingPlaceFact['source']): string {
  return source?.title?.trim() || source?.url?.trim() || '未命名来源'
}

export function verifyNoteError(note: string): string {
  if (note.trim().length > MAX_VERIFY_NOTE_LENGTH) {
    return `核验说明不能超过 ${MAX_VERIFY_NOTE_LENGTH} 个字`
  }
  return ''
}

export function rejectReasonError(reason: string): string {
  const length = reason.trim().length
  if (length < MIN_REJECT_REASON_LENGTH) {
    return `驳回理由至少需要 ${MIN_REJECT_REASON_LENGTH} 个字`
  }
  if (length > MAX_REJECT_REASON_LENGTH) {
    return `驳回理由不能超过 ${MAX_REJECT_REASON_LENGTH} 个字`
  }
  return ''
}

export function buildApproveInput(target: ApproveTarget, note: string): PlaceFactModerationInput {
  const trimmed = note.trim()
  return trimmed
    ? { action: 'approve', target_confidence: target, verify_note: trimmed }
    : { action: 'approve', target_confidence: target }
}

export function buildRejectInput(reason: string): PlaceFactModerationInput {
  return {
    action: 'reject',
    // 生成类型要求该字段必填；OpenAPI 默认 verified，后端驳回分支会忽略它。
    target_confidence: 'verified',
    reject_reason: reason.trim(),
  }
}

export function removeClue(items: readonly PendingPlaceFact[], factId: string): PendingPlaceFact[] {
  return items.filter((item) => item.fact_id !== factId)
}
