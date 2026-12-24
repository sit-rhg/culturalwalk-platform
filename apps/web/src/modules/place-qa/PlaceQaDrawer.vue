<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'

import type { Schemas } from '@/api/types'
import { askPlaceQa } from '@/api/endpoints'
import { confidenceLabel } from '@/shared/format'
import Icon from '@/shared/ui/Icon.vue'
import Skeleton from '@/shared/ui/Skeleton.vue'

import {
  PLACE_QA_MAX_LENGTH,
  PLACE_QA_MAX_ROUNDS,
  buildPlaceQaSuggestion,
  canSubmitPlaceQuestion,
  classifyPlaceQaError,
  inspectPlaceQuestion,
  nextFocusableIndex,
  placeQaResultView,
  shouldCloseOnEscape,
  shouldSubmitOnEnter,
  type PlaceQaAnswerView,
  type PlaceQaErrorView,
} from './suggestions'

const props = defineProps<{
  open: boolean
  place: Schemas['PlaceDetail'] | null
  trigger?: HTMLElement | null
}>()

const emit = defineEmits<{
  (event: 'close'): void
}>()

type TurnStatus = 'pending' | 'done' | 'error'

interface QaTurn {
  id: number
  question: string
  status: TurnStatus
  view?: PlaceQaAnswerView
  error?: PlaceQaErrorView
}

const titleId = 'place-qa-title'
const inputId = 'place-qa-input'

const panelElement = ref<HTMLElement | null>(null)
const closeButton = ref<HTMLButtonElement | null>(null)
const inputElement = ref<HTMLTextAreaElement | null>(null)
const question = ref('')
const composing = ref(false)
const sending = ref(false)
const turns = ref<QaTurn[]>([])

let nextTurnId = 1
let requestSeq = 0
let openTrigger: HTMLElement | null = null
let previousBodyOverflow = ''
let bodyLocked = false
let alive = true

const visible = computed(() => props.open && props.place !== null)
const placeName = computed(() => props.place?.name?.trim() || '这处站点')
const suggestions = computed(() =>
  props.place ? buildPlaceQaSuggestion(props.place.name ?? '', props.place.culture_tags) : [],
)
const check = computed(() => inspectPlaceQuestion(question.value))
const countText = computed(() => `${check.value.length}/${PLACE_QA_MAX_LENGTH}`)
const hintText = computed(() => {
  if (check.value.message) return check.value.message
  if (turns.value.length >= PLACE_QA_MAX_ROUNDS) return '本会话最多保留 10 轮，清空对话后可继续'
  return 'Enter 发送 · Shift+Enter 换行'
})
const submitAllowed = computed(() =>
  canSubmitPlaceQuestion(question.value, sending.value, turns.value.length),
)

function patchTurn(id: number, patch: Partial<QaTurn>): void {
  const index = turns.value.findIndex((turn) => turn.id === id)
  if (index < 0) return
  turns.value.splice(index, 1, { ...turns.value[index]!, ...patch })
}

function lockBody(): void {
  if (bodyLocked || typeof document === 'undefined') return
  previousBodyOverflow = document.body.style.overflow
  document.body.style.overflow = 'hidden'
  bodyLocked = true
}

function unlockBody(): void {
  if (!bodyLocked || typeof document === 'undefined') return
  document.body.style.overflow = previousBodyOverflow
  bodyLocked = false
}

const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not([disabled])',
  'textarea:not([disabled])',
  'input:not([disabled])',
  'select:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(',')

function drawerFocusables(): HTMLElement[] {
  const panel = panelElement.value
  if (!panel) return []
  return Array.from(panel.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
    (element) => !element.hidden && element.getAttribute('aria-hidden') !== 'true',
  )
}

function trapFocus(event: KeyboardEvent): void {
  event.preventDefault()
  const panel = panelElement.value
  if (!panel) return
  const focusables = drawerFocusables()
  if (!focusables.length) {
    panel.focus()
    return
  }
  const active = document.activeElement
  const currentIndex = active instanceof HTMLElement ? focusables.indexOf(active) : -1
  const nextIndex = nextFocusableIndex(focusables.length, currentIndex, event.shiftKey)
  focusables[nextIndex]?.focus()
}

