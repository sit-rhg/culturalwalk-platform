<script setup lang="ts">
// 任务卡 FE-09：用户名、简介、已发布路线 + 我的通知 + 退出登录
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import type { Schemas } from '@/api/types'

import { errorMessage as readError } from '@/api/adapters'
import {
  deletePlan as apiDeletePlan,
  fetchMyPlans,
  fetchUserProfile,
  markNotificationRead,
  updateMyBio,
} from '@/api/endpoints'
import { CITY_OPTIONS } from '@/modules/planner-form/plan-form'
import RouteCover from '@/modules/route-cover/index.vue'
import ForkConfirmModal from '@/modules/route-fork/ForkConfirmModal.vue'
import { useForkRoute } from '@/modules/route-fork/use-fork-route'
import { ApiError, api } from '@/shared/api'
import { relativeTime, shortDate } from '@/shared/format'
import { canModerate, isLoggedIn, logout, updateCachedUser } from '@/shared/session'
import EmptyState from '@/shared/ui/EmptyState.vue'
import Skeleton from '@/shared/ui/Skeleton.vue'

import {
  EMPTY_ROUTES,
  avatarInitial,
  bioText,
  isUnread,
  notificationKindLabel,
  payloadText,
  profileStats,
  roleLabel,
  routeMeta,
} from './logic'

type User = Schemas['User']
type UserProfile = Schemas['UserProfile']
type Notification = Schemas['Notification']
type Plan = Schemas['Plan']

const router = useRouter()

const {
  isOpen: forkOpen,
  submitting: forkSubmitting,
  errorText: forkError,
  isKeyReused: forkKeyReused,
  activeIsAuthor: forkIsAuthor,
  open: openForkDialog,
  close: closeForkDialog,
  confirm: confirmFork,
} = useForkRoute()

const loading = ref(false)
const needsLogin = ref(!isLoggedIn.value)
const errorText = ref('')
const actionError = ref('')
const me = ref<User | null>(null)
const profile = ref<UserProfile | null>(null)
const notifications = ref<Notification[]>([])
const plans = ref<Plan[]>([])
const deletingPlanId = ref<string | null>(null)
const markingId = ref<string | null>(null)
const loggingOut = ref(false)

/** 个人简介内联编辑（REQ-10） */
const editingBio = ref(false)
const bioDraft = ref('')
const savingBio = ref(false)
const bioError = ref('')
const bioNotice = ref('')

function openRevision(routeId: string): void {
  openForkDialog({ routeId, isAuthor: true })
}

const routeCards = computed(() =>
  (profile.value?.published_routes ?? []).map((route) => ({ route, meta: routeMeta(route) })),
)
const stats = computed(() => profileStats(profile.value))
const unreadCount = computed(() => notifications.value.filter(isUnread).length)
// 以服务端 /users/me 返回的最新 role 为准（缺省才回退本地缓存），避免角色升降级后显示错位
const showAdmin = computed(() => {
  const role = me.value?.role
  if (role) return role === 'admin' || role === 'editor'
  return canModerate.value
})

function describe(error: unknown, fallback: string): string {
  return readError(error, fallback)
}

function cityName(code: string | undefined): string {
  return CITY_OPTIONS.find((city) => city.value === code)?.label ?? code ?? ''
}

function planStateLabel(state: Plan['state'] | undefined): string {
  if (state === 'READY') return '已生成'
  if (state === 'GENERATING') return '生成中'
  if (state === 'FAILED') return '生成失败'
  return '草稿'
}

function budgetYuan(fen: number | undefined): string {
  if (fen == null) return '—'
  return '¥' + Math.round(fen / 100)
}

async function load(): Promise<void> {
  if (!isLoggedIn.value) {
    needsLogin.value = true
    return
  }
  loading.value = true
  errorText.value = ''
  try {
    const user = await api.get<User>('/users/me')
    me.value = user
    updateCachedUser(user)
    const [loadedProfile, loadedNotifications, loadedPlans] = await Promise.all([
      fetchUserProfile(user.id),
      api.get<{ items: Notification[] }>('/notifications?limit=20'),
      fetchMyPlans({ limit: 5 }).catch(() => ({ items: [] as Plan[], nextCursor: null })),
    ])
    if (loadedProfile) profile.value = loadedProfile
    notifications.value = loadedNotifications.items ?? []
    plans.value = loadedPlans.items ?? []
    needsLogin.value = false
  } catch (error) {
    // 令牌过期时后端回 401：退回未登录态，而不是甩一屏红字
    if (error instanceof ApiError && error.status === 401) needsLogin.value = true
    else errorText.value = describe(error, '加载失败，请稍后重试')
  } finally {
    loading.value = false
  }
}

