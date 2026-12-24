<script setup lang="ts">
// 草稿状态与提交审核 · 任务卡 FE-06
import { computed, onMounted, ref } from 'vue'

import type { Schemas } from '@/api/types'
import { errorMessage as readError } from '@/api/adapters'
import { fetchMyDrafts, markNotificationRead, submitDraft, withdrawDraft } from '@/api/endpoints'
import RouteCover from '@/modules/route-cover/index.vue'
import { api } from '@/shared/api'
import { draftStateLabel, shortDate } from '@/shared/format'
import { isLoggedIn } from '@/shared/session'
import EmptyState from '@/shared/ui/EmptyState.vue'
import Modal from '@/shared/ui/Modal.vue'
import Skeleton from '@/shared/ui/Skeleton.vue'

import {
  canSubmit,
  canWithdraw,
  draftCostLabel,
  draftCoverUrl,
  latestReviewNotice,
  markSubmitted,
  markWithdrawn,
  nodeCountLabel,
  replaceNotification,
  stateTone,
  submitButtonLabel,
  type Draft,
  type DraftState,
} from './draft-state'

type RouteDraftDetail = Schemas['RouteDraftDetail']

const drafts = ref<Draft[]>([])
const loading = ref(true)
const listError = ref('')
const successText = ref('')
const notifications = ref<Schemas['Notification'][]>([])
const dismissedNoticeIds = ref<string[]>([])
const dismissedAnonymousNotice = ref(false)
const reviewNotice = computed(() => {
  const visible = notifications.value.filter((item) => {
    if (item.id) return !dismissedNoticeIds.value.includes(item.id)
    return !dismissedAnonymousNotice.value
  })
  return latestReviewNotice(visible, drafts.value)
})

const draftCovers = computed<Record<string, string | null>>(() =>
  Object.fromEntries(drafts.value.map((draft) => [draft.id, draftCoverUrl(draft)])),
)

const details = ref<Record<string, RouteDraftDetail>>({})
const detailLoading = ref<Record<string, boolean>>({})
const detailError = ref<Record<string, string>>({})
const expandedId = ref<string | null>(null)

const pendingDraft = ref<Draft | null>(null)
const pendingAction = ref<'submit' | 'withdraw'>('submit')
const submitting = ref(false)
const submitError = ref('')

const modalOpen = computed(() => pendingDraft.value !== null)
const modalTitle = computed(() => (pendingAction.value === 'submit' ? '提交审核' : '撤回投稿'))
const modalConfirmLabel = computed(() => {
  if (submitting.value) return pendingAction.value === 'submit' ? '提交中…' : '撤回中…'
  return pendingAction.value === 'submit' ? '确认提交' : '确认撤回'
})

function messageOf(error: unknown): string {
  return readError(error, '网络开小差了，稍后再试')
}

async function loadDrafts(quiet = false): Promise<void> {
  if (!quiet) loading.value = true
  listError.value = ''
  try {
    drafts.value = await fetchMyDrafts()
  } catch (error) {
    listError.value = messageOf(error)
  } finally {
    loading.value = false
  }
}

/** 退回理由没有独立端点，只能从通知里捞；捞不到就不展示，不能编。 */
async function loadReviewReason(): Promise<void> {
  try {
    const data = await api.get<{ items: Schemas['Notification'][] }>('/notifications')
    notifications.value = data.items ?? []
    dismissedNoticeIds.value = []
    dismissedAnonymousNotice.value = false
  } catch {
    notifications.value = []
  }
}

/** 关闭顶部退回/拒绝横幅并持久化标已读，避免切页重进后反复弹出同一条提醒。 */
async function dismissReviewNotice(): Promise<void> {
  const notice = reviewNotice.value
  if (!notice) return
  const target = notice.notificationId
    ? notifications.value.find((entry) => entry.id === notice.notificationId)
    : undefined

  if (notice.notificationId) {
    if (!dismissedNoticeIds.value.includes(notice.notificationId)) {
      dismissedNoticeIds.value = [...dismissedNoticeIds.value, notice.notificationId]
    }
  } else {
    dismissedAnonymousNotice.value = true
  }

  if (!target?.id) return
  try {
    const updated = await markNotificationRead(target)
    notifications.value = replaceNotification(notifications.value, { ...target, ...updated })
  } catch {
    // 标已读网络失败时不阻塞投稿操作；当前会话保持隐藏，下次进入若仍未读会再次提醒
  }
}

