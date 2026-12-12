/**
 * 草稿编辑的纯逻辑。放在组件外面是为了能直接跑单测，也避免模板里塞业务判断。
 * 金额单位约定：接口用「分」，输入框用「元」，这里负责两边换算。
 */

import type { Schemas } from '@/api/types'

import { moneyRange } from '@/shared/format'

/** 交通方式，与契约 RouteNodeInput.transport 的枚举一致 */
export type Transport = NonNullable<Schemas['RouteNodeInput']['transport']>

export const TRANSPORT_OPTIONS: Transport[] = ['walk', 'metro', 'bus', 'taxi', 'bike']

export const THEME_TAG_OPTIONS: readonly string[] = [
  '历史',
  '老街',
  '建筑',
  '书院',
  '美食',
  '市井',
  '自然',
  '江景',
  '夜景',
  '民俗',
  '非遗',
  '红色',
]

export interface PlaceSourceOption {
  id: string
  title: string
  url: string | null
  publisher: string | null
  claim: string
  confidence: 'verified' | 'likely' | 'unverified'
}

/** 编辑器里的节点：接口数据 + 表单输入需要的元字符串和 uid */
export type EditableNode = {
  uid: string
  place_id: string
  name: string
  district: string | null
  stay_minutes: number
  transport: Transport
  note: string
  price_yuan: string
  source_ids: string[]
}

export type DraftCost = Schemas['CostSummary']
type DraftNode = NonNullable<Schemas['RouteDraftDetail']['nodes']>[number]

export function normalizeTransport(value: string | null | undefined): Transport {
  const hit = TRANSPORT_OPTIONS.find((option) => option === value)
  return hit ?? 'walk'
}

export function toEditableNode(node: DraftNode): EditableNode {
  return {
    uid: crypto.randomUUID(),
    place_id: node.place?.id ?? '',
    name: node.place?.name ?? '未命名地点',
    district: node.place?.district ?? null,
    stay_minutes: node.stay_minutes ?? 60,
    transport: normalizeTransport(node.transport),
    note: node.note ?? '',
    price_yuan: fenToYuan(node.price_min ?? node.price_max),
    source_ids: [...(node.source_ids ?? [])],
  }
}

/** 分 → 输入框里的元字符串；空值给空串，让占位提示接管 */
export function fenToYuan(fen: number | null | undefined): string {
  if (fen == null) return ''
  const yuan = fen / 100
  return Number.isInteger(yuan) ? String(yuan) : yuan.toFixed(2).replace(/0$/, '')
}

/** 元字符串 → 分；留空或非法返回 null（保存前由 validateNodes 拦非法输入） */
export function yuanToFen(text: string): number | null {
  const trimmed = text.trim()
  if (!trimmed) return null
  const yuan = Number(trimmed)
  if (!Number.isFinite(yuan) || yuan < 0) return null
  return Math.round(yuan * 100)
}

export function isPriceInputValid(text: string): boolean {
  const trimmed = text.trim()
  if (!trimmed) return true
  const yuan = Number(trimmed)
  return Number.isFinite(yuan) && yuan >= 0
}

/** 上移/下移。越界或原地不动时返回副本，页面不用自己判边界 */
export function moveNode<T>(list: readonly T[], from: number, to: number): T[] {
  if (from === to || from < 0 || to < 0 || from >= list.length || to >= list.length) {
    return list.slice()
  }
  const next = list.slice()
  const [item] = next.splice(from, 1)
  next.splice(to, 0, item)
  return next
}

export function removeNode<T>(list: readonly T[], index: number): T[] {
  if (index < 0 || index >= list.length) return list.slice()
  return list.filter((_, itemIndex) => itemIndex !== index)
}

/** 契约 RouteNodeInput.stay_minutes 是 10..480；只判 >0 会让 1-9 分钟一路放行到 422。 */
export const MIN_STAY_MINUTES = 10
export const MAX_STAY_MINUTES = 480

