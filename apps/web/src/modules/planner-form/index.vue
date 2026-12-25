<script setup lang="ts">
// 可复用业务组件：规划表单（受控表单 + 校验，输出 PlanInput）
// 约定：只通过 props 接收数据、通过 emit 抛事件，不自己发请求
import { computed, onBeforeUnmount, ref } from 'vue'

import type { PlanInput } from '@/api/types'

import {
  PREFERENCE_EXAMPLES,
  parsePreference,
  type PreferenceField,
  type PreferenceParseResult,
} from './preference'
import {
  CITY_OPTIONS,
  DAYS_MAX,
  DAYS_MIN,
  DAY_PART_OPTIONS,
  PACE_OPTIONS,
  PEOPLE_MAX,
  PEOPLE_MIN,
  PREFERENCE_TEXT_MAX,
  THEME_OPTIONS,
  TRANSPORT_OPTIONS,
  toggleValue,
  toPlanInput,
  validatePlanForm,
  type PlanDayPart,
  type PlannerForm,
  type PlanPace,
  type PlanTransport,
} from './plan-form'

const props = withDefaults(
  defineProps<{
    modelValue: PlannerForm
    disabled?: boolean
  }>(),
  { disabled: false },
)

const emit = defineEmits<{
  'update:modelValue': [value: PlannerForm]
  submit: [payload: PlanInput]
}>()

const errorText = ref('')
const detailsOpen = ref(false)
const parsed = ref<PreferenceParseResult>({ patch: {}, changes: [], hints: [] })
const selectedFields = ref<PreferenceField[]>([])
let parseTimer: ReturnType<typeof setTimeout> | undefined

const preferenceLength = computed(() => props.modelValue.preferenceText?.length ?? 0)

const foldedCount = computed(
  () =>
    props.modelValue.dayParts.length +
    props.modelValue.transport.length +
    1 +
    (props.modelValue.startPoint.trim() ? 1 : 0),
)

const moreSummary = computed(() => `更多偏好（已选 ${foldedCount.value} 项）`)

function patch(next: Partial<PlannerForm>): void {
  errorText.value = ''
  emit('update:modelValue', { ...props.modelValue, ...next })
}

function readNumber(event: Event): number {
  const text = (event.target as HTMLInputElement).value.trim()
  if (!text) return Number.NaN
  const raw = Number(text)
  return Number.isFinite(raw) ? raw : Number.NaN
}

function displayNumber(value: number): string | number {
  return Number.isFinite(value) ? value : ''
}

function toggleDayPart(value: PlanDayPart): void {
  patch({ dayParts: toggleValue(props.modelValue.dayParts, value) })
}

function toggleTheme(value: string): void {
  patch({ themes: toggleValue(props.modelValue.themes, value) })
}

function toggleTransport(value: PlanTransport): void {
  patch({ transport: toggleValue(props.modelValue.transport, value) })
}

function clearParseTimer(): void {
  if (parseTimer !== undefined) {
    clearTimeout(parseTimer)
    parseTimer = undefined
  }
}

function resetParsedState(): void {
  parsed.value = { patch: {}, changes: [], hints: [] }
  selectedFields.value = []
}

function scheduleParse(text: string): void {
  clearParseTimer()
  // 旧文本的确认面板在防抖窗口内必须立即失效，避免应用/取消命中过期结果。
  resetParsedState()
  if (!text.trim()) return
  parseTimer = setTimeout(() => {
    parseTimer = undefined
    const result = parsePreference(text, props.modelValue)
    parsed.value = result
    selectedFields.value = result.changes.map((change) => change.field)
  }, 300)
}

function onPreferenceInput(event: Event): void {
  const value = (event.target as HTMLTextAreaElement).value
  patch({ preferenceText: value })
  scheduleParse(value)
}

function useExample(example: string): void {
  patch({ preferenceText: example })
  scheduleParse(example)
}

function isSelected(field: PreferenceField): boolean {
  return selectedFields.value.includes(field)
}

function toggleSelected(field: PreferenceField): void {
  selectedFields.value = isSelected(field)
    ? selectedFields.value.filter((item) => item !== field)
    : [...selectedFields.value, field]
}

function applyPreference(): void {
  clearParseTimer()
  const changes = parsed.value.changes.filter((change) => isSelected(change.field))
  if (changes.length === 0) return
  const next: Partial<PlannerForm> = {}
  for (const change of changes) {
    if (change.field === 'days') next.days = change.value as number
    else if (change.field === 'people') next.people = change.value as number
    else if (change.field === 'budgetYuan') next.budgetYuan = change.value as number
    else if (change.field === 'pace') next.pace = change.value as PlanPace
    else if (change.field === 'themes') next.themes = [...(change.value as string[])]
  }
  patch(next)
  // 节奏位于折叠区，改动折叠字段时自动展开让用户看到反馈。
  if (changes.some((change) => change.field === 'pace')) detailsOpen.value = true
  parsed.value = { patch: {}, changes: [], hints: parsed.value.hints }
  selectedFields.value = []
}

