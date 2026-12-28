import { describe, expect, it, vi } from 'vitest'

import type { PlanDetail } from '@/api/types'
import { ApiError } from '@/shared/api'

import {
  computeRemovedPlaceIds,
  computeReorderedPlaceIds,
  createPlanDayEditor,
  createPlanEditHistory,
  hasUnresolvedStops,
  stopActionAriaLabel,
  stopEditBlockReason,
  undoActionAriaLabel,
  undoBlockReason,
  type PlanDayItem,
} from './plan-edits'
import plannerPageSource from './index.vue?raw'

const NAMES: Record<string, string> = {
  p1: '岳麓书院',
  p2: '爱晚亭',
  p3: '橘子洲头',
}

function item(id: string | null, order: number): PlanDayItem {
  return {
    order,
    place_missing: id === null,
    place: id ? { id, name: NAMES[id] ?? id, lat: 28.18, lon: 112.95 } : null,
    stay_minutes: 60,
    transport: 'walk',
    price_min: 0,
    price_max: 4000,
    confidence: 'likely',
  }
}

function planOf(ids: (string | null)[], state: PlanDetail['state'] = 'READY'): PlanDetail {
  return {
    id: 'plan-1',
    state,
    city: 'changsha',
    days: 1,
    people: 2,
    budget_total: 60000,
    cost: { min_total: 0, max_total: 0, currency: 'CNY', unknown_count: 0 },
    days_plan: [{ day_index: 1, items: ids.map((id, index) => item(id, index + 1)) }],
  }
}

