<script setup lang="ts">
// 审核后台：审核队列 / 文化线索核验 / 已发布路线（下线闭环） / 审计日志（仅管理员）
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'

import type { Schemas } from '@/api/types'
import { errorMessage as readError } from '@/api/adapters'
import {
  claimReviewTask,
  decideReviewTask,
  fetchAuditLogs,
  fetchPublications,
  fetchReviewTasks,
  fetchSubmission,
  publishSubmission,
  unpublishRoute,
} from '@/api/endpoints'
import ClueReviewPanel from '@/modules/clue-review/ClueReviewPanel.vue'
import DiffView from '@/modules/review-queue/diff-view.vue'
import ReviewQueue from '@/modules/review-queue/index.vue'
import { snapshotText, snapshotToText } from '@/modules/review-queue/diff'
import {
  canDecide,
  decisionBlockedReason,
  isPendingTask,
  reviewTaskStateLabel,
  type ReviewDecision,
} from '@/modules/review-queue/state'
import { notificationKindLabel, payloadText } from '@/pages/me/logic'
import { api } from '@/shared/api'
import { relativeTime, reviewActionLabel } from '@/shared/format'
import { canModerate, currentUser, isAdmin, isLoggedIn, logout, refreshMe } from '@/shared/session'
import EmptyState from '@/shared/ui/EmptyState.vue'
import Modal from '@/shared/ui/Modal.vue'
import Skeleton from '@/shared/ui/Skeleton.vue'

type AuditLog = Schemas['AuditLog']
type Notification = Schemas['Notification']
type PublicationState = NonNullable<Schemas['Publication']['state']>
type PublicationSummary = Schemas['PublicationSummary']
type ReviewTask = Schemas['ReviewTask']
type SubmissionDetail = Schemas['SubmissionDetail']

type AdminTab = 'queue' | 'clues' | 'publications' | 'audit'

const route = useRoute()
const router = useRouter()

function readAdminTab(raw: unknown): AdminTab {
  const value = Array.isArray(raw) ? raw[0] : raw
  if (value === 'clues' || value === 'publications' || value === 'audit') return value
  return 'queue'
}

function initialAdminTab(): AdminTab {
  const tab = readAdminTab(route.query.tab)
  return tab === 'audit' && !isAdmin.value ? 'queue' : tab
}

const activeTab = ref<AdminTab>(initialAdminTab())

const tasks = ref<ReviewTask[]>([])
const loading = ref(true)
const listError = ref('')
const busyId = ref<string | null>(null)
const notice = ref('')
/** 已发布成功的 submission_id：发布后按钮要立刻消失，否则重试必 409 */
const publishedSubmissionIds = ref<string[]>([])

const notices = ref<Notification[]>([])
const noticesLoading = ref(true)
const noticesError = ref('')

const activeTask = ref<ReviewTask | null>(null)
const submission = ref<SubmissionDetail | null>(null)
/** 任务 id → 「路线标题 · 作者」，让队列第一行是可读的标题而不是 UUID */
const labels = ref<Record<string, string>>({})
const detailLoading = ref(false)
const detailError = ref('')

const modalAction = ref<ReviewDecision | null>(null)
const note = ref('')
const actionError = ref('')
const submitting = ref(false)

/* ---------------- 已发布路线 Tab ---------------- */
const publications = ref<PublicationSummary[]>([])
const pubState = ref<'' | PublicationState>('PUBLISHED')
const pubCursor = ref<string | null>(null)
const pubLoading = ref(false)
const pubLoadingMore = ref(false)
const pubError = ref('')
const pubMoreError = ref('')
const pubLoaded = ref(false)

const unpubTarget = ref<PublicationSummary | null>(null)
const unpubReason = ref('')
const unpubError = ref('')
const unpublishing = ref(false)

/* ---------------- 审计日志 Tab（仅 admin） ---------------- */
const auditLogs = ref<AuditLog[]>([])
const auditFilter = reactive({ object_type: '', object_id: '' })
const appliedAuditFilter = reactive({ object_type: '', object_id: '' })
const auditCursor = ref<string | null>(null)
const auditLoading = ref(false)
const auditLoadingMore = ref(false)
const auditError = ref('')
const auditMoreError = ref('')
const auditLoaded = ref(false)