async function markRead(item: Notification): Promise<void> {
  if (!item.id || markingId.value) return
  markingId.value = item.id
  actionError.value = ''
  try {
    // 接口返回 204 无 body，read_at 由 adapter 在本地补上
    const updated = await markNotificationRead(item)
    const index = notifications.value.findIndex((entry) => entry.id === item.id)
    if (index >= 0) notifications.value.splice(index, 1, updated)
  } catch (error) {
    actionError.value = describe(error, '标记失败，请重试')
  } finally {
    markingId.value = null
  }
}

async function removePlan(planId: string): Promise<void> {
  if (deletingPlanId.value) return
  deletingPlanId.value = planId
  actionError.value = ''
  try {
    await apiDeletePlan(planId)
    plans.value = plans.value.filter((item) => item.id !== planId)
  } catch (error) {
    actionError.value = describe(error, '删除行程失败，请重试')
  } finally {
    deletingPlanId.value = null
  }
}

function startEditBio(): void {
  bioDraft.value = me.value?.bio ?? ''
  bioError.value = ''
  bioNotice.value = ''
  editingBio.value = true
}

function cancelEditBio(): void {
  editingBio.value = false
  bioError.value = ''
}

async function saveBio(): Promise<void> {
  if (savingBio.value) return
  const cleaned = bioDraft.value.trim()
  if (cleaned.length > 200) {
    bioError.value = '个人简介不能超过 200 字'
    return
  }
  savingBio.value = true
  bioError.value = ''
  bioNotice.value = ''
  try {
    const updated = await updateMyBio(cleaned || null)
    me.value = updated
    if (profile.value) {
      profile.value = { ...profile.value, user: updated }
    }
    updateCachedUser(updated)
    editingBio.value = false
    bioNotice.value = '简介已更新'
  } catch (error) {
    bioError.value = describe(error, '保存简介失败，请重试')
  } finally {
    savingBio.value = false
  }
}

async function handleLogout(): Promise<void> {
  loggingOut.value = true
  await logout()
  await router.push('/login')
}

onMounted(load)
watch(isLoggedIn, (logged) => {
  if (!logged) {
    needsLogin.value = true
    me.value = null
    profile.value = null
    notifications.value = []
    plans.value = []
  }
})
</script>

