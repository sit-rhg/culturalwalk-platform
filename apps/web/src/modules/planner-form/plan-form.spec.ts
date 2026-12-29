import { describe, expect, it } from 'vitest'

import {
  PLAN_PRESETS,
  THEME_OPTIONS,
  applyPreset,
  defaultForm,
  stepState,
  toPlanInput,
  toggleValue,
  validatePlanForm,
  type PlannerForm,
} from './plan-form'

function form(patch: Partial<PlannerForm> = {}): PlannerForm {
  return { ...defaultForm(), ...patch }
}

describe('validatePlanForm', () => {
  it('默认表单可以直接提交', () => {
    expect(validatePlanForm(defaultForm())).toBe('')
  })

  it('预算允许为 0，但不能为负数或非有限值', () => {
    expect(validatePlanForm(form({ budgetYuan: 0 }))).toBe('')
    expect(validatePlanForm(form({ budgetYuan: -1 }))).toBe('总预算不能小于 0')
    expect(validatePlanForm(form({ budgetYuan: Number.NaN }))).toBe('总预算不能小于 0')
  })

  it('天数限制 1-7 且必须是整数', () => {
    expect(validatePlanForm(form({ days: 0 }))).toBe('天数需要在 1-7 之间')
    expect(validatePlanForm(form({ days: 8 }))).toBe('天数需要在 1-7 之间')
    expect(validatePlanForm(form({ days: 2.5 }))).toBe('天数需要在 1-7 之间')
    expect(validatePlanForm(form({ days: 7 }))).toBe('')
  })

  it('人数限制 1-12 且必须是整数', () => {
    expect(validatePlanForm(form({ people: 0 }))).toBe('人数需要在 1-12 之间')
    expect(validatePlanForm(form({ people: 13 }))).toBe('人数需要在 1-12 之间')
    expect(validatePlanForm(form({ people: 12 }))).toBe('')
  })

  it('没选城市要拦住', () => {
    expect(validatePlanForm(form({ city: '' }))).toBe('请选择城市')
  })

  it('偏好说明 trim 后最多 200 字', () => {
    expect(validatePlanForm(form({ preferenceText: '文'.repeat(200) }))).toBe('')
    expect(validatePlanForm(form({ preferenceText: '  ' + '文'.repeat(200) + '  ' }))).toBe('')
    expect(validatePlanForm(form({ preferenceText: '文'.repeat(201) }))).toBe(
      '偏好说明请控制在 200 字以内',
    )
  })

  it('默认表单的偏好说明为空串', () => {
    expect(defaultForm().preferenceText).toBe('')
  })
})

describe('toPlanInput', () => {
  it('预算从元换成整数分，允许 0 元', () => {
    expect(toPlanInput(form({ budgetYuan: 800 })).budget_total).toBe(80000)
    expect(toPlanInput(form({ budgetYuan: 88.8 })).budget_total).toBe(8880)
    expect(toPlanInput(form({ budgetYuan: 0 })).budget_total).toBe(0)
  })

  it('起点为空时不带 start_point，填了就写进 label', () => {
    expect(toPlanInput(form({ startPoint: '   ' })).start_point).toBeUndefined()
    expect(toPlanInput(form({ startPoint: '五一广场' })).start_point).toEqual({ label: '五一广场' })
  })

  it('偏好说明 trim 后非空才写入 preference_text', () => {
    expect(toPlanInput(form()).preference_text).toBeUndefined()
    expect(toPlanInput(form({ preferenceText: '   ' })).preference_text).toBeUndefined()
    expect(toPlanInput(form({ preferenceText: '  避开商业街  ' })).preference_text).toBe('避开商业街')
  })

  it('多选项原样带上，且不改原表单数组', () => {
    const source = form({ themes: ['历史', '夜景'], transport: ['walk', 'metro'] })
    const input = toPlanInput(source)
    expect(input.themes).toEqual(['历史', '夜景'])
    expect(input.transport).toEqual(['walk', 'metro'])
    expect(input.day_parts).toEqual(['morning', 'afternoon', 'evening'])
    expect(input.pace).toBe('normal')
    input.themes?.push('江景')
    expect(source.themes).toEqual(['历史', '夜景'])
  })
})

describe('toggleValue', () => {
  it('没选就加上，选了就去掉', () => {
    expect(toggleValue(['上午'], '上午')).toEqual([])
    expect(toggleValue(['上午'], '下午')).toEqual(['上午', '下午'])
  })
})

describe('stepState', () => {
  it('只有已出现的最后一个在跑，前面的已完成，后面的未开始', () => {
    expect(stepState(0, 1)).toBe('running')
    expect(stepState(0, 2)).toBe('done')
    expect(stepState(1, 2)).toBe('running')
    expect(stepState(2, 2)).toBe('pending')
  })
})

describe('applyPreset', () => {
  it('只覆盖预设给出的字段，保留其余字段且不原地改原表单', () => {
    const base = form({ startPoint: '五一广场', includeLodging: true, pace: 'packed' })
    const next = applyPreset(base, PLAN_PRESETS[1]) // 一日老街市井美食（未指定 pace）
    expect(next.days).toBe(1)
    expect(next.budgetYuan).toBe(300)
    expect(next.themes).toEqual(['民俗', '美食'])
    expect(next.pace).toBe('packed')
    expect(next.startPoint).toBe('五一广场')
    expect(next.includeLodging).toBe(true)
    next.themes.push('历史')
    expect(PLAN_PRESETS[1].patch.themes).toEqual(['民俗', '美食'])
    expect(base.themes).toEqual([])
  })

  it('所有灵感预设的主题都必须落在 THEME_OPTIONS 内且表单校验合法', () => {
    const optionSet = new Set(THEME_OPTIONS)
    for (const preset of PLAN_PRESETS) {
      const next = applyPreset(defaultForm(), preset)
      expect(validatePlanForm(next)).toBe('')
      expect(next.themes.length).toBeGreaterThan(0)
      for (const theme of next.themes) {
        expect(optionSet.has(theme)).toBe(true)
      }
    }
  })
})