function onWindowKeydown(event: KeyboardEvent): void {
  if (!visible.value) return
  if (event.key === 'Tab') {
    trapFocus(event)
    return
  }
  if (!shouldCloseOnEscape(event, composing.value)) return
  event.preventDefault()
  emit('close')
}

function detachWindowListener(): void {
  if (typeof window !== 'undefined') window.removeEventListener('keydown', onWindowKeydown)
}

async function runTurn(turn: QaTurn, placeId: string, name: string): Promise<void> {
  const seq = ++requestSeq
  sending.value = true
  patchTurn(turn.id, { status: 'pending', view: undefined, error: undefined })
  try {
    const result = await askPlaceQa(placeId, turn.question)
    if (!alive || seq !== requestSeq) return
    patchTurn(turn.id, { status: 'done', view: placeQaResultView(result, name) })
  } catch (error) {
    if (!alive || seq !== requestSeq) return
    patchTurn(turn.id, { status: 'error', error: classifyPlaceQaError(error) })
  } finally {
    if (alive && seq === requestSeq) sending.value = false
  }
}

function submit(): void {
  if (!props.place) return
  if (!canSubmitPlaceQuestion(question.value, sending.value, turns.value.length)) return
  const nextQuestion = inspectPlaceQuestion(question.value).trimmed
  const turn: QaTurn = {
    id: nextTurnId,
    question: nextQuestion,
    status: 'pending',
  }
  nextTurnId += 1
  turns.value.push(turn)
  question.value = ''
  void runTurn(turn, props.place.id, placeName.value)
}

function sendSuggestion(suggestion: string): void {
  if (sending.value || turns.value.length >= PLACE_QA_MAX_ROUNDS) return
  question.value = suggestion
  submit()
}

function retryTurn(turn: QaTurn): void {
  if (sending.value || !props.place || turn.status !== 'error') return
  void runTurn(turn, props.place.id, placeName.value)
}

function clearConversation(): void {
  requestSeq += 1
  sending.value = false
  turns.value = []
  question.value = ''
  composing.value = false
  void nextTick(() => inputElement.value?.focus())
}

function requestClose(): void {
  if (visible.value) emit('close')
}

function onInputKeydown(event: KeyboardEvent): void {
  if (!shouldSubmitOnEnter(event, composing.value)) return
  event.preventDefault()
  submit()
}

function onCompositionStart(): void {
  composing.value = true
}

function onCompositionEnd(): void {
  composing.value = false
}

watch(
  visible,
  async (isOpen, wasOpen) => {
    if (typeof window === 'undefined' || typeof document === 'undefined') return
    if (isOpen && !wasOpen) {
      const active = document.activeElement
      openTrigger =
        props.trigger ?? (active instanceof HTMLElement ? active : null)
      lockBody()
      window.addEventListener('keydown', onWindowKeydown)
      await nextTick()
      if (visible.value) closeButton.value?.focus()
    } else if (!isOpen && wasOpen) {
      detachWindowListener()
      unlockBody()
      await nextTick()
      if (!visible.value) {
        openTrigger?.focus()
        openTrigger = null
      }
    }
  },
  { immediate: true },
)

watch(
  () => props.place?.id,
  () => {
    requestSeq += 1
    sending.value = false
    turns.value = []
    question.value = ''
    composing.value = false
    nextTurnId = 1
  },
)

onBeforeUnmount(() => {
  alive = false
  requestSeq += 1
  detachWindowListener()
  unlockBody()
})
</script>