let detailSeq = 0
let pubSeq = 0
let auditSeq = 0

const AUDIT_OBJECT_TYPES = [
  { value: '', label: '全部对象' },
  { value: 'publication', label: '发布记录 (publication)' },
  { value: 'submission', label: '投稿 (submission)' },
  { value: 'review_task', label: '审核任务 (review_task)' },
  { value: 'route_draft', label: '路线草稿 (route_draft)' },
  { value: 'place_fact', label: '文化来源 (place_fact)' },
  { value: 'itinerary', label: '规划行程 (itinerary)' },
  { value: 'user', label: '用户账号 (user)' },
  { value: 'comment', label: '评论 (comment)' },
  { value: 'favorite', label: '收藏 (favorite)' },
]

const pendingTasks = computed(() => tasks.value.filter((task) => isPendingTask(task)))
const doneTasks = computed(() => tasks.value.filter((task) => !isPendingTask(task)))

const submissionTitle = computed(() => snapshotText(submission.value?.snapshot, 'title') || '未命名路线')
const authorName = computed(() => submission.value?.author?.username ?? '未知作者')
const previousContent = computed(() =>
  snapshotToText(submission.value?.previous_snapshot, submission.value?.place_names),
)
const currentContent = computed(() =>
  snapshotToText(submission.value?.snapshot, submission.value?.place_names),
)
const noteError = computed(() => decisionBlockedReason(modalAction.value, note.value))

const unpubReasonTrimmed = computed(() => unpubReason.value.trim())
const unpubReasonError = computed(() => {
  if (!unpubTarget.value) return ''
  const len = unpubReasonTrimmed.value.length
  if (len < 5) return '下线原因至少需要 5 个字'
  if (len > 500) return '下线原因不能超过 500 字'
  return ''
})

function errorMessage(error: unknown): string {
  return readError(error, '操作失败，请稍后重试')
}

function publicationStateLabel(state: PublicationState | undefined): string {
  if (state === 'PUBLISHED') return '已发布'
  if (state === 'UNPUBLISHED') return '已下线'
  if (state === 'ARCHIVED') return '已归档'
  return state ?? ''
}

function shortHash(value: string | null | undefined): string {
  if (!value) return '—'
  return value.slice(0, 12)
}

function syncTabQuery(tab: AdminTab): void {
  const current = readAdminTab(route.query.tab)
  if (current === tab && (tab !== 'queue' || route.query.tab === undefined)) return
  const query = { ...route.query }
  if (tab === 'queue') delete query.tab
  else query.tab = tab
  void router.replace({ path: route.path, query })
}

function switchTab(tab: AdminTab, syncUrl = true): void {
  if (tab === 'audit' && !isAdmin.value) return
  activeTab.value = tab
  if (syncUrl) syncTabQuery(tab)
  if (tab === 'publications' && !pubLoaded.value) {
    void loadPublications(true)
  }
  if (tab === 'audit' && !auditLoaded.value) {
    void loadAuditLogs(true)
  }
}

watch(
  () => route.query.tab,
  (value) => {
    const next = readAdminTab(value)
    if (next === activeTab.value) return
    if (next === 'audit' && !isAdmin.value) return
    switchTab(next, false)
  },
)

function upsert(task: ReviewTask): void {
  const index = tasks.value.findIndex((item) => item.id === task.id)
  if (index >= 0) tasks.value[index] = { ...tasks.value[index], ...task }
  else tasks.value = [task, ...tasks.value]
}

async function loadTasks(): Promise<void> {
  if (!canModerate.value) {
    loading.value = false
    return
  }
  loading.value = true
  listError.value = ''
  try {
    tasks.value = await fetchReviewTasks()
    await loadTaskLabels()
  } catch (error) {
    listError.value = errorMessage(error)
  } finally {
    loading.value = false
  }
}

