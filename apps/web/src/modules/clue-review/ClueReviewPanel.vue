<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import { errorMessage } from '@/api/adapters'
import type { PlaceFactModerationInput, PendingPlaceFact } from '@/api/adapters'
import { fetchPendingFacts, moderatePlaceFact } from '@/api/endpoints'
import { confidenceLabel, relativeTime } from '@/shared/format'
import EmptyState from '@/shared/ui/EmptyState.vue'
import Modal from '@/shared/ui/Modal.vue'
import Skeleton from '@/shared/ui/Skeleton.vue'

import {
  CLUE_STATUS_OPTIONS,
  MAX_QUERY_LENGTH,
  MAX_REJECT_REASON_LENGTH,
  MAX_VERIFY_NOTE_LENGTH,
  MIN_REJECT_REASON_LENGTH,
  NO_SOURCE_VERIFIED_HINT,
  SEARCH_DEBOUNCE_MS,
  buildApproveInput,
  buildRejectInput,
  clueCountText,
  createRequestGuard,
  defaultApproveTarget,
  emptyTitle,
  isApproveTargetDisabled,
  limitQueryInput,
  rejectReasonError,
  removeClue,
  searchQuery,
  sourceHref,
  sourceLinkLabel,
  statusLabel,
  verifyNoteError,
  type ApproveTarget,
  type ClueStatus,
} from './logic'

type ModalAction = 'approve' | 'reject'

const status = ref<ClueStatus>('pending')
const query = ref('')
const appliedQuery = ref('')
const items = ref<PendingPlaceFact[]>([])
const nextCursor = ref<string | null>(null)
const loading = ref(true)
const loadingMore = ref(false)
const listError = ref('')
const moreError = ref('')
const notice = ref('')

const guard = createRequestGuard()
let queryTimer: ReturnType<typeof setTimeout> | null = null

const countText = computed(() => clueCountText(items.value.length))
const emptyStateTitle = computed(() => emptyTitle(status.value))

const modalAction = ref<ModalAction | null>(null)
const activeFact = ref<PendingPlaceFact | null>(null)
const approveTarget = ref<ApproveTarget>('likely')
const verifyNote = ref('')
const rejectReason = ref('')
const rejectTouched = ref(false)
const modalError = ref('')
const submitting = ref(false)

const modalOpen = computed(() => modalAction.value !== null && activeFact.value !== null)
const modalTitle = computed(() => (modalAction.value === 'approve' ? '通过升格' : '驳回线索'))
const approveNoteError = computed(() => verifyNoteError(verifyNote.value))
const rejectError = computed(() => rejectReasonError(rejectReason.value))
const verifyTargetDisabled = computed(() =>
  activeFact.value ? isApproveTargetDisabled(activeFact.value, approveTarget.value) : false,
)
const submitDisabled = computed(() => {
  if (!activeFact.value || submitting.value) return true
  if (modalAction.value === 'approve') {
    return verifyTargetDisabled.value || approveNoteError.value !== ''
  }
  return rejectError.value !== ''
})

function clearQueryTimer(): void {
  if (queryTimer) {
    clearTimeout(queryTimer)
    queryTimer = null
  }
}

async function load(reset: boolean): Promise<void> {
  if (!reset && !nextCursor.value) return
  const sequence = guard.next()
  if (reset) {
    loading.value = true
    loadingMore.value = false
    listError.value = ''
    moreError.value = ''
  } else {
    loadingMore.value = true
    moreError.value = ''
  }

  try {
    const page = await fetchPendingFacts({
      status: status.value,
      q: appliedQuery.value || undefined,
      cursor: reset ? undefined : (nextCursor.value ?? undefined),
      limit: 20,
    })
    if (!guard.isCurrent(sequence)) return
    items.value = reset ? page.items : [...items.value, ...page.items]
    nextCursor.value = page.nextCursor
  } catch (error) {
    if (!guard.isCurrent(sequence)) return
    const message = errorMessage(error, '线索加载失败，请稍后重试')
    if (reset) listError.value = message
    else moreError.value = message
  } finally {
    if (guard.isCurrent(sequence)) {
      loading.value = false
      loadingMore.value = false
    }
  }
}

