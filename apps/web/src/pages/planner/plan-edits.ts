import { computed, ref, type ComputedRef, type Ref } from 'vue'

import type { PlanDetail } from '@/api/types'
import { ApiError } from '@/shared/api'

export type PlanDay = NonNullable<PlanDetail['days_plan']>[number]
export type PlanDayItem = NonNullable<PlanDay['items']>[number]

export interface PlanEditUndoEntry {
  dayIndex: number
  prevPlaceIds: string[]
  label: string
}

export function hasUnresolvedStops(items: PlanDayItem[] | undefined): boolean {
  return (items ?? []).some((item) => {
    const id = item.place?.id
    return item.place_missing || typeof id !== 'string' || id.length === 0
  })
}

function placeIdsOf(items: PlanDayItem[] | undefined): string[] | null {
  if (!items || items.length === 0 || hasUnresolvedStops(items)) return null
  return items.map((item) => item.place!.id)
}

/** 返回交换后的 place_ids 新数组；边界或数据不完整时返回 null，由调用方拦截。 */
export function computeReorderedPlaceIds(
  items: PlanDayItem[] | undefined,
  idx: number,
  delta: number,
): string[] | null {
  if (!items || items.length === 0) return null
  if (!Number.isInteger(idx) || !Number.isInteger(delta) || delta === 0) return null
  const target = idx + delta
  if (idx < 0 || idx >= items.length || target < 0 || target >= items.length) return null
  const ids = placeIdsOf(items)
  if (!ids) return null
  ;[ids[idx], ids[target]] = [ids[target], ids[idx]]
  return ids
}

/** 返回删除后的 place_ids 新数组；仅剩 1 站、越界或数据不完整时返回 null。 */
export function computeRemovedPlaceIds(
  items: PlanDayItem[] | undefined,
  idx: number,
): string[] | null {
  if (!items || items.length <= 1) return null
  if (!Number.isInteger(idx) || idx < 0 || idx >= items.length) return null
  const ids = placeIdsOf(items)
  if (!ids) return null
  ids.splice(idx, 1)
  return ids.length >= 1 ? ids : null
}

export type StopEditAction = 'up' | 'down' | 'remove'

export interface StopEditBlockState {
  converting: boolean
  draftId: string
  reorderingDay: number | null
  dayLength: number
  index: number
  hasMissingPlace: boolean
}

const MISSING_PLACE_EDIT_ERROR = '当天有地点待核实，暂时不能调整'

/** 返回按钮不可用的可读原因；空串表示可以编辑。 */
export function stopEditBlockReason(state: StopEditBlockState, action: StopEditAction): string {
  if (state.converting) return '正在转成草稿，暂时不能调整'
  if (state.draftId !== '') return '已转成草稿，不能再调整行程'
  if (state.reorderingDay !== null) return '正在保存修改，请稍候'
  if (state.hasMissingPlace) return MISSING_PLACE_EDIT_ERROR
  if (action === 'up' && state.index === 0) return '已经是第一站'
  if (action === 'down' && state.index >= state.dayLength - 1) return '已经是最后一站'
  if (action === 'remove' && state.dayLength <= 1) return '每天至少保留 1 站'
  return ''
}

export function stopActionAriaLabel(actionLabel: string, placeName: string, disabledReason = ''): string {
  return disabledReason ? `${actionLabel} ${placeName}（${disabledReason}）` : `${actionLabel} ${placeName}`
}

export interface UndoBlockState {
  converting: boolean
  draftId: string
  reorderingDay: number | null
  canUndo: boolean
}

export function undoBlockReason(state: UndoBlockState): string {
  if (state.converting) return '正在转成草稿，暂时不能撤销'
  if (state.draftId !== '') return '已转成草稿，不能再撤销修改'
  if (state.reorderingDay !== null) return '正在保存修改，请稍候'
  if (!state.canUndo) return '还没有可撤销的操作'
  return ''
}

export function undoActionAriaLabel(state: UndoBlockState, undoLabel: string): string {
  const reason = undoBlockReason(state)
  if (reason) return `撤销上一步（${reason}）`
  return undoLabel ? `撤销上一步：${undoLabel}` : '撤销上一步'
}

export interface PlanEditHistory {
  push(entry: PlanEditUndoEntry): void
  pop(): PlanEditUndoEntry | null
  peek(): PlanEditUndoEntry | null
  clear(): void
  readonly size: number
}

/** 仅存在于页面会话内存里的撤销栈，不落任何浏览器存储。 */
export function createPlanEditHistory(limit = 20): PlanEditHistory {
  const stack: PlanEditUndoEntry[] = []
  const max = Math.max(1, Math.floor(limit))
  return {
    push(entry) {
      stack.push({ ...entry, prevPlaceIds: [...entry.prevPlaceIds] })
      while (stack.length > max) stack.shift()
    },
    pop() {
      return stack.pop() ?? null
    },
    peek() {
      return stack[stack.length - 1] ?? null
    },
    clear() {
      stack.length = 0
    },
    get size() {
      return stack.length
    },
  }
}

export interface PlanDayEditorDeps {
  getPlan: () => PlanDetail | null
  setPlan: (plan: PlanDetail) => void
  reorderPlanDay: (
    planId: string,
    dayIndex: number,
    placeIds: string[],
    idempotencyKey?: string,
  ) => Promise<PlanDetail>
  newKey?: () => string
  historyLimit?: number
  /** 转草稿在途或已生成草稿后，编辑与撤销都必须停止。 */
  canEdit?: () => boolean
}