function itemsOf(plan: PlanDetail): PlanDayItem[] {
  return plan.days_plan?.[0]?.items ?? []
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function setup(plan: PlanDetail, reorder: ReturnType<typeof vi.fn>) {
  let current = plan
  let keySeq = 0
  const editor = createPlanDayEditor({
    getPlan: () => current,
    setPlan: (next) => {
      current = next
    },
    reorderPlanDay: reorder as never,
    newKey: () => `key-${++keySeq}`,
  })
  return { editor, getPlan: () => current }
}

describe('单日调序与删除的纯函数', () => {
  it('computeReorderedPlaceIds 交换相邻站并返回新数组，不改动入参', () => {
    const items = itemsOf(planOf(['p1', 'p2', 'p3']))
    expect(computeReorderedPlaceIds(items, 0, 1)).toEqual(['p2', 'p1', 'p3'])
    expect(computeReorderedPlaceIds(items, 1, -1)).toEqual(['p2', 'p1', 'p3'])
    expect(computeReorderedPlaceIds(items, 2, -1)).toEqual(['p1', 'p3', 'p2'])
    expect(items.map((entry) => entry.place?.id)).toEqual(['p1', 'p2', 'p3'])
  })

  it('computeReorderedPlaceIds 越界或没有位移时返回 null', () => {
    const items = itemsOf(planOf(['p1', 'p2', 'p3']))
    expect(computeReorderedPlaceIds(items, 0, -1)).toBeNull()
    expect(computeReorderedPlaceIds(items, 2, 1)).toBeNull()
    expect(computeReorderedPlaceIds(items, 1, 0)).toBeNull()
    expect(computeReorderedPlaceIds(items, 9, 1)).toBeNull()
    expect(computeReorderedPlaceIds([], 0, 1)).toBeNull()
  })

  it('任一站点 place_missing 或缺少有效 place.id 时拦截并返回 null', () => {
    const withMissing = itemsOf(planOf(['p1', null, 'p3']))
    expect(computeReorderedPlaceIds(withMissing, 0, 1)).toBeNull()
    expect(computeRemovedPlaceIds(withMissing, 0)).toBeNull()

    const blankId = itemsOf(planOf(['p1', 'p2']))
    blankId[1] = { ...blankId[1], place: { id: '', name: '坏数据', lat: 0, lon: 0 } }
    expect(computeReorderedPlaceIds(blankId, 0, 1)).toBeNull()
    expect(computeRemovedPlaceIds(blankId, 0)).toBeNull()
  })

  it('computeRemovedPlaceIds 删除指定站，只剩 1 站或结果为空时返回 null', () => {
    const items = itemsOf(planOf(['p1', 'p2', 'p3']))
    expect(computeRemovedPlaceIds(items, 1)).toEqual(['p1', 'p3'])
    expect(computeRemovedPlaceIds(items, 3)).toBeNull()
    expect(computeRemovedPlaceIds(items, -1)).toBeNull()

    const single = itemsOf(planOf(['p1']))
    expect(computeRemovedPlaceIds(single, 0)).toBeNull()
    expect(computeRemovedPlaceIds([], 0)).toBeNull()
  })
})

describe('仅页面会话的内存撤销栈', () => {
  it('后进先出、支持容量上限与清空，且不触碰浏览器存储', () => {
    const sessionSet = vi.fn()
    const localSet = vi.fn()
    vi.stubGlobal('sessionStorage', { setItem: sessionSet })
    vi.stubGlobal('localStorage', { setItem: localSet })

    const history = createPlanEditHistory(2)
    history.push({ dayIndex: 1, prevPlaceIds: ['p1', 'p2'], label: '上移 爱晚亭' })
    history.push({ dayIndex: 1, prevPlaceIds: ['p2', 'p1'], label: '下移 岳麓书院' })
    history.push({ dayIndex: 2, prevPlaceIds: ['p3'], label: '删除 橘子洲头' })

    expect(history.size).toBe(2)
    expect(history.peek()?.label).toBe('删除 橘子洲头')
    expect(history.pop()?.prevPlaceIds).toEqual(['p3'])
    expect(history.pop()?.label).toBe('下移 岳麓书院')
    expect(history.pop()).toBeNull()
    expect(history.peek()).toBeNull()

    history.push({ dayIndex: 1, prevPlaceIds: ['p1'], label: '上移 岳麓书院' })
    history.clear()
    expect(history.size).toBe(0)
    expect(sessionSet).not.toHaveBeenCalled()
    expect(localSet).not.toHaveBeenCalled()
    vi.unstubAllGlobals()
  })
})

describe('页面调序控制器', () => {
  it('成功后用最新 PlanDetail 原子替换，并记录撤销栈', async () => {
    const original = planOf(['p1', 'p2', 'p3'])
    const pending = deferred<PlanDetail>()
    const reorder = vi.fn(() => pending.promise)
    const { editor, getPlan } = setup(original, reorder)

    const running = editor.moveStop(1, itemsOf(original), 0, 1)

    expect(editor.reorderingDay.value).toBe(1)
    expect(reorder).toHaveBeenCalledWith('plan-1', 1, ['p2', 'p1', 'p3'], 'key-1')
    expect(getPlan()).toBe(original)
    expect(editor.canUndo.value).toBe(false)

    const fresh = planOf(['p2', 'p1', 'p3'])
    pending.resolve(fresh)
    await running

    expect(getPlan()).toBe(fresh)
    expect(editor.reorderingDay.value).toBeNull()
    expect(editor.editError.value).toBe('')
    expect(editor.undoLabel.value).toBe('下移 岳麓书院')
    expect(editor.canUndo.value).toBe(true)
  })

  it('请求在途时拦截再次调序、删除与撤销，避免并发覆盖', async () => {
    const original = planOf(['p1', 'p2', 'p3'])
    const pending = deferred<PlanDetail>()
    const reorder = vi.fn(() => pending.promise)
    const { editor } = setup(original, reorder)

    const first = editor.moveStop(1, itemsOf(original), 0, 1)
    await editor.moveStop(1, itemsOf(original), 1, 1)
    await editor.removeStop(1, itemsOf(original), 2)
    await editor.undo()

    expect(reorder).toHaveBeenCalledTimes(1)
    pending.resolve(planOf(['p2', 'p1', 'p3']))
    await first
    expect(editor.reorderingDay.value).toBeNull()
  })

  it('reset 后旧请求返回也不会覆盖新计划（reorderSeq 防竞态）', async () => {
    const original = planOf(['p1', 'p2', 'p3'])
    const firstPending = deferred<PlanDetail>()
    const secondPending = deferred<PlanDetail>()
    const reorder = vi
      .fn()
      .mockReturnValueOnce(firstPending.promise)
      .mockReturnValueOnce(secondPending.promise)
    const { editor, getPlan } = setup(original, reorder)

    const first = editor.moveStop(1, itemsOf(original), 0, 1)
    editor.reset()
    expect(editor.reorderingDay.value).toBeNull()

    const second = editor.moveStop(1, itemsOf(original), 1, 1)
    const freshSecond = planOf(['p1', 'p3', 'p2'])
    secondPending.resolve(freshSecond)
    await second
    expect(getPlan()).toBe(freshSecond)

    firstPending.resolve(planOf(['p2', 'p1', 'p3']))
    await first
    expect(getPlan()).toBe(freshSecond)
    expect(editor.reorderingDay.value).toBeNull()
  })

  it('非 READY 状态不显示调序能力，也不发请求', async () => {
    const generating = planOf(['p1', 'p2'], 'GENERATING')
    const reorder = vi.fn()
    const { editor, getPlan } = setup(generating, reorder)

    await editor.moveStop(1, itemsOf(generating), 0, 1)
    await editor.removeStop(1, itemsOf(generating), 1)
    await editor.undo()

    expect(reorder).not.toHaveBeenCalled()
    expect(getPlan()).toBe(generating)
  })

  it('边界位置直接拦截，不发无效 PATCH', async () => {
    const original = planOf(['p1', 'p2'])
    const reorder = vi.fn()
    const { editor } = setup(original, reorder)

    await editor.moveStop(1, itemsOf(original), 0, -1)
    await editor.moveStop(1, itemsOf(original), 1, 1)
    const single = itemsOf(planOf(['p1']))
    await editor.removeStop(1, single, 0)

    expect(reorder).not.toHaveBeenCalled()
  })

  it('删除成功压入删除标签，撤销时用上一版 place_ids 再 PATCH 恢复', async () => {
    const original = planOf(['p1', 'p2', 'p3'])
    const afterDelete = planOf(['p1', 'p3'])
    const restored = planOf(['p1', 'p2', 'p3'])
    const reorder = vi.fn().mockResolvedValueOnce(afterDelete).mockResolvedValueOnce(restored)
    const { editor, getPlan } = setup(original, reorder)

    await editor.removeStop(1, itemsOf(original), 1)
    expect(reorder).toHaveBeenNthCalledWith(1, 'plan-1', 1, ['p1', 'p3'], 'key-1')
    expect(getPlan()).toBe(afterDelete)
    expect(editor.undoLabel.value).toBe('删除 爱晚亭')

    await editor.undo()
    expect(reorder).toHaveBeenNthCalledWith(2, 'plan-1', 1, ['p1', 'p2', 'p3'], 'key-2')
    expect(getPlan()).toBe(restored)
    expect(editor.canUndo.value).toBe(false)
    expect(editor.undoLabel.value).toBe('')
  })

  it('连续操作按栈后进先出逐次撤销', async () => {
    const original = planOf(['p1', 'p2', 'p3'])
    const moved = planOf(['p2', 'p1', 'p3'])
    const movedAgain = planOf(['p2', 'p3', 'p1'])
    const undoSecond = planOf(['p2', 'p1', 'p3'])
    const undoFirst = planOf(['p1', 'p2', 'p3'])
    const reorder = vi
      .fn()
      .mockResolvedValueOnce(moved)
      .mockResolvedValueOnce(movedAgain)
      .mockResolvedValueOnce(undoSecond)
      .mockResolvedValueOnce(undoFirst)
    const { editor, getPlan } = setup(original, reorder)

    await editor.moveStop(1, itemsOf(original), 0, 1)
    await editor.moveStop(1, itemsOf(getPlan()), 2, -1)
    expect(editor.undoLabel.value).toBe('上移 橘子洲头')

    await editor.undo()
    expect(reorder).toHaveBeenNthCalledWith(3, 'plan-1', 1, ['p2', 'p1', 'p3'], 'key-3')
    expect(getPlan()).toBe(undoSecond)
    expect(editor.undoLabel.value).toBe('下移 岳麓书院')

    await editor.undo()
    expect(reorder).toHaveBeenNthCalledWith(4, 'plan-1', 1, ['p1', 'p2', 'p3'], 'key-4')
    expect(getPlan()).toBe(undoFirst)
    expect(editor.canUndo.value).toBe(false)
  })

  it('409 非 READY 时保留旧列表并给出明确错误', async () => {
    const original = planOf(['p1', 'p2'])
    const reorder = vi
      .fn()
      .mockRejectedValue(new ApiError(409, 'PLAN_NOT_READY', '这份行程还没生成完，暂时不能微调'))
    const { editor, getPlan } = setup(original, reorder)

    await editor.moveStop(1, itemsOf(original), 0, 1)

    expect(getPlan()).toBe(original)
    expect(editor.editError.value).toBe('这份行程还没生成完，暂时不能微调')
    expect(editor.reorderingDay.value).toBeNull()
    expect(editor.canUndo.value).toBe(false)
  })

  it('422 校验失败时保留旧列表并展示后端消息', async () => {
    const original = planOf(['p1', 'p2'])
    const reorder = vi
      .fn()
      .mockRejectedValue(new ApiError(422, 'VALIDATION_FAILED', '同一天不能重复安排相同景点'))
    const { editor, getPlan } = setup(original, reorder)

    await editor.moveStop(1, itemsOf(original), 0, 1)

    expect(getPlan()).toBe(original)
    expect(editor.editError.value).toBe('同一天不能重复安排相同景点')
    expect(editor.reorderingDay.value).toBeNull()
  })

  it('网络失败时保留旧列表并展示可读错误', async () => {
    const original = planOf(['p1', 'p2'])
    const reorder = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'))
    const { editor, getPlan } = setup(original, reorder)

    await editor.moveStop(1, itemsOf(original), 0, 1)

    expect(getPlan()).toBe(original)
    expect(editor.editError.value).toBe('操作失败，请稍后再试')
    expect(editor.reorderingDay.value).toBeNull()
  })

  it('撤销失败时保留撤销栈与当前列表，可再次尝试', async () => {
    const original = planOf(['p1', 'p2'])
    const moved = planOf(['p2', 'p1'])
    const reorder = vi
      .fn()
      .mockResolvedValueOnce(moved)
      .mockRejectedValueOnce(new ApiError(500, 'INTERNAL', '恢复失败，请稍后再试'))
    const { editor, getPlan } = setup(original, reorder)

    await editor.moveStop(1, itemsOf(original), 0, 1)
    await editor.undo()

    expect(getPlan()).toBe(moved)
    expect(editor.editError.value).toBe('恢复失败，请稍后再试')
    expect(editor.canUndo.value).toBe(true)
    expect(editor.undoLabel.value).toBe('下移 岳麓书院')
  })

  it('没有可撤销记录时不发请求', async () => {
    const original = planOf(['p1', 'p2'])
    const reorder = vi.fn()
    const { editor } = setup(original, reorder)

    await editor.undo()
    expect(reorder).not.toHaveBeenCalled()
  })
})

describe('转草稿/保存互斥与缺失站点提示', () => {
  it('hasUnresolvedStops 识别 place_missing 与空景点 ID', () => {
    expect(hasUnresolvedStops(itemsOf(planOf(['p1', 'p2'])))).toBe(false)
    expect(hasUnresolvedStops(undefined)).toBe(false)
    expect(hasUnresolvedStops(itemsOf(planOf(['p1', null])))).toBe(true)
    const noId = itemsOf(planOf(['p1']))
    noId[0].place = { ...(noId[0].place ?? {}), id: '' } as never
    expect(hasUnresolvedStops(noId)).toBe(true)
  })

  it('canEdit 返回 false 时禁止调序/删除/撤销，恢复后继续可用', async () => {
    const original = planOf(['p1', 'p2'])
    const moved = planOf(['p2', 'p1'])
    const reorder = vi.fn().mockResolvedValueOnce(moved).mockResolvedValueOnce(original)
    let allowed = false
    let current = original
    const editor = createPlanDayEditor({
      getPlan: () => current,
      setPlan: (next) => {
        current = next
      },
      reorderPlanDay: reorder as never,
      canEdit: () => allowed,
      newKey: () => 'key-can-edit',
    })

    await editor.moveStop(1, itemsOf(original), 0, 1)
    await editor.removeStop(1, itemsOf(original), 0)
    await editor.undo()
    expect(reorder).not.toHaveBeenCalled()
    expect(current).toBe(original)

    allowed = true
    await editor.moveStop(1, itemsOf(original), 0, 1)
    expect(reorder).toHaveBeenCalledTimes(1)
    expect(current).toBe(moved)

    allowed = false
    await editor.undo()
    await editor.removeStop(1, itemsOf(moved), 0)
    expect(reorder).toHaveBeenCalledTimes(1)
    expect(current).toBe(moved)

    allowed = true
    await editor.undo()
    expect(reorder).toHaveBeenCalledTimes(2)
    expect(current).toBe(original)
  })

  it('调序请求在途时 canEdit 变为 false，返回后也不覆盖计划或记录撤销', async () => {
    const original = planOf(['p1', 'p2'])
    const fresh = planOf(['p2', 'p1'])
    const pending = deferred<PlanDetail>()
    let allowed = true
    let current = original
    const editor = createPlanDayEditor({
      getPlan: () => current,
      setPlan: (next) => {
        current = next
      },
      reorderPlanDay: vi.fn(() => pending.promise) as never,
      canEdit: () => allowed,
      newKey: () => 'key-race-commit',
    })

    const running = editor.moveStop(1, itemsOf(original), 0, 1)
    allowed = false
    pending.resolve(fresh)
    await running

    expect(current).toBe(original)
    expect(editor.canUndo.value).toBe(false)
    expect(editor.undoLabel.value).toBe('')
    expect(editor.reorderingDay.value).toBeNull()
  })

  it('撤销请求在途时 canEdit 变为 false，返回后也不恢复旧列表或弹栈', async () => {
    const original = planOf(['p1', 'p2'])
    const moved = planOf(['p2', 'p1'])
    const restored = planOf(['p1', 'p2'])
    const undoPending = deferred<PlanDetail>()
    let allowed = true
    let current = original
    const reorder = vi.fn().mockResolvedValueOnce(moved).mockReturnValueOnce(undoPending.promise)
    const editor = createPlanDayEditor({
      getPlan: () => current,
      setPlan: (next) => {
        current = next
      },
      reorderPlanDay: reorder as never,
      canEdit: () => allowed,
      newKey: () => 'key-race-undo',
    })

    await editor.moveStop(1, itemsOf(original), 0, 1)
    expect(current).toBe(moved)
    expect(editor.canUndo.value).toBe(true)

    const running = editor.undo()
    allowed = false
    undoPending.resolve(restored)
    await running

    expect(current).toBe(moved)
    expect(editor.canUndo.value).toBe(true)
    expect(editor.undoLabel.value).toBe('下移 岳麓书院')
    expect(editor.reorderingDay.value).toBeNull()
  })

  it('当天存在缺失站点时直接操作写入可读错误且不发请求', async () => {
    const original = planOf(['p1', null, 'p3'])
    const reorder = vi.fn()
    const { editor, getPlan } = setup(original, reorder)

    await editor.moveStop(1, itemsOf(original), 0, 1)
    expect(reorder).not.toHaveBeenCalled()
    expect(getPlan()).toBe(original)
    expect(editor.editError.value).toBe('当天有地点待核实，暂时不能调整')

    await editor.removeStop(1, itemsOf(original), 2)
    expect(reorder).not.toHaveBeenCalled()
    expect(editor.editError.value).toBe('当天有地点待核实，暂时不能调整')
  })

  it('stopEditBlockReason 覆盖互斥、缺失站点与边界原因', () => {
    const base = {
      converting: false,
      draftId: '',
      reorderingDay: null,
      dayLength: 3,
      index: 1,
      hasMissingPlace: false,
    }
    expect(stopEditBlockReason(base, 'up')).toBe('')
    expect(stopEditBlockReason(base, 'down')).toBe('')
    expect(stopEditBlockReason(base, 'remove')).toBe('')
    expect(stopEditBlockReason({ ...base, converting: true }, 'up')).toBe('正在转成草稿，暂时不能调整')
    expect(stopEditBlockReason({ ...base, draftId: 'draft-1' }, 'down')).toBe('已转成草稿，不能再调整行程')
    expect(stopEditBlockReason({ ...base, reorderingDay: 1 }, 'remove')).toBe('正在保存修改，请稍候')
    expect(stopEditBlockReason({ ...base, hasMissingPlace: true }, 'up')).toBe('当天有地点待核实，暂时不能调整')
    expect(stopEditBlockReason({ ...base, index: 0 }, 'up')).toBe('已经是第一站')
    expect(stopEditBlockReason({ ...base, index: 2 }, 'down')).toBe('已经是最后一站')
    expect(stopEditBlockReason({ ...base, dayLength: 1, index: 0 }, 'remove')).toBe('每天至少保留 1 站')
  })

  it('stopActionAriaLabel 在禁用时把原因并入可访问名称', () => {
    expect(stopActionAriaLabel('上移', '岳麓书院')).toBe('上移 岳麓书院')
    expect(stopActionAriaLabel('删除', '岳麓书院', '每天至少保留 1 站')).toBe('删除 岳麓书院（每天至少保留 1 站）')
    expect(stopActionAriaLabel('上移', '岳麓书院', '已经是第一站')).toBe('上移 岳麓书院（已经是第一站）')
  })

  it('undoBlockReason 与 undoActionAriaLabel 覆盖互斥、空栈与可撤销标签', () => {
    const enabled = { converting: false, draftId: '', reorderingDay: null, canUndo: true }
    expect(undoBlockReason(enabled)).toBe('')
    expect(undoActionAriaLabel(enabled, '上移 岳麓书院')).toBe('撤销上一步：上移 岳麓书院')
    expect(undoBlockReason({ ...enabled, canUndo: false })).toBe('还没有可撤销的操作')
    expect(undoActionAriaLabel({ ...enabled, canUndo: false }, '')).toBe('撤销上一步（还没有可撤销的操作）')
    expect(undoBlockReason({ ...enabled, converting: true })).toBe('正在转成草稿，暂时不能撤销')
    expect(undoBlockReason({ ...enabled, draftId: 'draft-1' })).toBe('已转成草稿，不能再撤销修改')
    expect(undoBlockReason({ ...enabled, reorderingDay: 1 })).toBe('正在保存修改，请稍候')
    expect(undoActionAriaLabel(enabled, '')).toBe('撤销上一步')
  })
})

describe('规划页模板绑定（源级断言）', () => {
  it('编辑器 canEdit 同时拦截转草稿在途与已生成草稿', () => {
    expect(plannerPageSource).toMatch(/canEdit:\s*\(\)\s*=>\s*!converting\.value\s*&&\s*draftId\.value\s*===\s*''/)
  })

  it('每站按钮按禁用原因绑定 disabled/title/aria-label', () => {
    for (const action of ['up', 'down', 'remove']) {
      expect(plannerPageSource).toContain(`:disabled="stopBlockReason(day, index, '${action}') !== ''"`)
      expect(plannerPageSource).toContain(`:title="stopBlockReason(day, index, '${action}') || undefined"`)
      expect(plannerPageSource).toContain(`:aria-label="stopAriaLabel(day, item, index, '${action}')"`)
    }
  })

  it('撤销按钮将禁用原因并入 aria-label 与 title', () => {
    expect(plannerPageSource).toContain(`:disabled="undoBlockedReason !== ''"`)
    expect(plannerPageSource).toContain(`:aria-label="undoAriaText"`)
    expect(plannerPageSource).toContain(`:title="undoBlockedReason || (undoLabel ?`)
  })
})