function selectStatus(next: ClueStatus): void {
  if (next === status.value) return
  clearQueryTimer()
  status.value = next
  notice.value = ''
  appliedQuery.value = searchQuery(query.value)
  nextCursor.value = null
  items.value = []
  void load(true)
}

function onQueryInput(event: Event): void {
  const input = event.target as HTMLInputElement
  const limited = limitQueryInput(input.value)
  if (input.value !== limited) input.value = limited
  query.value = limited
  clearQueryTimer()
  queryTimer = setTimeout(() => {
    queryTimer = null
    const nextQuery = searchQuery(query.value)
    if (nextQuery === appliedQuery.value) return
    appliedQuery.value = nextQuery
    nextCursor.value = null
    void load(true)
  }, SEARCH_DEBOUNCE_MS)
}

function openApprove(fact: PendingPlaceFact): void {
  activeFact.value = fact
  modalAction.value = 'approve'
  approveTarget.value = defaultApproveTarget(fact)
  verifyNote.value = ''
  rejectReason.value = ''
  rejectTouched.value = false
  modalError.value = ''
}

function openReject(fact: PendingPlaceFact): void {
  activeFact.value = fact
  modalAction.value = 'reject'
  approveTarget.value = defaultApproveTarget(fact)
  verifyNote.value = ''
  rejectReason.value = ''
  rejectTouched.value = false
  modalError.value = ''
}

function closeModal(): void {
  if (submitting.value) return
  modalAction.value = null
  activeFact.value = null
  modalError.value = ''
}

async function submitModeration(): Promise<void> {
  const fact = activeFact.value
  const action = modalAction.value
  if (!fact || !action || submitting.value) return

  let input: PlaceFactModerationInput
  if (action === 'approve') {
    if (isApproveTargetDisabled(fact, approveTarget.value)) {
      modalError.value = NO_SOURCE_VERIFIED_HINT
      return
    }
    const noteError = verifyNoteError(verifyNote.value)
    if (noteError) {
      modalError.value = noteError
      return
    }
    input = buildApproveInput(approveTarget.value, verifyNote.value)
  } else {
    rejectTouched.value = true
    const reasonError = rejectReasonError(rejectReason.value)
    if (reasonError) {
      modalError.value = reasonError
      return
    }
    input = buildRejectInput(rejectReason.value)
  }

  submitting.value = true
  modalError.value = ''
  try {
    await moderatePlaceFact(fact.place_id, fact.fact_id, input)
    items.value = removeClue(items.value, fact.fact_id)
    notice.value =
      action === 'approve'
        ? `已通过并设为「${confidenceLabel(approveTarget.value)}」`
        : '已驳回该线索'
    modalAction.value = null
    activeFact.value = null
  } catch (error) {
    modalError.value = errorMessage(error, '提交失败，请稍后重试')
  } finally {
    submitting.value = false
  }
}

onMounted(() => {
  void load(true)
})

onBeforeUnmount(() => {
  clearQueryTimer()
})
</script>