async function toggle(draft: Draft): Promise<void> {
  if (expandedId.value === draft.id) {
    expandedId.value = null
    return
  }
  expandedId.value = draft.id
  if (details.value[draft.id] || detailLoading.value[draft.id]) return

  detailLoading.value = { ...detailLoading.value, [draft.id]: true }
  detailError.value = { ...detailError.value, [draft.id]: '' }
  try {
    const detail = await api.get<RouteDraftDetail>(`/route-drafts/${draft.id}`)
    details.value = { ...details.value, [draft.id]: detail }
  } catch (error) {
    detailError.value = { ...detailError.value, [draft.id]: messageOf(error) }
  } finally {
    detailLoading.value = { ...detailLoading.value, [draft.id]: false }
  }
}

function openConfirm(draft: Draft): void {
  pendingDraft.value = draft
  pendingAction.value = 'submit'
  submitError.value = ''
}

function openWithdraw(draft: Draft): void {
  pendingDraft.value = draft
  pendingAction.value = 'withdraw'
  submitError.value = ''
}

function closeConfirm(): void {
  if (submitting.value) return
  pendingDraft.value = null
  submitError.value = ''
}

async function confirmAction(): Promise<void> {
  const draft = pendingDraft.value
  if (!draft || submitting.value) return

  submitting.value = true
  submitError.value = ''
  try {
    if (pendingAction.value === 'withdraw') {
      await withdrawDraft(draft.id)
      drafts.value = markWithdrawn(drafts.value, draft.id)
      successText.value = `「${draft.title}」已撤回，可以继续编辑`
    } else {
      // 422 节点不足、409 DRAFT_LOCKED 都以 error.message 呈现
      await submitDraft(draft.id)
      drafts.value = markSubmitted(drafts.value, draft.id)
      successText.value = `「${draft.title}」已提交，正在审核中`
    }
    pendingDraft.value = null
    await loadDrafts(true)
  } catch (error) {
    submitError.value = messageOf(error)
  } finally {
    submitting.value = false
  }
}

function stateOf(draft: Draft): DraftState {
  return draft.state
}

onMounted(() => {
  if (!isLoggedIn.value) {
    loading.value = false
    return
  }
  void loadDrafts()
  void loadReviewReason()
})
</script>