/** 返回第一条错误文案，全通过给 null；先本地拦，避免把无效数据发给接口 */
export function validateNodes(nodes: readonly EditableNode[]): string | null {
  for (let index = 0; index < nodes.length; index += 1) {
    const node = nodes[index]
    if (!node.place_id) return '第 ' + (index + 1) + ' 个节点没有绑定地点'
    const stay = Math.round(Number(node.stay_minutes))
    if (!Number.isFinite(stay)) return '第 ' + (index + 1) + ' 个节点的停留分钟要填数字'
    if (stay < MIN_STAY_MINUTES || stay > MAX_STAY_MINUTES) {
      return (
        '第 ' +
        (index + 1) +
        ` 个节点的停留分钟要在 ${MIN_STAY_MINUTES}-${MAX_STAY_MINUTES} 之间`
      )
    }
    if (!isPriceInputValid(node.price_yuan)) {
      return '第 ' + (index + 1) + ' 个节点的门票价格要填非负数字'
    }
  }
  return null
}

/** 门票只填一个价：写回时 price_min = price_max = 元 × 100 */
export function buildNodePayload(nodes: readonly EditableNode[]): Schemas['RouteNodeInput'][] {
  return nodes.map((node) => {
    const fen = yuanToFen(node.price_yuan)
    const note = node.note.trim()
    return {
      place_id: node.place_id,
      stay_minutes: Math.round(Number(node.stay_minutes)),
      transport: node.transport,
      note: note ? note : null,
      price_min: fen,
      price_max: fen,
      source_ids: [...node.source_ids],
    }
  })
}

export function costText(cost: DraftCost | null | undefined): string {
  if (!cost) return '价格待核实'
  return moneyRange(cost.min_total, cost.max_total)
}

export function costUnknownHint(cost: DraftCost | null | undefined): string {
  const count = cost?.unknown_count ?? 0
  return count > 0 ? '还有 ' + count + ' 个节点缺价格' : ''
}

/** 仅编辑中且从未发布过的草稿允许删除（与后端 DELETE /route-drafts/{id} 规则一致）。 */
export function canDeleteDraft(draft: Schemas['RouteDraft'] | null | undefined): boolean {
  return Boolean(draft && draft.state === 'EDITING' && !draft.route_id)
}

/** 切换节点已选来源 ID，返回去重后的新数组。 */
export function toggleSourceId(sourceIds: readonly string[], sourceId: string): string[] {
  if (!sourceId) return [...sourceIds]
  if (sourceIds.includes(sourceId)) return sourceIds.filter((id) => id !== sourceId)
  return [...sourceIds, sourceId]
}

const CONFIDENCE_RANK: Record<PlaceSourceOption['confidence'], number> = {
  verified: 3,
  likely: 2,
  unverified: 1,
}

/** 从地点详情提取可供作者勾选的来源列表（按 source.id 去重，优先保留高可信度）。 */
export function extractPlaceSources(
  place: Schemas['PlaceDetail'] | null | undefined,
): PlaceSourceOption[] {
  const byId = new Map<string, PlaceSourceOption>()
  for (const fact of place?.facts ?? []) {
    const conf = (fact.confidence ?? 'unverified') as PlaceSourceOption['confidence']
    for (const src of fact.sources ?? []) {
      if (!src.id) continue
      const existing = byId.get(src.id)
      if (existing && CONFIDENCE_RANK[existing.confidence] >= CONFIDENCE_RANK[conf]) continue
      byId.set(src.id, {
        id: src.id,
        title: src.title ?? '未命名来源',
        url: src.url ?? null,
        publisher: src.publisher ?? null,
        claim: fact.claim ?? '',
        confidence: conf,
      })
    }
  }
  return Array.from(byId.values())
}

/** 校验草稿头部元数据（标题必填、建议时长可空或 10..1440 分钟）。 */
export function validateDraftMeta(input: {
  title: string
  durationMinutes: string
}): string | null {
  const title = input.title.trim()
  if (!title) return '标题必填'
  if (title.length > 60) return '标题不能超过 60 字'
  const rawDur = input.durationMinutes.trim()
  if (rawDur) {
    const mins = Number(rawDur)
    if (!Number.isInteger(mins) || mins < 10 || mins > 1440) {
      return '建议时长请填 10–1440 之间的整数分钟'
    }
  }
  return null
}