<template>
  <section class="clue-review" aria-labelledby="clue-review-heading">
    <div class="clue-head">
      <div>
        <div id="clue-review-heading" class="section-title">文化线索核验</div>
        <p class="muted">核验用户投稿的文化线索；通过后升格为较可信或已核实，驳回需写明理由。</p>
      </div>
      <span class="badge" data-testid="clue-count">{{ countText }}</span>
    </div>

    <div class="clue-toolbar">
      <div class="clue-segments" role="group" aria-label="线索状态筛选">
        <button
          v-for="option in CLUE_STATUS_OPTIONS"
          :key="option.value"
          type="button"
          class="segment"
          :class="{ active: status === option.value }"
          :aria-pressed="status === option.value"
          @click="selectStatus(option.value)"
        >
          {{ option.label }}
        </button>
      </div>

      <label class="clue-search">
        <span class="label">关键词</span>
        <input
          class="input"
          type="search"
          :value="query"
          :maxlength="MAX_QUERY_LENGTH"
          placeholder="地点 / 线索正文 / 来源 / 提交人"
          @input="onQueryInput"
        />
      </label>
    </div>
    <p class="muted clue-query-hint">
      输入停顿 {{ SEARCH_DEBOUNCE_MS }}ms 后查询，最多 {{ MAX_QUERY_LENGTH }} 字
      <span v-if="query.length >= MAX_QUERY_LENGTH">（已到上限）</span>
    </p>

    <p v-if="notice" class="ok-banner" role="status">{{ notice }}</p>
    <p v-if="listError" class="error-text" role="alert">{{ listError }}</p>

    <Skeleton v-if="loading" :lines="5" />
    <EmptyState
      v-else-if="!items.length"
      :title="emptyStateTitle"
      hint="调整状态或关键词后再试"
    />

    <ul v-else class="clue-list">
      <li v-for="item in items" :key="item.fact_id" class="card clue-card">
        <div class="clue-card-head">
          <div class="clue-place">
            <strong>{{ item.place_name || '未命名地点' }}</strong>
            <span class="badge">{{ item.topic || '未分类' }}</span>
          </div>
          <div class="clue-badges">
            <span class="badge status-badge" :class="'status-' + status">{{ statusLabel(status) }}</span>
            <span class="badge">{{ confidenceLabel(item.confidence) }}</span>
          </div>
        </div>

        <p class="clue-claim">{{ item.claim }}</p>

        <div class="clue-source">
          <span class="label">来源</span>
          <template v-if="item.source">
            <a
              v-if="sourceHref(item.source)"
              :href="sourceHref(item.source)"
              target="_blank"
              rel="noopener noreferrer"
            >
              {{ sourceLinkLabel(item.source) }}
            </a>
            <span v-else>{{ sourceLinkLabel(item.source) }}</span>
            <span v-if="item.source.publisher" class="muted">· {{ item.source.publisher }}</span>
          </template>
          <span v-else class="no-source">无权威来源</span>
        </div>

        <div class="clue-meta muted">
          <span>提交人：{{ item.submitted_by || '匿名提交' }}</span>
          <span>
            更新时间：
            <time :datetime="item.updated_at" :title="item.updated_at">
              {{ relativeTime(item.updated_at) || item.updated_at }}
            </time>
          </span>
        </div>

        <p v-if="item.review_note" class="clue-history">核验说明：{{ item.review_note }}</p>
        <p v-if="item.reject_reason" class="clue-history reject">
          驳回理由：{{ item.reject_reason }}
        </p>

        <div v-if="status === 'pending'" class="clue-actions">
          <button class="btn small" type="button" @click="openApprove(item)">通过升格</button>
          <button class="btn ghost small" type="button" @click="openReject(item)">驳回</button>
        </div>
      </li>
    </ul>

    <p v-if="moreError" class="error-text" role="alert">{{ moreError }}</p>
    <div v-if="!loading && nextCursor" class="clue-more">
      <button class="btn ghost small" type="button" :disabled="loadingMore" @click="load(false)">
        {{ loadingMore ? '加载中…' : '加载更多' }}
      </button>
    </div>

    <Modal :open="modalOpen" :title="modalTitle" @close="closeModal">
      <template v-if="activeFact">
        <p class="clue-modal-claim">{{ activeFact.claim }}</p>
        <p class="muted">地点：{{ activeFact.place_name }}</p>

        <template v-if="modalAction === 'approve'">
          <div class="field">
            <span class="label">升格为</span>
            <div class="clue-radios">
              <label class="clue-radio">
                <input
                  v-model="approveTarget"
                  type="radio"
                  value="verified"
                  :disabled="isApproveTargetDisabled(activeFact, 'verified')"
                />
                <span>已核实 (verified)</span>
              </label>
              <label class="clue-radio">
                <input v-model="approveTarget" type="radio" value="likely" />
                <span>较可信 (likely)</span>
              </label>
            </div>
          </div>
          <p
            v-if="!activeFact.source || isApproveTargetDisabled(activeFact, 'verified')"
            class="clue-hint"
          >
            {{ NO_SOURCE_VERIFIED_HINT }}
          </p>
          <label class="field">
            <span class="label">核验说明（可空，最多 {{ MAX_VERIFY_NOTE_LENGTH }} 字）</span>
            <textarea
              v-model="verifyNote"
              class="textarea"
              :maxlength="MAX_VERIFY_NOTE_LENGTH"
              placeholder="写清核验依据或后续补充要求"
            />
          </label>
          <p class="muted clue-counter">{{ verifyNote.trim().length }}/{{ MAX_VERIFY_NOTE_LENGTH }}</p>
          <p v-if="approveNoteError" class="error-text">{{ approveNoteError }}</p>
        </template>

        <template v-else>
          <label class="field">
            <span class="label">
              驳回理由（必填，{{ MIN_REJECT_REASON_LENGTH }}–{{ MAX_REJECT_REASON_LENGTH }} 字）
            </span>
            <textarea
              v-model="rejectReason"
              class="textarea"
              :maxlength="MAX_REJECT_REASON_LENGTH"
              placeholder="写明为什么不能采用这条线索"
              @blur="rejectTouched = true"
              @input="rejectTouched = true"
            />
          </label>
          <p class="muted clue-counter">
            {{ rejectReason.trim().length }}/{{ MAX_REJECT_REASON_LENGTH }}
          </p>
          <p v-if="rejectTouched && rejectError" class="error-text">{{ rejectError }}</p>
        </template>

        <p v-if="modalError" class="error-text" role="alert">{{ modalError }}</p>
      </template>

      <template #footer>
        <button class="btn ghost small" type="button" :disabled="submitting" @click="closeModal">
          取消
        </button>
        <button
          class="btn small"
          type="button"
          :disabled="submitDisabled"
          @click="submitModeration"
        >
          {{ submitting ? '提交中…' : modalAction === 'approve' ? '确认通过' : '确认驳回' }}
        </button>
      </template>
    </Modal>
  </section>