export interface PlanDayEditor {
  reorderingDay: Ref<number | null>
  reorderSeq: Ref<number>
  editError: Ref<string>
  undoLabel: ComputedRef<string>
  canUndo: ComputedRef<boolean>
  moveStop: (dayIndex: number, items: PlanDayItem[] | undefined, index: number, delta: number) => Promise<void>
  removeStop: (dayIndex: number, items: PlanDayItem[] | undefined, index: number) => Promise<void>
  undo: () => Promise<void>
  reset: () => void
}

let fallbackKeySeq = 0

function defaultKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  fallbackKeySeq += 1
  return `plan-edit-${Date.now()}-${fallbackKeySeq}`
}

function toMessage(error: unknown): string {
  return error instanceof ApiError ? error.message : '操作失败，请稍后再试'
}

export function createPlanDayEditor(deps: PlanDayEditorDeps): PlanDayEditor {
  const history = createPlanEditHistory(deps.historyLimit)
  const reorderingDay = ref<number | null>(null)
  // 递增即作废在途请求，reset 后旧响应不得覆盖新计划
  const reorderSeq = ref(0)
  const editError = ref('')
  const historyTick = ref(0)
  const newKey = deps.newKey ?? defaultKey

  const undoLabel = computed(() => {
    void historyTick.value
    return history.peek()?.label ?? ''
  })
  const canUndo = computed(() => {
    void historyTick.value
    return history.size > 0
  })

  function editable(): PlanDetail | null {
    const plan = deps.getPlan()
    if (!plan || plan.state !== 'READY' || reorderingDay.value !== null) return null
    if (deps.canEdit && !deps.canEdit()) return null
    return plan
  }

  async function commit(
    dayIndex: number,
    nextPlaceIds: string[],
    prevPlaceIds: string[],
    label: string,
    record: boolean,
  ): Promise<void> {
    const plan = editable()
    if (!plan) return
    const planId = plan.id
    const seq = ++reorderSeq.value
    reorderingDay.value = dayIndex
    editError.value = ''
    try {
      const fresh = await deps.reorderPlanDay(planId, dayIndex, nextPlaceIds, newKey())
      if (seq !== reorderSeq.value) return
      const current = deps.getPlan()
      if (!current || current.id !== planId || current.state !== 'READY') return
      if (deps.canEdit && !deps.canEdit()) return
      deps.setPlan(fresh)
      if (record) {
        history.push({ dayIndex, prevPlaceIds, label })
        historyTick.value += 1
      }
    } catch (error) {
      if (seq === reorderSeq.value) editError.value = toMessage(error)
    } finally {
      if (seq === reorderSeq.value) reorderingDay.value = null
    }
  }

  async function moveStop(dayIndex: number, items: PlanDayItem[] | undefined, index: number, delta: number): Promise<void> {
    if (!editable() || !items) return
    if (hasUnresolvedStops(items)) {
      editError.value = MISSING_PLACE_EDIT_ERROR
      return
    }
    const nextIds = computeReorderedPlaceIds(items, index, delta)
    if (!nextIds) return
    const prevIds = items.map((item) => item.place?.id ?? '')
    const name = items[index]?.place?.name ?? '站点'
    await commit(dayIndex, nextIds, prevIds, `${delta < 0 ? '上移' : '下移'} ${name}`, true)
  }

  async function removeStop(dayIndex: number, items: PlanDayItem[] | undefined, index: number): Promise<void> {
    if (!editable() || !items) return
    if (hasUnresolvedStops(items)) {
      editError.value = MISSING_PLACE_EDIT_ERROR
      return
    }
    const nextIds = computeRemovedPlaceIds(items, index)
    if (!nextIds) return
    const prevIds = items.map((item) => item.place?.id ?? '')
    const name = items[index]?.place?.name ?? '站点'
    await commit(dayIndex, nextIds, prevIds, `删除 ${name}`, true)
  }

  async function undo(): Promise<void> {
    const plan = editable()
    if (!plan) return
    const entry = history.peek()
    if (!entry) return
    const planId = plan.id
    const seq = ++reorderSeq.value
    reorderingDay.value = entry.dayIndex
    editError.value = ''
    try {
      const fresh = await deps.reorderPlanDay(planId, entry.dayIndex, [...entry.prevPlaceIds], newKey())
      if (seq !== reorderSeq.value) return
      const current = deps.getPlan()
      if (!current || current.id !== planId || current.state !== 'READY') return
      if (deps.canEdit && !deps.canEdit()) return
      deps.setPlan(fresh)
      if (history.peek() === entry) history.pop()
      historyTick.value += 1
    } catch (error) {
      if (seq === reorderSeq.value) editError.value = toMessage(error)
    } finally {
      if (seq === reorderSeq.value) reorderingDay.value = null
    }
  }

  function reset(): void {
    reorderSeq.value += 1
    reorderingDay.value = null
    editError.value = ''
    history.clear()
    historyTick.value += 1
  }

  return { reorderingDay, reorderSeq, editError, undoLabel, canUndo, moveStop, removeStop, undo, reset }
}