async function loadTaskLabels(): Promise<void> {
  const pending = tasks.value.filter((task) => task.submission_id)
  const entries = await Promise.all(
    pending.map(async (task) => {
      try {
        const detail = await fetchSubmission(task.submission_id as string)
        const title = snapshotText(detail.snapshot, 'title') || '未命名路线'
        const author = detail.author?.username ?? '未知作者'
        if (detail.current_publication_id && task.submission_id) {
          if (!publishedSubmissionIds.value.includes(task.submission_id)) {
            publishedSubmissionIds.value = [...publishedSubmissionIds.value, task.submission_id]
          }
        }
        return [task.id ?? '', `${title} · ${author}`] as const
      } catch {
        return [task.id ?? '', ''] as const
      }
    }),
  )
  const next: Record<string, string> = { ...labels.value }
  for (const [id, label] of entries) {
    if (id && label) next[id] = label
  }
  labels.value = next
}

async function loadNotices(): Promise<void> {
  if (!isLoggedIn.value) {
    noticesLoading.value = false
    return
  }
  noticesLoading.value = true
  noticesError.value = ''
  try {
    const data = await api.get<{ items: Notification[] }>('/notifications?limit=20')
    notices.value = data.items ?? []
  } catch (error) {
    noticesError.value = errorMessage(error)
  } finally {
    noticesLoading.value = false
  }
}

async function loadPublications(reset = true): Promise<void> {
  if (!canModerate.value) return
  if (!reset && (!pubCursor.value || pubLoadingMore.value || pubLoading.value)) return
  const seq = ++pubSeq
  if (reset) {
    pubCursor.value = null
    pubLoading.value = true
    pubError.value = ''
    pubMoreError.value = ''
  } else {
    pubLoadingMore.value = true
    pubMoreError.value = ''
  }
  try {
    const page = await fetchPublications({
      state: pubState.value || undefined,
      cursor: reset ? undefined : (pubCursor.value ?? undefined),
      limit: 20,
    })
    if (seq !== pubSeq) return
    publications.value = reset ? page.items : [...publications.value, ...page.items]
    pubCursor.value = page.nextCursor
    pubLoaded.value = true
  } catch (error) {
    if (seq !== pubSeq) return
    if (reset) pubError.value = errorMessage(error)
    else pubMoreError.value = errorMessage(error)
  } finally {
    if (seq === pubSeq) {
      pubLoading.value = false
      pubLoadingMore.value = false
    }
  }
}

function openUnpublishModal(pub: PublicationSummary): void {
  unpubTarget.value = pub
  unpubReason.value = ''
  unpubError.value = ''
}

function closeUnpublishModal(): void {
  if (unpublishing.value) return
  unpubTarget.value = null
  unpubReason.value = ''
  unpubError.value = ''
}

async function confirmUnpublish(): Promise<void> {
  const target = unpubTarget.value
  if (!target?.id) return
  if (unpubReasonError.value) {
    unpubError.value = unpubReasonError.value
    return
  }
  unpublishing.value = true
  unpubError.value = ''
  try {
    const updated = await unpublishRoute(target.id, unpubReasonTrimmed.value)
    if (pubState.value === 'PUBLISHED') {
      publications.value = publications.value.filter((item) => item.id !== target.id)
    } else {
      publications.value = publications.value.map((item) =>
        item.id === target.id ? { ...item, ...updated } : item,
      )
    }
    notice.value = `已下线路线「${target.title}」，前台列表与详情已隐藏`
    unpubTarget.value = null
    unpubReason.value = ''
    auditLoaded.value = false
    // 同步刷新任务与已发布标记，保证切回「审核队列」后可重新发布该投稿
    publishedSubmissionIds.value = []
    void loadTaskLabels()
  } catch (error) {
    unpubError.value = errorMessage(error)
  } finally {
    unpublishing.value = false
  }
}

async function loadAuditLogs(reset = true): Promise<void> {
  if (!isAdmin.value) return
  if (!reset && (!auditCursor.value || auditLoadingMore.value || auditLoading.value)) return
  const seq = ++auditSeq
  if (reset) {
    auditCursor.value = null
    appliedAuditFilter.object_type = auditFilter.object_type
    appliedAuditFilter.object_id = auditFilter.object_id.trim()
    auditLoading.value = true
    auditError.value = ''
    auditMoreError.value = ''
  } else {
    auditLoadingMore.value = true
    auditMoreError.value = ''
  }
  try {
    const page = await fetchAuditLogs({
      object_type: appliedAuditFilter.object_type || undefined,
      object_id: appliedAuditFilter.object_id || undefined,
      cursor: reset ? undefined : (auditCursor.value ?? undefined),
      limit: 20,
    })
    if (seq !== auditSeq) return
    auditLogs.value = reset ? page.items : [...auditLogs.value, ...page.items]
    auditCursor.value = page.nextCursor
    auditLoaded.value = true
  } catch (error) {
    if (seq !== auditSeq) return
    if (reset) auditError.value = errorMessage(error)
    else auditMoreError.value = errorMessage(error)
  } finally {
    if (seq === auditSeq) {
      auditLoading.value = false
      auditLoadingMore.value = false
    }
  }
}