<template>
  <div>
    <h1 class="page-title">我的主页</h1>

    <Skeleton v-if="loading" :lines="6" />

    <EmptyState
      v-else-if="needsLogin"
      title="登录后查看我的主页"
      hint="简介、已发布路线和审核通知都在这里"
    >
      <RouterLink class="btn small" to="/login">去登录</RouterLink>
    </EmptyState>

    <template v-else>
      <p v-if="errorText" class="error-text" role="alert">{{ errorText }}</p>

      <div class="me-top-grid">
        <div class="card profile-card">
          <div class="row">
            <div class="avatar" aria-hidden="true">{{ avatarInitial(me?.username) }}</div>
            <div class="who">
              <div class="row who-head">
                <strong class="name">{{ me?.username }}</strong>
                <span class="badge role-pill">{{ roleLabel(me?.role) }}</span>
                <button
                  v-if="!editingBio"
                  class="btn ghost small edit-bio-btn"
                  type="button"
                  @click="startEditBio"
                >
                  编辑简介
                </button>
              </div>
              <div v-if="editingBio" class="bio-editor">
                <textarea
                  v-model="bioDraft"
                  class="bio-input"
                  aria-label="个人简介"
                  rows="3"
                  maxlength="200"
                  placeholder="介绍一下你喜欢漫步的城市和主题（0–200 字，留空可清空）"
                ></textarea>
                <div class="row bio-actions">
                  <span class="muted num">{{ bioDraft.length }}/200</span>
                  <div class="row">
                    <button
                      class="btn small"
                      type="button"
                      :disabled="savingBio"
                      @click="saveBio"
                    >
                      {{ savingBio ? '保存中…' : '保存' }}
                    </button>
                    <button
                      class="btn ghost small"
                      type="button"
                      :disabled="savingBio"
                      @click="cancelEditBio"
                    >
                      取消
                    </button>
                  </div>
                </div>
                <p v-if="bioError" class="error-text" role="alert">{{ bioError }}</p>
              </div>
              <p v-else class="muted" :class="{ 'bio-empty': !me?.bio }">{{ bioText(me?.bio) }}</p>
              <p v-if="bioNotice" class="ok-text">{{ bioNotice }}</p>
            </div>
          </div>
          <div class="row joined-row">
            <p class="muted joined num">加入于 {{ shortDate(me?.created_at) }}</p>
            <RouterLink v-if="me?.id" class="public-link" :to="`/users/${me.id}`">
              查看我的公开主页 →
            </RouterLink>
          </div>
        </div>

        <div class="card stats num">
          <div class="stat">
            <strong>{{ stats.published }}</strong>
            <span class="muted">已发布路线</span>
          </div>
          <div v-if="profile?.comment_count != null" class="stat">
            <strong>{{ stats.comments }}</strong>
            <span class="muted">收到的评论</span>
          </div>
        </div>
      </div>

      <div class="me-columns">
        <div class="me-col">
          <h3 class="section-title">
            我的通知
            <span v-if="unreadCount" class="badge unread-badge num">{{ unreadCount }} 条未读</span>
          </h3>
          <p v-if="actionError" class="error-text" role="alert">{{ actionError }}</p>
          <EmptyState v-if="!notifications.length" title="还没有通知" hint="审核结果会在这里提醒你" />
          <ul v-else class="list">
            <li
              v-for="item in notifications"
              :key="item.id"
              class="card notice"
              :class="{ unread: isUnread(item) }"
            >
              <div class="row notice-head">
                <span v-if="isUnread(item)" class="dot" aria-label="未读" />
                <strong>{{ notificationKindLabel(item.type) }}</strong>
                <span class="muted">{{ relativeTime(item.created_at) }}</span>
              </div>
              <p v-if="payloadText(item.payload, 'title')" class="notice-title">
                {{ payloadText(item.payload, 'title') }}
              </p>
              <p v-if="payloadText(item.payload, 'reason')" class="notice-reason">
                理由：{{ payloadText(item.payload, 'reason') }}
              </p>
              <button
                v-if="isUnread(item)"
                class="btn ghost small"
                type="button"
                :disabled="markingId === item.id"
                @click="markRead(item)"
              >
                {{ markingId === item.id ? '处理中…' : '标为已读' }}
              </button>
              <span v-else class="muted read-flag">已读</span>
            </li>
          </ul>
        </div>

        <div class="me-col">
          <h3 class="section-title">
            我的行程
            <RouterLink v-if="plans.length" class="section-more" to="/planner">全部</RouterLink>
          </h3>
          <EmptyState v-if="!plans.length" title="还没有规划行程" hint="让四位助手帮你排一版文化漫游">
            <RouterLink class="btn small" to="/planner">去规划</RouterLink>
          </EmptyState>
          <ul v-else class="list">
            <li v-for="item in plans" :key="item.id" class="card plan-card">
              <div class="plan-main">
                <div class="row plan-head">
                  <strong class="num">{{ cityName(item.city) }} · {{ item.days }} 天 · {{ item.people }} 人</strong>
                  <span class="badge">{{ planStateLabel(item.state) }}</span>
                </div>
                <p class="muted plan-meta num">
                  预算 {{ budgetYuan(item.budget_total) }} · {{ relativeTime(item.created_at) }}
                </p>
              </div>
              <div class="row plan-actions">
                <RouterLink class="btn ghost small" :to="`/planner?planId=${item.id}`">查看</RouterLink>
                <button
                  class="btn ghost small"
                  type="button"
                  :disabled="deletingPlanId === item.id"
                  @click="removePlan(item.id)"
                >
                  {{ deletingPlanId === item.id ? '删除中…' : '删除' }}
                </button>
              </div>
            </li>
          </ul>

          <h3 class="section-title">已发布路线</h3>
          <EmptyState
            v-if="!routeCards.length"
            :title="EMPTY_ROUTES"
            hint="写一条路线，把走过的巷子留给别人"
          >
            <RouterLink class="btn small" to="/authoring">去创作</RouterLink>
          </EmptyState>
          <ul v-else class="list">
            <li v-for="card in routeCards" :key="card.route.id" class="card route-card">
              <RouterLink class="route-link route-media-row" :to="`/routes/${card.route.id}`">
                <RouteCover
                  :id="card.route.id"
                  :title="card.route.title"
                  :tags="card.route.theme_tags ?? []"
                  :cover-url="card.route.cover_url"
                  class="mini-route-cover"
                />
                <div class="route-copy">
                  <strong>{{ card.route.title }}</strong>
                  <p class="muted num">
                    {{ card.meta.duration }}<template v-if="card.route.cost != null"> · {{ card.meta.cost }}</template>
                  </p>
                  <p
                    v-if="card.route.comment_count != null || card.route.favorite_count != null"
                    class="muted num"
                  >
                    {{ card.meta.comments }} 条评论 · {{ card.meta.favorites }} 次收藏
                  </p>
                </div>
              </RouterLink>
              <div class="route-actions">
                <button
                  class="btn ghost small"
                  type="button"
                  :aria-label="`修订新版：${card.route.title}`"
                  @click="openRevision(card.route.id)"
                >
                  修订新版
                </button>
              </div>
            </li>
          </ul>
        </div>
      </div>

      <div class="account-foot">
        <RouterLink v-if="showAdmin" class="btn ghost admin-entry" to="/admin">审核队列</RouterLink>
        <button class="btn ghost logout" type="button" :disabled="loggingOut" @click="handleLogout">
          {{ loggingOut ? '退出中…' : '退出登录' }}
        </button>
      </div>
    </template>

    <ForkConfirmModal
      :open="forkOpen"
      :is-author="forkIsAuthor"
      :submitting="forkSubmitting"
      :error="forkError"
      :key-reused="forkKeyReused"
      @close="closeForkDialog"
      @confirm="confirmFork"
    />
  </div>
