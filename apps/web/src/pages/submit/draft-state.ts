/**
 * FE-06 的纯逻辑：状态映射、退回理由挑选、成本文案。
 * 抽成纯函数是为了能直接用 vitest 测，不用起 DOM。
 */

import type { Schemas } from '@/api/types'
import { sanitizeCoverUrl } from '@/modules/route-cover/cover'
import { moneyRange } from '@/shared/format'

export type DraftState = Schemas['RouteDraft']['state']
export type Draft = Schemas['RouteDraft']
export type Notification = Schemas['Notification']

/** 不同状态给不同底色，光靠文案区分太弱。 */
const STATE_TONE: Record<DraftState, string> = {
  EDITING: 'state-editing',
  SUBMITTED_LOCKED: 'state-reviewing',
  APPROVED_LOCKED: 'state-approved',
  ARCHIVED: 'state-archived',
}

/**
 * B-05 合入后草稿才会返回 cover_url。契约类型尚未声明该字段，这里只做可选运行时读取：
 * 字段到位后卡片自动显示缩略封面，无合法地址返回 null，不占位也不拉高卡片。
 */
export function draftCoverUrl(draft: Draft): string | null {
  if (!('cover_url' in draft)) return null
  const raw = draft.cover_url
  return typeof raw === 'string' ? sanitizeCoverUrl(raw) : null
}

export function stateTone(state: DraftState): string {
  return STATE_TONE[state]
}

/** 只有 EDITING 的草稿能提交；锁定态只展示不可点。 */
export function canSubmit(state: DraftState): boolean {
  return state === 'EDITING'
}

/** 审核中的草稿可以撤回，撤回后回到可编辑。 */
export function canWithdraw(state: DraftState): boolean {
  return state === 'SUBMITTED_LOCKED'
}

export function submitButtonLabel(state: DraftState): string {
  switch (state) {
    case 'EDITING':
      return '提交审核'
    case 'SUBMITTED_LOCKED':
      return '审核中'
    case 'APPROVED_LOCKED':
      return '已通过'
    default:
      return '已归档'
  }
}

/** 提交成功后就地改状态，不必等列表回来才变「审核中」。 */
export function markSubmitted(items: readonly Draft[], id: string): Draft[] {
  return items.map((item) => (item.id === id ? { ...item, state: 'SUBMITTED_LOCKED' } : item))
}

/** 撤回同样就地改状态，后端返回的草稿是 EDITING。 */
export function markWithdrawn(items: readonly Draft[], id: string): Draft[] {
  return items.map((item) => (item.id === id ? { ...item, state: 'EDITING' } : item))
}

/** 成本以「分」存，展示才换成元；缺价节点数单独说明，全待核价不假装 ¥0。 */
export function draftCostLabel(cost: Schemas['CostSummary'] | null | undefined): string {
  if (!cost) return '费用待核实'
  const unknown = cost.unknown_count ?? 0
  if (unknown > 0 && !cost.min_total && !cost.max_total) {
    return `费用待核实（${unknown} 个节点待核价）`
  }
  const range = moneyRange(cost.min_total, cost.max_total)
  return unknown > 0 ? `${range}（${unknown} 个节点待核价）` : range
}

export function nodeCountLabel(nodes: readonly unknown[] | null | undefined): string {
  const count = nodes ? nodes.length : 0
  return count > 0 ? `${count} 个节点` : '还没有节点'
}

export interface ReviewNotice {
  notificationId: string | null
  reason: string
  draftTitle: string | null
  isRejected: boolean
  unread: boolean
}

function sortedReviewHits(items: readonly Notification[]): Notification[] {
  return items
    .filter((item) => item.type === 'review_request_changes' || item.type === 'review_rejected')
    .filter((item) => typeof item.payload?.reason === 'string' && item.payload.reason.trim().length > 0)
    .slice()
    .sort((a, b) => {
      const aUnread = a.read_at ? 1 : 0
      const bUnread = b.read_at ? 1 : 0
      if (aUnread !== bUnread) return aUnread - bUnread
      return (b.created_at ?? '').localeCompare(a.created_at ?? '')
    })
}

/** 退回/拒绝理由同时识别 review_request_changes 与 review_rejected，优先未读且取最新一条。 */
export function latestReviewReason(items: readonly Notification[]): string | null {
  const reason = sortedReviewHits(items)[0]?.payload?.reason
  if (typeof reason !== 'string') return null
  const trimmed = reason.trim()
  return trimmed ? trimmed : null
}

/**
 * 供投稿页横幅展示的结构化退回/拒绝提醒：
 * - 仅展示最新一条未读退回/拒绝通知，区分「已拒绝」与「已退回」，并优先读取后端下发的 payload.title；
 * - 已读历史通知不再常驻顶部横幅（完整记录仍保留在个人中心通知列表），避免在新建无关 EDITING 草稿时
 *   跨草稿串显，且配合点击「知道了」调用 POST /notifications/{id}/read 后切页再进不再重现。
 */
export function latestReviewNotice(
  items: readonly Notification[],
  drafts?: readonly Draft[],
): ReviewNotice | null {
  const hit = sortedReviewHits(items).find((item) => !item.read_at)
  if (!hit) return null
  const rawReason = hit.payload?.reason
  if (typeof rawReason !== 'string' || !rawReason.trim()) return null

  const payloadTitle = typeof hit.payload?.title === 'string' ? hit.payload.title.trim() : ''
  const payloadRouteId = typeof hit.payload?.route_id === 'string' ? hit.payload.route_id : ''
  const payloadDraftId = typeof hit.payload?.draft_id === 'string' ? hit.payload.draft_id : ''
  const matchedDraft =
    !payloadTitle && drafts
      ? drafts.find(
          (draft) =>
            (payloadDraftId && draft.id === payloadDraftId) ||
            (payloadRouteId && draft.route_id === payloadRouteId),
        )
      : undefined
  const draftTitle = payloadTitle || matchedDraft?.title?.trim() || null

  return {
    notificationId: typeof hit.id === 'string' && hit.id ? hit.id : null,
    reason: rawReason.trim(),
    draftTitle,
    isRejected: hit.type === 'review_rejected',
    unread: true,
  }
}

/** 用后端已读结果替换本地通知列表中的对应项，不原地修改原数组。 */
export function replaceNotification(
  items: readonly Notification[],
  updated: Notification,
): Notification[] {
  if (!updated.id) return items.slice()
  return items.map((entry) => (entry.id === updated.id ? updated : entry))
}