async function claim(taskId: string): Promise<void> {
  busyId.value = taskId
  listError.value = ''
  try {
    const claimed = await claimReviewTask(taskId)
    upsert(claimed)
    if (activeTask.value?.id === taskId) activeTask.value = { ...activeTask.value, ...claimed }
    notice.value = '已领取任务 ' + taskId
  } catch (error) {
    listError.value = errorMessage(error)
  } finally {
    busyId.value = null
  }
}

async function publish(task: ReviewTask): Promise<void> {
  const submissionId = task.submission_id
  if (!submissionId) return
  busyId.value = task.id ?? null
  listError.value = ''
  try {
    const detail = await fetchSubmission(submissionId)
    if (!detail.version_id || !detail.content_hash) {
      listError.value = '这条投稿没有版本号或内容 hash，无法发布'
      return
    }
    await publishSubmission(submissionId, {
      version_id: detail.version_id,
      content_hash: detail.content_hash,
    })
    if (!publishedSubmissionIds.value.includes(submissionId)) {
      publishedSubmissionIds.value = [...publishedSubmissionIds.value, submissionId]
    }
    pubLoaded.value = false
    auditLoaded.value = false
    notice.value = '已发布上线，发现页现在能看到它'
  } catch (error) {
    listError.value = errorMessage(error)
  } finally {
    busyId.value = null
  }
}

async function selectTask(task: ReviewTask): Promise<void> {
  const seq = ++detailSeq
  activeTask.value = task
  submission.value = null
  detailError.value = ''
  notice.value = ''
  const submissionId = task.submission_id
  if (!submissionId) {
    detailError.value = '该任务没有关联的提交'
    return
  }
  detailLoading.value = true
  try {
    const loaded = await fetchSubmission(submissionId)
    if (seq !== detailSeq) return
    submission.value = loaded
  } catch (error) {
    if (seq !== detailSeq) return
    detailError.value = errorMessage(error)
  } finally {
    if (seq === detailSeq) detailLoading.value = false
  }
}

async function switchToReviewerAccount(): Promise<void> {
  await logout()
  await router.push({ path: '/login', query: { redirect: '/admin' } })
}

function openModal(action: ReviewDecision): void {
  modalAction.value = action
  note.value = ''
  actionError.value = ''
}

function closeModal(): void {
  if (submitting.value) return
  modalAction.value = null
  note.value = ''
  actionError.value = ''
}

async function submitDecision(): Promise<void> {
  const task = activeTask.value
  const action = modalAction.value
  if (!task?.id || !action) return
  if (noteError.value) {
    actionError.value = noteError.value
    return
  }
  submitting.value = true
  actionError.value = ''
  try {
    const decided = await decideReviewTask(task.id, action, note.value)
    upsert({ ...task, ...decided, state: 'COMPLETED', completed_action: action })
    notice.value = '已' + reviewActionLabel(action) + '，任务 ' + task.id + ' 已完成'
    modalAction.value = null
    note.value = ''
    activeTask.value = null
    submission.value = null
    auditLoaded.value = false
  } catch (error) {
    actionError.value = errorMessage(error)
  } finally {
    submitting.value = false
  }
}

onMounted(async () => {
  await refreshMe()
  if (activeTab.value === 'audit' && !isAdmin.value) switchTab('queue')
  await Promise.all([loadTasks(), loadNotices()])
  if (activeTab.value === 'publications' && !pubLoaded.value) void loadPublications(true)
  if (activeTab.value === 'audit' && isAdmin.value && !auditLoaded.value) void loadAuditLogs(true)
})
</script>