</template>

<style scoped>
h1 {
  font-size: 19px;
}

.page-title {
  margin: 0 0 12px;
}

.me-top-grid {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(0, 1fr);
  gap: 14px;
  align-items: stretch;
}

.me-columns {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.15fr);
  gap: 18px;
  align-items: start;
}

.me-col {
  min-width: 0;
}

@media (max-width: 900px) {
  .me-top-grid,
  .me-columns {
    grid-template-columns: 1fr;
  }
}

.profile-card,
.stats {
  margin-bottom: 0;
}

.avatar {
  flex: 0 0 auto;
  width: 52px;
  height: 52px;
  border-radius: 50%;
  background: linear-gradient(135deg, var(--brand), var(--night));
  color: #fff;
  font-size: 20px;
  font-weight: 600;
  display: flex;
  align-items: center;
  justify-content: center;
}

.who {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  flex: 1;
}

.who-head {
  gap: 8px;
  flex-wrap: wrap;
}

.role-pill,
.unread-badge {
  background: var(--brand-soft);
  color: var(--brand);
}

.edit-bio-btn {
  margin-left: auto;
}

.bio-editor {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 4px;
}

.bio-input {
  width: 100%;
  box-sizing: border-box;
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 8px 10px;
  font: inherit;
  resize: vertical;
}

.bio-input:focus {
  outline: none;
  border-color: var(--brand);
  box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.18);
}

.bio-actions {
  justify-content: space-between;
  align-items: center;
}

.ok-text {
  color: var(--ok);
  font-size: 13px;
}

.joined-row {
  margin-top: 12px;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.public-link {
  font-size: 13px;
  font-weight: 500;
  color: var(--brand);
}

.name {
  font-size: 16px;
}

.who p {
  margin: 0;
}

.bio-empty {
  color: var(--muted);
  font-style: italic;
}

.joined {
  margin: 0;
}

.stats {
  display: grid;
  grid-template-columns: 1fr 1fr;
  align-items: center;
  text-align: center;
}

.stat {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.stat strong {
  font-size: 22px;
  color: var(--brand);
}

.section-title .badge {
  margin-left: 6px;
  vertical-align: middle;
}

.list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.notice-head {
  gap: 8px;
}

.dot {
  flex: 0 0 auto;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--brand);
}

.notice.unread {
  border-color: rgba(37, 99, 235, 0.35);
  background: var(--brand-soft);
}

.notice-title,
.notice-reason {
  margin: 8px 0 0;
  font-size: 13.5px;
}

.notice-reason {
  color: var(--brand);
  font-size: 13px;
}

.notice .btn {
  margin-top: 10px;
}

.read-flag {
  display: inline-block;
  margin-top: 10px;
}

.route-actions {
  display: flex;
  justify-content: flex-end;
  margin-top: 10px;
}

.route-link {
  display: block;
}

.route-media-row {
  display: flex;
  align-items: center;
  gap: 12px;
}

.mini-route-cover {
  width: 92px;
  height: 64px;
  border-radius: 9px;
  flex-shrink: 0;
}

.route-copy {
  min-width: 0;
  flex: 1;
}

.route-link p {
  margin: 6px 0 0;
}

.section-more {
  margin-left: 8px;
  font-size: 13px;
  font-weight: 500;
  color: var(--brand);
}

.plan-card {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.plan-main {
  min-width: 0;
}

.plan-head {
  gap: 8px;
  flex-wrap: wrap;
}

.plan-meta {
  margin: 4px 0 0;
  font-size: 13px;
}

.plan-actions {
  gap: 6px;
}

.account-foot {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 18px;
  padding-top: 14px;
  border-top: 1px solid var(--line);
}
</style>