function closePanel(): void {
  clearParseTimer()
  parsed.value = { patch: {}, changes: [], hints: parsed.value.hints }
  selectedFields.value = []
}

function onDetailsToggle(event: Event): void {
  detailsOpen.value = (event.target as HTMLDetailsElement).open
}

function onSubmit(): void {
  const message = validatePlanForm(props.modelValue)
  if (message) {
    errorText.value = message
    return
  }
  errorText.value = ''
  emit('submit', toPlanInput(props.modelValue))
}

onBeforeUnmount(clearParseTimer)
</script>

<template>
  <form class="card planner-form" novalidate @submit.prevent="onSubmit">
    <div class="field preference-field">
      <label class="label" for="planner-preference">一句话偏好（可选）</label>
      <textarea
        id="planner-preference"
        class="textarea"
        rows="3"
        :maxlength="PREFERENCE_TEXT_MAX"
        :value="modelValue.preferenceText"
        placeholder="例如：周末两天，情侣出行，人均300，轻松逛历史老街"
        :disabled="disabled"
        @input="onPreferenceInput"
      />
      <div class="preference-meta">
        <span class="muted hint-line">可写天数、人数、预算、节奏、主题；其余诉求交给 AI 理解</span>
        <span class="preference-count">{{ preferenceLength }}/{{ PREFERENCE_TEXT_MAX }}</span>
      </div>
      <div class="chips preference-examples">
        <button
          v-for="example in PREFERENCE_EXAMPLES"
          :key="example"
          type="button"
          class="chip"
          :disabled="disabled"
          @click="useExample(example)"
        >
          {{ example }}
        </button>
      </div>
      <ul v-if="parsed.hints.length" class="preference-hints">
        <li v-for="hint in parsed.hints" :key="hint">{{ hint }}</li>
      </ul>
      <div
        v-if="parsed.changes.length > 0"
        class="preference-confirm"
        role="group"
        aria-label="确认偏好解析结果"
      >
        <p class="confirm-title">识别到以下偏好改动，勾选后确认写入表单：</p>
        <label v-for="change in parsed.changes" :key="change.field" class="checkbox confirm-item">
          <input
            type="checkbox"
            :data-field="change.field"
            :checked="isSelected(change.field)"
            :disabled="disabled"
            @change="toggleSelected(change.field)"
          />
          <span>{{ change.label }}：{{ change.from }} → {{ change.to }}</span>
        </label>
        <div class="confirm-actions">
          <button
            type="button"
            class="btn small"
            :disabled="disabled || selectedFields.length === 0"
            @click="applyPreference"
          >
            应用到表单
          </button>
          <button type="button" class="btn ghost small" :disabled="disabled" @click="closePanel">
            取消
          </button>
        </div>
      </div>
    </div>

    <div class="grid">
      <div class="field">
        <label class="label" for="planner-city">城市</label>
        <select
          id="planner-city"
          class="select"
          :value="modelValue.city"
          :disabled="disabled"
          @change="patch({ city: ($event.target as HTMLSelectElement).value })"
        >
          <option v-for="city in CITY_OPTIONS" :key="city.value" :value="city.value">
            {{ city.label }}
          </option>
        </select>
      </div>

      <div class="field">
        <label class="label" for="planner-days">天数（{{ DAYS_MIN }}-{{ DAYS_MAX }}）</label>
        <input
          id="planner-days"
          class="input num"
          type="number"
          :min="DAYS_MIN"
          :max="DAYS_MAX"
          step="1"
          :value="displayNumber(modelValue.days)"
          :disabled="disabled"
          @input="patch({ days: readNumber($event) })"
        />
      </div>

      <div class="field">
        <label class="label" for="planner-people">人数（{{ PEOPLE_MIN }}-{{ PEOPLE_MAX }}）</label>
        <input
          id="planner-people"
          class="input num"
          type="number"
          :min="PEOPLE_MIN"
          :max="PEOPLE_MAX"
          step="1"
          :value="displayNumber(modelValue.people)"
          :disabled="disabled"
          @input="patch({ people: readNumber($event) })"
        />
      </div>

      <div class="field">
        <label class="label" for="planner-budget">总预算（元）</label>
        <input
          id="planner-budget"
          class="input num"
          type="number"
          min="0"
          step="1"
          :value="displayNumber(modelValue.budgetYuan)"
          :disabled="disabled"
          @input="patch({ budgetYuan: readNumber($event) })"
        />
        <span class="muted hint-line">全队总额，提交时按分计算</span>
      </div>
    </div>

    <label class="checkbox">
      <input
        type="checkbox"
        :checked="modelValue.includeLodging"
        :disabled="disabled"
        @change="patch({ includeLodging: ($event.target as HTMLInputElement).checked })"
      />
      <span>包含住宿</span>
    </label>

    <div class="field">
      <span class="label">主题（可多选，不选则不限制）</span>
      <div class="chips">
        <button
          v-for="theme in THEME_OPTIONS"
          :key="theme"
          type="button"
          class="chip"
          :class="{ active: modelValue.themes.includes(theme) }"
          :disabled="disabled"
          :aria-pressed="modelValue.themes.includes(theme)"
          @click="toggleTheme(theme)"
        >
          {{ theme }}
        </button>
      </div>
    </div>

    <details class="planner-more" :open="detailsOpen" @toggle="onDetailsToggle">
      <summary>{{ moreSummary }}</summary>
      <div class="more-body">
        <div class="field">
          <span class="label">出行时段</span>
          <div class="segmented-chips">
            <button
              v-for="part in DAY_PART_OPTIONS"
              :key="part.value"
              type="button"
              class="chip"
              :class="{ active: modelValue.dayParts.includes(part.value) }"
              :disabled="disabled"
              :aria-pressed="modelValue.dayParts.includes(part.value)"
              @click="toggleDayPart(part.value)"
            >
              {{ part.label }}
            </button>
          </div>
        </div>

        <div class="field">
          <span class="label">交通方式（可多选）</span>
          <div class="chips">
            <button
              v-for="item in TRANSPORT_OPTIONS"
              :key="item.value"
              type="button"
              class="chip"
              :class="{ active: modelValue.transport.includes(item.value) }"
              :disabled="disabled"
              :aria-pressed="modelValue.transport.includes(item.value)"
              @click="toggleTransport(item.value)"
            >
              {{ item.label }}
            </button>
          </div>
        </div>

        <div class="field">
          <span class="label">节奏</span>
          <div class="radios">
            <label
              v-for="option in PACE_OPTIONS"
              :key="option.value"
              class="radio"
              :class="{ selected: modelValue.pace === option.value }"
            >
              <input
                type="radio"
                name="planner-pace"
                :value="option.value"
                :checked="modelValue.pace === option.value"
                :disabled="disabled"
                @change="patch({ pace: option.value })"
              />
              <span>{{ option.label }}</span>
            </label>
          </div>
        </div>

        <div class="field">
          <label class="label" for="planner-start">起点（可空）</label>
          <input
            id="planner-start"
            class="input"
            type="text"
            placeholder="例如：五一广场地铁站"
            :value="modelValue.startPoint"
            :disabled="disabled"
            @input="patch({ startPoint: ($event.target as HTMLInputElement).value })"
          />
        </div>
      </div>
    </details>

    <p v-if="errorText" class="error-text" role="alert">{{ errorText }}</p>

    <button class="btn submit-btn" type="submit" :disabled="disabled">生成行程</button>
  </form>