<template>
  <div>
    <h2>审核后台</h2>
    <p class="muted">领取待审任务、核验文化线索、管理已发布路线下线与核查操作审计</p>

    <EmptyState v-if="!isLoggedIn" title="请先登录" hint="审核后台需要登录后才能使用">
      <RouterLink class="btn small" to="/login">去登录</RouterLink>
    </EmptyState>

    <EmptyState v-else-if="!canModerate" title="需要审核权限" hint="当前账号不是审核编辑，换一个身份再试">
      <button class="btn small" type="button" @click="switchToReviewerAccount">
        退出并切换审核编辑账号
      </button>
    </EmptyState>

    <template v-else>
      <div class="tabs" role="tablist" aria-label="审核后台视图">
        <button
          type="button"
          role="tab"
          class="tab"
          :class="{ active: activeTab === 'queue' }"
          :aria-selected="activeTab === 'queue'"
          @click="switchTab('queue')"
        >
          审核队列
        </button>
        <button
          type="button"
          role="tab"
          class="tab"
          :class="{ active: activeTab === 'clues' }"
          :aria-selected="activeTab === 'clues'"
          @click="switchTab('clues')"
        >
          文化线索核验
        </button>
        <button
          type="button"
          role="tab"
          class="tab"
          :class="{ active: activeTab === 'publications' }"
          :aria-selected="activeTab === 'publications'"
          @click="switchTab('publications')"
        >
          已发布路线
        </button>
        <button
          v-if="isAdmin"
          type="button"
          role="tab"
          class="tab"
          :class="{ active: activeTab === 'audit' }"
          :aria-selected="activeTab === 'audit'"
          @click="switchTab('audit')"
        >
          审计日志
        </button>
      </div>

      <p v-if="notice" class="ok-banner">{{ notice }}</p>

      <!-- Tab 1：审核队列 -->
      <template v-if="activeTab === 'queue'">
        <p v-if="listError" class="error-text">{{ listError }}</p>

        <div class="section-title">审核通知</div>
        <Skeleton v-if="noticesLoading" :lines="2" />
        <p v-else-if="noticesError" class="error-text">{{ noticesError }}</p>
        <EmptyState
          v-else-if="!notices.length"
          title="暂无审核通知"
          hint="路线审核有结果后，消息会出现在这里"
        />
        <ul v-else class="notice-list">
          <li v-for="item in notices" :key="item.id" class="card notice-card">
            <div class="row notice-head">
              <strong>{{ notificationKindLabel(item.type) }}</strong>
              <span class="muted">{{ relativeTime(item.created_at) }}</span>
            </div>
            <p v-if="payloadText(item.payload, 'title')" class="notice-title">
              {{ payloadText(item.payload, 'title') }}
            </p>
            <p v-if="payloadText(item.payload, 'reason')" class="notice-reason">
              理由：{{ payloadText(item.payload, 'reason') }}
            </p>
          </li>
        </ul>

        <Skeleton v-if="loading" :lines="4" />

        <template v-else>
          <div class="section-title">待审任务（{{ pendingTasks.length }}）</div>
          <EmptyState
            v-if="!pendingTasks.length"
            title="暂无待审任务"
            hint="用户提交后，任务会出现在这里"
          />
          <ReviewQueue
            v-else
            :tasks="pendingTasks"
            :labels="labels"
            :active-id="activeTask?.id ?? null"
            :busy-id="busyId"
            :published-submission-ids="publishedSubmissionIds"
            @select="selectTask"
            @claim="claim"
            @publish="publish"
          />

          <template v-if="activeTask">
            <div class="section-title">版本对照 · {{ submissionTitle }}</div>
            <div class="card">
              <p class="muted">
                作者 {{ authorName }} · 任务 <span class="mono">{{ activeTask.id }}</span> · 状态
                {{ reviewTaskStateLabel(activeTask.state) }}
              </p>
              <Skeleton v-if="detailLoading" :lines="6" />
              <p v-else-if="detailError" class="error-text">{{ detailError }}</p>
              <DiffView v-else :previous="previousContent" :current="currentContent" />
            </div>
            <div
              v-if="canDecide(activeTask, currentUser?.id) && !detailLoading && !detailError"
              class="row actions"
            >
              <button class="btn small" type="button" @click="openModal('approve')">通过</button>
              <button class="btn ghost small" type="button" @click="openModal('request_changes')">
                退回修改
              </button>
              <button class="btn ghost small" type="button" @click="openModal('reject')">
                拒绝
              </button>
            </div>
          </template>

          <div class="section-title">最近处理</div>
          <EmptyState v-if="!doneTasks.length" title="还没有处理记录" />
          <ReviewQueue
            v-else
            :tasks="doneTasks"
            :labels="labels"
            :busy-id="busyId"
            :published-submission-ids="publishedSubmissionIds"
            :active-id="activeTask?.id ?? null"
            @publish="publish"
            @select="selectTask"
          />
        </template>
      </template>

      <ClueReviewPanel v-else-if="activeTab === 'clues'" />

      <!-- Tab 3：已发布路线（下线闭环） -->
      <template v-else-if="activeTab === 'publications'">
        <div class="filter-bar">
          <div class="chips">
            <button
              type="button"
              class="chip"
              :class="{ active: pubState === 'PUBLISHED' }"
              @click="
                pubState = 'PUBLISHED';
                loadPublications(true)
              "
            >
              线上公开
            </button>
            <button
              type="button"
              class="chip"
              :class="{ active: pubState === 'UNPUBLISHED' }"
              @click="
                pubState = 'UNPUBLISHED';
                loadPublications(true)
              "
            >
              已下线
            </button>
            <button
              type="button"
              class="chip"
              :class="{ active: pubState === '' }"
              @click="
                pubState = '';
                loadPublications(true)
              "
            >
              全部
            </button>
          </div>
          <button class="btn ghost small" type="button" @click="loadPublications(true)">刷新</button>
        </div>

        <Skeleton v-if="pubLoading" :lines="4" />
        <p v-else-if="pubError" class="error-text">{{ pubError }}</p>
        <EmptyState
          v-else-if="!publications.length"
          title="暂无匹配的发布记录"
          hint="切换上方状态筛选或等待新路线审核发布"
        />
        <ul v-else class="pub-list">
          <li v-for="pub in publications" :key="pub.id" class="card pub-card">
            <div class="pub-head">
              <div>
                <RouterLink
                  v-if="pub.state === 'PUBLISHED' && pub.route_id"
                  class="pub-title"
                  :to="'/routes/' + pub.route_id"
                >
                  {{ pub.title || '未命名路线' }}
                </RouterLink>
                <strong v-else class="pub-title">{{ pub.title || '未命名路线' }}</strong>
                <div class="pub-meta muted">
                  <span class="badge">{{ pub.channel === 'official' ? '官方精选' : '用户投稿' }}</span>
                  <span class="badge">{{ publicationStateLabel(pub.state) }}</span>
                  <span v-if="pub.author?.username">作者：{{ pub.author.username }}</span>
                  <span v-if="pub.published_at">发布于 {{ relativeTime(pub.published_at) }}</span>
                </div>
              </div>
              <button
                v-if="pub.state === 'PUBLISHED'"
                type="button"
                class="btn ghost small danger-btn"
                @click="openUnpublishModal(pub)"
              >
                下线
              </button>
            </div>
            <p v-if="pub.unpublished_reason" class="notice-reason">
              下线原因：{{ pub.unpublished_reason }}
            </p>
          </li>
        </ul>

        <p v-if="pubMoreError" class="error-text">{{ pubMoreError }}</p>
        <div v-if="!pubLoading && pubCursor" class="more-row">
          <button
            type="button"
            class="btn ghost small"
            :disabled="pubLoadingMore"
            @click="loadPublications(false)"
          >
            {{ pubLoadingMore ? '加载中…' : '加载更多' }}
          </button>
        </div>
      </template>

      <!-- Tab 3：只追加审计日志（仅 admin） -->
      <template v-else-if="activeTab === 'audit' && isAdmin">
        <form class="card audit-filter" @submit.prevent="loadAuditLogs(true)">
          <label class="field">
            <span class="label">对象类型</span>
            <select v-model="auditFilter.object_type" class="select">
              <option v-for="opt in AUDIT_OBJECT_TYPES" :key="opt.value" :value="opt.value">
                {{ opt.label }}
              </option>
            </select>
          </label>
          <label class="field">
            <span class="label">对象编号（选填）</span>
            <input
              v-model="auditFilter.object_id"
              class="input"
              placeholder="输入精确 UUID 或对象 ID"
            />
          </label>
          <div class="row">
            <button class="btn small" type="submit" :disabled="auditLoading">查询</button>
            <button
              class="btn ghost small"
              type="button"
              @click="
                auditFilter.object_type = '';
                auditFilter.object_id = '';
                loadAuditLogs(true)
              "
            >
              重置
            </button>
          </div>
        </form>

        <Skeleton v-if="auditLoading" :lines="5" />
        <p v-else-if="auditError" class="error-text">{{ auditError }}</p>
        <EmptyState v-else-if="!auditLogs.length" title="暂无审计日志" hint="调整筛选条件后重试" />
        <ul v-else class="audit-list">
          <li v-for="log in auditLogs" :key="log.id" class="card audit-card">
            <div class="row notice-head">
              <span class="badge mono">{{ log.action }}</span>
              <span class="muted">{{ relativeTime(log.created_at) }}</span>
            </div>
            <p class="audit-meta">
              操作人：<strong>{{ log.actor?.username ?? log.actor?.id ?? '系统' }}</strong> · 对象：
              <span class="mono">{{ log.object_type }}:{{ log.object_id }}</span>
            </p>
            <p v-if="log.reason" class="notice-reason">理由：{{ log.reason }}</p>
            <p v-if="log.before_hash || log.after_hash" class="muted mono audit-hash">
              Hash：{{ shortHash(log.before_hash) }} → {{ shortHash(log.after_hash) }}
            </p>
          </li>
        </ul>

        <p v-if="auditMoreError" class="error-text">{{ auditMoreError }}</p>
        <div v-if="!auditLoading && auditCursor" class="more-row">
          <button
            type="button"
            class="btn ghost small"
            :disabled="auditLoadingMore"
            @click="loadAuditLogs(false)"
          >
            {{ auditLoadingMore ? '加载中…' : '加载更多' }}
          </button>
        </div>
      </template>
    </template>

    <!-- 审核决定弹窗 -->
    <Modal :open="modalAction === 'approve'" title="确认通过" @close="closeModal">
      <p class="muted">通过后这次提交进入发布流程，备注可以先留空。</p>
      <label class="field">
        <span class="label">备注（可空，填了就至少 10 字）</span>
        <textarea v-model="note" class="textarea" placeholder="例如：内容无误，可以发布" />
      </label>
      <p v-if="noteError" class="error-text">{{ noteError }}</p>
      <p v-if="actionError" class="error-text">{{ actionError }}</p>
      <template #footer>
        <button class="btn ghost small" type="button" @click="closeModal">取消</button>
        <button
          class="btn small"
          type="button"
          :disabled="!!noteError || submitting"
          @click="submitDecision"
        >
          {{ submitting ? '提交中…' : '确认通过' }}
        </button>
      </template>
    </Modal>

    <Modal :open="modalAction === 'request_changes'" title="退回修改" @close="closeModal">
      <label class="field">
        <span class="label">退回理由（必填）</span>
        <textarea v-model="note" class="textarea" placeholder="写清楚要改什么，作者会收到通知" />
      </label>
      <p v-if="noteError" class="error-text">{{ noteError }}</p>
      <p v-if="actionError" class="error-text">{{ actionError }}</p>
      <template #footer>
        <button class="btn ghost small" type="button" @click="closeModal">取消</button>
        <button
          class="btn small"
          type="button"
          :disabled="!!noteError || submitting"
          @click="submitDecision"
        >
          {{ submitting ? '提交中…' : '确认退回' }}
        </button>
      </template>
    </Modal>

    <Modal :open="modalAction === 'reject'" title="拒绝投稿" @close="closeModal">
      <p class="muted">拒绝是终态：草稿回到编辑状态，作者会收到带理由的通知。</p>
      <label class="field">
        <span class="label">拒绝理由（必填）</span>
        <textarea v-model="note" class="textarea" placeholder="写清楚为什么不通过，作者会收到通知" />
      </label>
      <p v-if="noteError" class="error-text">{{ noteError }}</p>
      <p v-if="actionError" class="error-text">{{ actionError }}</p>
      <template #footer>
        <button class="btn ghost small" type="button" @click="closeModal">取消</button>
        <button
          class="btn small"
          type="button"
          :disabled="!!noteError || submitting"
          @click="submitDecision"
        >
          {{ submitting ? '提交中…' : '确认拒绝' }}
        </button>
      </template>
    </Modal>

    <!-- 下线路线弹窗 -->
    <Modal :open="!!unpubTarget" title="确认下线路线" @close="closeUnpublishModal">
      <p v-if="unpubTarget" class="muted">
        即将下线「<strong>{{ unpubTarget.title }}</strong>」。下线后前台发现页立即隐藏，路线详情返回 404，操作写入审计日志。
      </p>
      <label class="field">
        <span class="label">下线原因（必填，5–500 字）</span>
        <textarea
          v-model="unpubReason"
          class="textarea"
          maxlength="500"
          placeholder="例如：景点临时闭馆整修，待恢复开放后重新发布"
        />
      </label>
      <p v-if="unpubReason && unpubReasonError" class="error-text">{{ unpubReasonError }}</p>
      <p v-if="unpubError" class="error-text">{{ unpubError }}</p>
      <template #footer>
        <button class="btn ghost small" type="button" @click="closeUnpublishModal">取消</button>
        <button
          class="btn small danger-btn"
          type="button"
          :disabled="!!unpubReasonError || unpublishing"
          @click="confirmUnpublish"
        >
          {{ unpublishing ? '下线中…' : '确认下线' }}
        </button>
      </template>
    </Modal>
  </div>