<template>
  <div v-if="visible && place" class="qa-layer">
    <div class="qa-backdrop" aria-hidden="true" @click="requestClose" />
    <section
      ref="panelElement"
      class="qa-panel"
      role="dialog"
      aria-modal="true"
      :aria-labelledby="titleId"
      tabindex="-1"
    >
      <header class="qa-head">
        <div class="qa-head-copy">
          <p class="qa-kicker">
            <Icon name="sparkles" :size="14" />
            站点文化问答
          </p>
          <h2 :id="titleId" class="qa-title">{{ placeName }} · 问问这站的历史</h2>
          <p class="qa-subtitle">仅依据本站已核实史料作答，不编造野史</p>
        </div>
        <button
          ref="closeButton"
          type="button"
          class="qa-close"
          aria-label="关闭问答"
          @click="requestClose"
        >
          <span aria-hidden="true">×</span>
        </button>
      </header>

      <div class="qa-thread" aria-live="polite" aria-relevant="additions text">
        <div v-if="!turns.length" class="qa-empty">
          <div class="qa-empty-mark" aria-hidden="true">
            <Icon name="sparkles" :size="20" />
          </div>
          <p class="qa-empty-title">从一条建议开始，或直接输入你的问题。</p>
          <div class="qa-suggestions">
            <button
              v-for="item in suggestions"
              :key="item"
              type="button"
              class="qa-chip"
              @click="sendSuggestion(item)"
            >
              {{ item }}
            </button>
          </div>
        </div>

        <article v-for="turn in turns" :key="turn.id" class="qa-turn">
          <p class="qa-question">
            <span class="qa-question-text">{{ turn.question }}</span>
            <span class="qa-who">你</span>
          </p>

          <div
            v-if="turn.status === 'pending'"
            class="qa-answer qa-loading"
            role="status"
            aria-label="正在查找史料"
          >
            <Skeleton :lines="3" />
          </div>

          <div
            v-else-if="turn.status === 'error' && turn.error"
            class="qa-answer qa-error"
            role="alert"
          >
            <p class="qa-error-text">{{ turn.error.message }}</p>
            <button
              type="button"
              class="btn ghost small"
              :disabled="sending"
              @click="retryTurn(turn)"
            >
              重试
            </button>
          </div>

          <div
            v-else-if="turn.view"
            class="qa-answer"
            :class="{ 'qa-answer-fallback': turn.view.showGroundedFallback }"
          >
            <p v-if="turn.view.showDegradedNotice" class="qa-degraded" role="note">
              {{ turn.view.degradedNotice }}
            </p>

            <template v-if="turn.view.showGroundedFallback">
              <p class="qa-fallback-title">{{ turn.view.fallbackText }}。</p>
              <p class="qa-rewrite muted">{{ turn.view.rewriteHint }}</p>
            </template>

            <template v-else>
              <p class="qa-answer-text">{{ turn.view.answer }}</p>
              <section
                v-if="turn.view.citations.length"
                class="qa-citations"
                aria-label="引用史料"
              >
                <h3 class="qa-citations-title">引用史料</h3>
                <article
                  v-for="(citation, citationIndex) in turn.view.citations"
                  :key="citation.id ?? citationIndex"
                  class="qa-citation"
                >
                  <div class="qa-citation-head">
                    <span
                      class="qa-confidence"
                      :class="'qa-confidence-' + citation.confidence"
                    >
                      {{ confidenceLabel(citation.confidence) }}
                    </span>
                    <span class="muted qa-citation-label">参考史料</span>
                  </div>
                  <p class="qa-claim">{{ citation.claim }}</p>
                  <ul v-if="citation.sources?.length" class="qa-source-list">
                    <li
                      v-for="(source, sourceIndex) in citation.sources"
                      :key="source.url ?? source.title ?? sourceIndex"
                    >
                      <a
                        v-if="source.url"
                        :href="source.url"
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        {{ source.title || source.url }}
                      </a>
                      <span v-else>{{ source.title || '未命名来源' }}</span>
                      <span v-if="source.publisher" class="muted"> · {{ source.publisher }}</span>
                    </li>
                  </ul>
                  <p v-else class="muted qa-no-source">暂无来源</p>
                </article>
              </section>
            </template>
          </div>
        </article>
      </div>

      <form class="qa-composer" @submit.prevent="submit">
        <label class="qa-label" :for="inputId">输入你的问题</label>
        <textarea
          :id="inputId"
          ref="inputElement"
          v-model="question"
          class="qa-input"
          rows="2"
          :maxlength="PLACE_QA_MAX_LENGTH"
          placeholder="输入 2–120 字，例如这处地标的历史渊源"
          @keydown="onInputKeydown"
          @compositionstart="onCompositionStart"
          @compositionend="onCompositionEnd"
        />
        <div class="qa-composer-meta">
          <span
            class="qa-hint"
            :class="{ 'qa-hint-warn': check.message || turns.length >= PLACE_QA_MAX_ROUNDS }"
          >
            {{ hintText }}
          </span>
          <span class="qa-count">{{ countText }}</span>
        </div>
        <div class="qa-actions">
          <button
            v-if="turns.length"
            type="button"
            class="btn ghost small"
            @click="clearConversation"
          >
            清空对话
          </button>
          <button type="submit" class="btn primary small" :disabled="!submitAllowed">
            {{ sending ? '查找中…' : '发送问题' }}
          </button>
        </div>
      </form>
    </section>
  </div>