</template>

<style scoped>
.planner-form {
  padding: 15px 16px;
}

.preference-field {
  margin-bottom: 12px;
}

.preference-meta {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  margin-top: 4px;
}

.preference-count {
  flex: none;
  font-size: 11.5px;
  color: var(--muted, #64748b);
}

.preference-examples {
  margin-top: 7px;
}

.preference-examples .chip {
  font-size: 11.5px;
  text-align: left;
  white-space: normal;
  height: auto;
  padding: 5px 9px;
}

.preference-hints {
  margin: 7px 0 0;
  padding-left: 18px;
  font-size: 11.5px;
  line-height: 1.55;
  color: var(--ink-2);
}

.preference-confirm {
  margin-top: 8px;
  padding: 9px 11px;
  border: 1px solid rgba(var(--brand-rgb), 0.28);
  border-radius: 10px;
  background: var(--brand-soft, #eff6ff);
}

.confirm-title {
  margin: 0 0 4px;
  font-size: 12px;
  font-weight: 600;
  color: var(--ink-2);
}

.confirm-item {
  display: flex;
  margin-bottom: 3px;
  font-size: 12.5px;
}

.confirm-actions {
  display: flex;
  gap: 7px;
  margin-top: 7px;
}

.grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 10px;
}

.hint-line {
  font-size: 11.5px;
}

.checkbox {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  margin-bottom: 12px;
  font-size: 13px;
  font-weight: 500;
  color: var(--ink-2);
  cursor: pointer;
}

.segmented-chips {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 6px;
}

.segmented-chips .chip {
  justify-content: center;
}

.radios {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 6px;
}

.radio {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  height: 30px;
  padding: 0 8px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: #f8fafc;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--ink-2);
  cursor: pointer;
  transition: background-color 140ms ease, border-color 140ms ease, color 140ms ease;
}

.radio.selected {
  background: var(--brand-soft);
  border-color: rgba(37, 99, 235, 0.45);
  color: var(--brand);
}

.radio input {
  accent-color: var(--brand);
  margin: 0;
}

.chip:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.planner-more {
  margin: 2px 0 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 0 10px;
  background: #f8fafc;
}

.planner-more summary {
  padding: 9px 0;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink-2);
  cursor: pointer;
}

.more-body {
  padding: 2px 0 4px;
}

.submit-btn {
  width: 100%;
  height: 38px;
  font-weight: 600;
}
</style>
