/**
 * 规划表单的纯逻辑：默认值、选项、校验、PlanInput 组装。
 * 表单组件只负责渲染，页面只负责发请求，规则全在这里以便单测。
 */

import type { PlanInput } from '@/api/types'
import { transportLabel } from '@/shared/format'

export type PlanDayPart = NonNullable<PlanInput['day_parts']>[number]
export type PlanTransport = NonNullable<PlanInput['transport']>[number]
export type PlanPace = NonNullable<PlanInput['pace']>

/** 表单态：金额用「元」填写，提交时才换成「分」 */
export interface PlannerForm {
  city: string
  days: number
  people: number
  budgetYuan: number
  includeLodging: boolean
  dayParts: PlanDayPart[]
  themes: string[]
  transport: PlanTransport[]
  pace: PlanPace
  startPoint: string
  /** 一句话自然语言偏好，原文随 preference_text 提交给后端 AI */
  preferenceText: string
}

export const DAYS_MIN = 1
export const DAYS_MAX = 7
export const PEOPLE_MIN = 1
/** 与契约 / 后端 PlanIn 对齐：people 是 1-12，前端拦到 10 会误伤 11-12 人出行 */
export const PEOPLE_MAX = 12
export const PREFERENCE_TEXT_MAX = 200

export const CITY_OPTIONS: { value: string; label: string }[] = [
  { value: 'changsha', label: '长沙' },
]

export const DAY_PART_OPTIONS: { value: PlanDayPart; label: string }[] = [
  { value: 'morning', label: '上午' },
  { value: 'afternoon', label: '下午' },
  { value: 'evening', label: '晚上' },
]

/** 与 catalog 点位库真实 culture_tags 对齐，避免选定主题在后端零命中报 PLAN_EMPTY */
export const THEME_OPTIONS: string[] = [
  '历史',
  '建筑',
  '红色',
  '教育',
  '民俗',
  '文学',
  '自然',
  '非遗',
  '美食',
  '宗教',
  '工业',
]

export const TRANSPORT_OPTIONS: { value: PlanTransport; label: string }[] = (
  ['walk', 'metro', 'bus', 'taxi', 'bike'] as PlanTransport[]
).map((value) => ({ value, label: transportLabel(value) }))

export const PACE_OPTIONS: { value: PlanPace; label: string }[] = [
  { value: 'relaxed', label: '轻松' },
  { value: 'normal', label: '适中' },
  { value: 'packed', label: '紧凑' },
]

export function defaultForm(): PlannerForm {
  return {
    city: 'changsha',
    days: 2,
    people: 2,
    budgetYuan: 800,
    includeLodging: false,
    // 时段默认全选，用户再按需去掉
    dayParts: ['morning', 'afternoon', 'evening'],
    themes: [],
    transport: ['walk', 'metro'],
    pace: 'normal',
    startPoint: '',
    preferenceText: '',
  }
}

/** 多选 chip 的增删；返回新数组，避免原地改 props */
export function toggleValue<T>(list: readonly T[], value: T): T[] {
  return list.includes(value) ? list.filter((item) => item !== value) : [...list, value]
}

/** 返回第一条错误文案，空串表示可以提交 */
export function validatePlanForm(form: PlannerForm): string {
  if (!form.city) return '请选择城市'
  if (!Number.isInteger(form.days) || form.days < DAYS_MIN || form.days > DAYS_MAX) {
    return `天数需要在 ${DAYS_MIN}-${DAYS_MAX} 之间`
  }
  if (!Number.isInteger(form.people) || form.people < PEOPLE_MIN || form.people > PEOPLE_MAX) {
    return `人数需要在 ${PEOPLE_MIN}-${PEOPLE_MAX} 之间`
  }
  if (!Number.isFinite(form.budgetYuan) || form.budgetYuan <= 0) return '总预算需要大于 0'
  if (form.startPoint.trim().length > 128) return '出发地点不能超过 128 字'
  if ((form.preferenceText ?? '').trim().length > PREFERENCE_TEXT_MAX) {
    return '偏好说明请控制在 200 字以内'
  }
  return ''
}

/** 元 → 分；start_point 为空时不提交，避免后端存一个空标签 */
export function toPlanInput(form: PlannerForm): PlanInput {
  const input: PlanInput = {
    city: form.city,
    days: form.days,
    people: form.people,
    budget_total: Math.round(form.budgetYuan * 100),
    include_lodging: form.includeLodging,
    day_parts: [...form.dayParts],
    themes: [...form.themes],
    transport: [...form.transport],
    pace: form.pace,
  }
  const label = form.startPoint.trim()
  if (label) input.start_point = { label }
  const preference = (form.preferenceText ?? '').trim()
  if (preference) input.preference_text = preference
  return input
}

export type StepState = 'done' | 'running' | 'pending'

/** 第 index 个步骤在「已出现 revealed 个」时的状态 */
export function stepState(index: number, revealed: number): StepState {
  if (index < 0 || index >= revealed) return 'pending'
  return index === revealed - 1 ? 'running' : 'done'
}

export interface PlanPreset {
  label: string
  patch: Partial<PlannerForm>
}

export const PLAN_PRESETS: readonly PlanPreset[] = [
  {
    label: '周末两日历史初访',
    patch: { days: 2, people: 2, budgetYuan: 800, themes: ['历史', '教育'], pace: 'normal' },
  },
  {
    label: '一日老街市井美食',
    patch: { days: 1, people: 2, budgetYuan: 300, themes: ['民俗', '美食'] },
  },
  {
    label: '亲子江景轻松游',
    patch: { days: 1, people: 3, budgetYuan: 500, themes: ['自然', '文学'], pace: 'relaxed' },
  },
  {
    label: '湘江夜游',
    patch: {
      days: 1,
      people: 2,
      budgetYuan: 300,
      themes: ['文学', '自然', '民俗'],
      dayParts: ['afternoon', 'evening'],
    },
  },
]

/** 将灵感预设应用到表单，返回新对象且不原地篡改数组字段 */
export function applyPreset(form: PlannerForm, preset: PlanPreset): PlannerForm {
  const { patch } = preset
  return {
    ...form,
    ...patch,
    dayParts: patch.dayParts ? [...patch.dayParts] : [...form.dayParts],
    themes: patch.themes ? [...patch.themes] : [...form.themes],
    transport: patch.transport ? [...patch.transport] : [...form.transport],
  }
}