</template>

<style scoped>
.qa-layer {
  position: fixed;
  inset: 0;
  z-index: 90;
  display: flex;
  align-items: flex-end;
  justify-content: center;
}

.qa-backdrop {
  position: absolute;
  inset: 0;
  background: rgba(15, 23, 42, 0.56);
}

.qa-panel {
  position: relative;
  z-index: 1;
  display: flex;
  flex-direction: column;
  width: 100%;
  max-height: 85vh;
  overflow: hidden;
  color: var(--ink, #1f2937);
  background: var(--surface, #ffffff);
  border-radius: 20px 20px 0 0;
  box-shadow: 0 -18px 48px rgba(15, 23, 42, 0.24);
  outline: none;
}

.qa-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 16px 12px;
  border-bottom: 1px solid var(--line, #e2e8f0);
  background: var(--surface, #ffffff);
}

.qa-head-copy {
  min-width: 0;
}

.qa-kicker {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0 0 4px;
  color: var(--brand, #2f6f5e);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.04em;
}

.qa-title {
  margin: 0;
  font-size: 18px;
  line-height: 1.35;
}

.qa-subtitle {
  margin: 5px 0 0;
  color: var(--muted, #64748b);
  font-size: 12.5px;
  line-height: 1.5;
}

.qa-close {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  padding: 0;
  color: var(--muted, #64748b);
  font-size: 25px;
  line-height: 1;
  background: transparent;
  border: 0;
  border-radius: 999px;
  cursor: pointer;
}

.qa-close:hover {
  color: var(--ink, #1f2937);
  background: var(--bg, #f1f5f9);
}

.qa-thread {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  gap: 14px;
  min-height: 0;
  padding: 14px 16px 18px;
  overflow-y: auto;
  background: var(--bg, #f8fafc);
}

.qa-empty {
  margin: auto 0;
  padding: 8px 0;
  text-align: center;
}

.qa-empty-mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 42px;
  height: 42px;
  margin-bottom: 8px;
  color: var(--brand, #2f6f5e);
  background: var(--brand-soft, #e6f2ee);
  border-radius: 999px;
}

.qa-empty-title {
  margin: 0 0 12px;
  color: var(--muted, #64748b);
  font-size: 13.5px;
}

.qa-suggestions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
}

.qa-chip {
  padding: 7px 11px;
  color: var(--ink, #1f2937);
  font: inherit;
  font-size: 13px;
  line-height: 1.45;
  text-align: left;
  background: var(--surface, #ffffff);
  border: 1px solid var(--line, #dbe3ea);
  border-radius: 10px;
  cursor: pointer;
}

.qa-chip:hover {
  color: var(--brand, #2f6f5e);
  border-color: var(--brand, #2f6f5e);
  background: var(--brand-soft, #e6f2ee);
}

.qa-turn {
  min-width: 0;
}

.qa-question {
  display: flex;
  align-items: flex-start;
  justify-content: flex-end;
  gap: 8px;
  margin: 0 0 8px;
  font-size: 14px;
  line-height: 1.6;
}

.qa-question-text {
  max-width: 82%;
  padding: 8px 11px;
  color: #ffffff;
  background: var(--brand, #2f6f5e);
  border-radius: 14px 4px 14px 14px;
  overflow-wrap: anywhere;
}

.qa-who {
  flex: 0 0 auto;
  padding: 5px 7px;
  color: var(--brand, #2f6f5e);
  font-size: 11px;
  font-weight: 600;
  background: var(--brand-soft, #e6f2ee);
  border-radius: 8px;
}

.qa-answer {
  padding: 12px 13px;
  font-size: 14px;
  line-height: 1.72;
  background: var(--surface, #ffffff);
  border: 1px solid var(--line, #e2e8f0);
  border-radius: 4px 14px 14px 14px;
}

.qa-answer-fallback {
  background: var(--surface, #ffffff);
  border-style: dashed;
}

.qa-answer-text,
.qa-fallback-title {
  margin: 0;
  overflow-wrap: anywhere;
}

.qa-fallback-title {
  font-weight: 600;
}

.qa-rewrite {
  margin: 6px 0 0;
  font-size: 12.5px;
}

.qa-degraded {
  margin: 0 0 10px;
  padding: 7px 10px;
  color: #8a4b08;
  font-size: 12.5px;
  line-height: 1.5;
  background: #fff7e6;
  border-left: 3px solid #e69a28;
  border-radius: 0 8px 8px 0;
}

.qa-citations {
  margin-top: 12px;
  padding-top: 11px;
  border-top: 1px solid var(--line, #e2e8f0);
}

.qa-citations-title {
  margin: 0 0 8px;
  color: var(--muted, #64748b);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.03em;
}

.qa-citation {
  padding: 10px 11px;
  background: var(--bg, #f8fafc);
  border: 1px solid var(--line, #e2e8f0);
  border-radius: 10px;
}

.qa-citation + .qa-citation {
  margin-top: 8px;
}

.qa-citation-head {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-bottom: 5px;
}

.qa-confidence {
  display: inline-flex;
  align-items: center;
  padding: 1px 7px;
  font-size: 11px;
  font-weight: 600;
  border-radius: 999px;
}

.qa-confidence-verified {
  color: #17603a;
  background: #e2f6e9;
}

.qa-confidence-likely {
  color: #8a4b08;
  background: #fff1d6;
}

.qa-confidence-unverified {
  color: #64748b;
  background: #eef2f6;
}

.qa-citation-label {
  font-size: 11px;
}

.qa-claim {
  margin: 0 0 6px;
  font-size: 13px;
  line-height: 1.65;
}

.qa-source-list {
  margin: 0;
  padding-left: 17px;
  font-size: 12.5px;
  line-height: 1.65;
}

.qa-source-list a {
  color: var(--brand, #2f6f5e);
  font-weight: 500;
  text-decoration: underline;
  text-underline-offset: 2px;
}

.qa-no-source {
  margin: 0;
  font-size: 12px;
}

.qa-loading {
  min-height: 74px;
}

.qa-error {
  color: #a12a2a;
  background: #fff5f5;
  border-color: #fecaca;
}

.qa-error-text {
  margin: 0 0 9px;
}

.qa-composer {
  padding: 11px 16px calc(12px + env(safe-area-inset-bottom));
  background: var(--surface, #ffffff);
  border-top: 1px solid var(--line, #e2e8f0);
}

.qa-label {
  display: block;
  margin-bottom: 5px;
  color: var(--muted, #64748b);
  font-size: 12px;
  font-weight: 600;
}

.qa-input {
  box-sizing: border-box;
  width: 100%;
  min-height: 62px;
  max-height: 140px;
  padding: 9px 11px;
  color: inherit;
  font: inherit;
  font-size: 14px;
  line-height: 1.55;
  background: var(--surface, #ffffff);
  border: 1px solid var(--line, #cbd5e1);
  border-radius: 11px;
  resize: vertical;
}

.qa-input:focus {
  border-color: var(--brand, #2f6f5e);
  outline: 2px solid color-mix(in srgb, var(--brand, #2f6f5e) 22%, transparent);
  outline-offset: 1px;
}

.qa-input:disabled {
  background: var(--bg, #f8fafc);
  opacity: 0.75;
}

.qa-composer-meta {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  margin-top: 6px;
  color: var(--muted, #64748b);
  font-size: 12px;
  line-height: 1.4;
}

.qa-hint {
  min-width: 0;
}

.qa-hint-warn {
  color: #9a4a0a;
}

.qa-count {
  flex: 0 0 auto;
  font-variant-numeric: tabular-nums;
}

.qa-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 9px;
}

@media (min-width: 768px) {
  .qa-layer {
    align-items: stretch;
    justify-content: flex-end;
  }

  .qa-panel {
    width: 420px;
    max-width: 420px;
    height: 100vh;
    height: 100dvh;
    max-height: 100vh;
    border-radius: 20px 0 0 20px;
    box-shadow: -18px 0 48px rgba(15, 23, 42, 0.24);
  }
}
</style>