<template>
  <div>
    <div class="studio-head">
      <div class="studio-head-main">
        <h1>我的路线</h1>
        <p class="muted">草稿状态与提交审核</p>
      </div>
      <RouterLink v-if="isLoggedIn" class="btn ghost small" to="/authoring">去创作新草稿</RouterLink>
    </div>

    <div v-if="!isLoggedIn" class="card">
      <EmptyState title="登录后才能管理草稿" hint="草稿列表和提交审核都需要登录。">
        <RouterLink class="btn small" to="/login">去登录</RouterLink>
      </EmptyState>
    </div>

    <template v-else>
      <div v-if="successText" class="banner-success" role="status">
        <span>{{ successText }}</span>
        <button class="btn ghost small" type="button" @click="successText = ''">知道了</button>
      </div>

      <div v-if="reviewNotice" class="card reason-card">
        <div class="reason-head">
          <div class="row">
            <span class="badge state-changes">{{ reviewNotice.isRejected ? '已拒绝' : '已退回' }}</span>
            <span class="muted">
              <template v-if="reviewNotice.draftTitle">「{{ reviewNotice.draftTitle }}」</template>
              审核编辑的{{ reviewNotice.isRejected ? '拒绝' : '退回' }}理由
            </span>
          </div>
          <button class="btn ghost small" type="button" @click="dismissReviewNotice">知道了</button>
        </div>
        <p class="reason-text">{{ reviewNotice.reason }}</p>
      </div>

      <div v-if="loading" class="draft-grid">
        <div class="card"><Skeleton :lines="3" /></div>
        <div class="card"><Skeleton :lines="3" /></div>
      </div>

      <div v-else-if="listError && drafts.length === 0" class="card">
        <p class="error-text" role="alert">{{ listError }}</p>
        <button class="btn ghost small" type="button" @click="loadDrafts()">重试</button>
      </div>

      <EmptyState
        v-else-if="drafts.length === 0"
        title="还没有草稿"
        hint="去「创作」新建一条路线，攒够 2 个节点再回来提交。"
      />

      <div v-else>
        <p v-if="listError" class="error-text" role="alert">{{ listError }}</p>
        <div class="draft-grid">
          <article v-for="draft in drafts" :key="draft.id" class="card draft-card">
            <div class="draft-head">
              <RouteCover
                v-if="draftCovers[draft.id]"
                :id="draft.id"
                :title="draft.title"
                :tags="draft.theme_tags ?? []"
                :cover-url="draftCovers[draft.id]"
                class="draft-cover"
              />
              <h3 class="draft-title">{{ draft.title }}</h3>
              <span class="badge" :class="stateTone(stateOf(draft))">
                {{ draftStateLabel(draft.state) }}
              </span>
            </div>

            <p v-if="draft.summary" class="muted draft-summary">{{ draft.summary }}</p>
            <p class="muted draft-time num">更新于 {{ shortDate(draft.updated_at) }}</p>

            <div class="row actions">
              <button
                v-if="canSubmit(stateOf(draft))"
                class="btn small"
                type="button"
                @click="openConfirm(draft)"
              >
                提交审核
              </button>
              <button v-else class="btn small" type="button" disabled>
                {{ submitButtonLabel(stateOf(draft)) }}
              </button>
              <button
                v-if="canWithdraw(stateOf(draft))"
                class="btn ghost small"
                type="button"
                @click="openWithdraw(draft)"
              >
                撤回投稿
              </button>
              <RouterLink
                v-if="canSubmit(stateOf(draft))"
                class="btn ghost small"
                :to="`/authoring/${draft.id}`"
              >
                继续编辑
              </RouterLink>
              <button class="btn ghost small" type="button" @click="toggle(draft)">
                {{ expandedId === draft.id ? '收起' : '展开' }}
              </button>
            </div>

            <div v-if="expandedId === draft.id" class="detail">
              <Skeleton v-if="detailLoading[draft.id]" :lines="2" />
              <p v-else-if="detailError[draft.id]" class="error-text" role="alert">
                {{ detailError[draft.id] }}
              </p>
              <div v-else-if="details[draft.id]" class="detail-row num">
                <span>{{ nodeCountLabel(details[draft.id].nodes) }}</span>
                <span class="muted">费用区间</span>
                <strong>{{ draftCostLabel(details[draft.id].cost) }}</strong>
              </div>
            </div>
          </article>
        </div>
      </div>
    </template>

    <Modal :open="modalOpen" :title="modalTitle" @close="closeConfirm">
      <p v-if="pendingAction === 'submit'">提交后草稿会被锁定，审核通过前不能再修改，也不能再提交新版本。</p>
      <p v-else>撤回后草稿回到可编辑状态，审核任务同时取消，之后可以重新提交。</p>
      <p class="muted">{{ pendingDraft?.title }}</p>
      <p v-if="submitError" class="error-text" role="alert">{{ submitError }}</p>
      <template #footer>
        <button class="btn ghost" type="button" :disabled="submitting" @click="closeConfirm">
          再想想
        </button>
        <button class="btn" type="button" :disabled="submitting" @click="confirmAction">
          {{ modalConfirmLabel }}
        </button>
      </template>
    </Modal>
  </div>
</template>

<style scoped>
h1 {
  font-size: 19px;
}

.banner-success {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 12px;
  padding: 10px 14px;
  font-size: 13.5px;
  color: var(--ok);
  background: var(--ok-soft);
  border: 1px solid rgba(5, 150, 105, 0.28);
  border-radius: 12px;
}

.badge.state-editing {
  color: var(--amber);
  background: var(--amber-soft);
}

.badge.state-reviewing {
  color: var(--brand);
  background: var(--brand-soft);
}

.badge.state-approved {
  color: var(--ok);
  background: var(--ok-soft);
}

.badge.state-archived {
  color: var(--muted);
  background: #f1f5f9;
}

.badge.state-changes {
  color: var(--danger);
  background: var(--danger-soft);
}

.reason-card {
  border-color: rgba(217, 119, 6, 0.35);
  background: var(--amber-soft);
}

.reason-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.reason-text {
  margin: 8px 0 0;
  font-size: 13.5px;
  line-height: 1.6;
  color: var(--ink);
}

.draft-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}

@media (max-width: 760px) {
  .draft-grid {
    grid-template-columns: 1fr;
  }
}

.draft-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 0;
}

.draft-head {
  display: flex;
  align-items: flex-start;
  gap: 10px;
}

.draft-cover {
  width: 64px;
  height: 44px;
  border-radius: 8px;
  flex-shrink: 0;
}

.draft-title {
  flex: 1;
  margin: 0;
  font-size: 15px;
  line-height: 1.45;
}

.draft-summary,
.draft-time {
  margin: 0;
  line-height: 1.5;
}

.actions {
  flex-wrap: wrap;
  margin-top: auto;
  padding-top: 4px;
}

.detail {
  padding-top: 10px;
  border-top: 1px dashed var(--line);
}

.detail-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 13.5px;
}
</style>