</template>

<style scoped>
.clue-review {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.clue-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
}

.clue-head .section-title {
  margin-bottom: 4px;
}

.clue-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 12px;
}

.clue-segments {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 4px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--surface);
}

.segment {
  border: 0;
  border-radius: 7px;
  padding: 7px 10px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}

.segment.active {
  background: var(--ink);
  color: #ffffff;
}

.clue-search {
  display: flex;
  flex-direction: column;
  gap: 4px;
  flex: 1 1 260px;
}

.clue-query-hint {
  margin: -4px 0 0;
  font-size: 12px;
}

.clue-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.clue-card {
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.clue-card-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 10px;
  flex-wrap: wrap;
}

.clue-place,
.clue-badges {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.clue-claim {
  margin: 0;
  line-height: 1.6;
  color: var(--ink);
}

.clue-source {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  font-size: 13px;
}

.clue-source a {
  color: var(--brand);
  text-decoration: underline;
  text-underline-offset: 2px;
}

.no-source {
  color: var(--amber);
  font-weight: 600;
}

.clue-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  font-size: 12px;
}

.clue-history {
  margin: 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--bg);
  font-size: 13px;
}

.clue-history.reject {
  color: var(--danger);
}

.clue-actions {
  display: flex;
  gap: 8px;
}

.clue-more {
  display: flex;
  justify-content: center;
}

.clue-modal-claim {
  margin: 0 0 4px;
  font-weight: 600;
  line-height: 1.6;
}

.clue-radios {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 4px;
}

.clue-radio {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
}

.clue-hint {
  margin: 8px 0 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--amber-soft);
  color: #8a4b00;
  font-size: 13px;
}

.clue-counter {
  margin: 4px 0 0;
  text-align: right;
  font-size: 12px;
}
</style>