</template>

<style scoped>
.tabs {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px;
  margin: 12px 0 16px;
  padding: 4px;
  background: #e2e8f0;
  border-radius: 12px;
}

.tab {
  padding: 6px 14px;
  border-radius: 9px;
  border: none;
  background: transparent;
  color: var(--ink-2);
  font: inherit;
  font-size: 13.5px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 140ms ease, color 140ms ease, box-shadow 140ms ease;
}

.tab:hover {
  color: var(--ink);
}

.tab.active {
  background: var(--surface);
  color: var(--brand);
  font-weight: 600;
  box-shadow: var(--shadow-sm);
}

.ok-banner {
  margin: 0 0 12px;
  padding: 9px 14px;
  border-radius: 10px;
  background: var(--ok-soft);
  border: 1px solid rgba(5, 150, 105, 0.25);
  color: var(--ok);
  font-size: 13px;
  font-weight: 500;
}

.actions {
  margin: 6px 0 14px;
}

.notice-list,
.pub-list,
.audit-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.notice-list .card,
.pub-list .card,
.audit-list .card {
  margin-bottom: 0;
}

.notice-head {
  gap: 8px;
  justify-content: space-between;
  flex-wrap: wrap;
}

.notice-title,
.notice-reason,
.audit-meta,
.audit-hash {
  margin: 6px 0 0;
  font-size: 13.5px;
  overflow-wrap: anywhere;
}

.notice-reason {
  color: var(--amber);
  font-size: 13px;
}

.filter-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 12px;
}

.pub-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.pub-title {
  display: inline-block;
  font-weight: 600;
  font-size: 15px;
  color: var(--ink);
  text-decoration: none;
}

a.pub-title:hover {
  color: var(--brand);
  text-decoration: underline;
}

.pub-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 6px;
  font-size: 12.5px;
}

.danger-btn {
  border-color: rgba(220, 38, 38, 0.35);
  color: var(--danger);
}

button.btn.danger-btn {
  background: var(--danger);
  border-color: var(--danger);
  color: #fff;
}

button.btn.ghost.danger-btn {
  background: var(--surface);
  color: var(--danger);
}

button.btn.ghost.danger-btn:hover:not(:disabled) {
  background: var(--danger-soft);
  border-color: var(--danger);
}

.audit-filter {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  align-items: end;
  gap: 10px 14px;
  margin-bottom: 14px;
}

.audit-filter .field {
  margin-bottom: 0;
}

.audit-hash {
  font-size: 12px;
}

.more-row {
  margin-top: 12px;
  text-align: center;
}
</style>
