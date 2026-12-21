<script setup lang="ts">
// 公开作者主页（REQ-10）：无需登录即可浏览作者简介与已发布路线
import { computed, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'

import type { Schemas } from '@/api/types'
import { errorMessage as readError } from '@/api/adapters'
import { fetchUserProfile } from '@/api/endpoints'
import { ApiError } from '@/shared/api'
import { resolveRouteCover } from '@/shared/demo-photos'
import { shortDate } from '@/shared/format'
import EmptyState from '@/shared/ui/EmptyState.vue'
import Skeleton from '@/shared/ui/Skeleton.vue'

import {
  EMPTY_ROUTES,
  avatarInitial,
  bioText,
  profileStats,
  roleLabel,
  routeMeta,
} from '@/pages/me/logic'

type UserProfile = Schemas['UserProfile']

const route = useRoute()

const userId = computed(() => {
  const raw = route.params.id
  return Array.isArray(raw) ? (raw[0] ?? '') : String(raw ?? '')
})

const loading = ref(true)
const errorText = ref('')
const notFound = ref(false)
const profile = ref<UserProfile | null>(null)
const brokenCovers = ref<Record<string, boolean>>({})
let loadSeq = 0

function markCoverBroken(routeId: string): void {
  if (!brokenCovers.value[routeId]) {
    brokenCovers.value = { ...brokenCovers.value, [routeId]: true }
  }
}

const stats = computed(() => profileStats(profile.value))
const routeCards = computed(() =>
  (profile.value?.published_routes ?? []).map((item) => ({ route: item, meta: routeMeta(item) })),
)

async function load(): Promise<void> {
  const seq = ++loadSeq
  const id = userId.value.trim()
  loading.value = true
  errorText.value = ''
  notFound.value = false
  if (!id) {
    profile.value = null
    notFound.value = true
    errorText.value = '用户不存在'
    loading.value = false
    return
  }
  try {
    const loaded = await fetchUserProfile(id)
    if (seq !== loadSeq) return
    profile.value = loaded
  } catch (error) {
    if (seq !== loadSeq) return
    profile.value = null
    notFound.value = error instanceof ApiError && error.status === 404
    errorText.value = readError(error, '加载作者主页失败，请稍后重试')
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

onMounted(load)
watch(userId, load)
</script>

<template>
  <div class="user-profile">
    <div class="studio-head">
      <div class="studio-head-main">
        <h2 class="page-title">作者主页</h2>
        <p class="muted">公开展示的作者简介与已发布路线</p>
      </div>
      <RouterLink class="btn ghost small" to="/">返回发现页</RouterLink>
    </div>

    <Skeleton v-if="loading" :lines="5" />

    <div v-else-if="errorText" class="card">
      <EmptyState :title="notFound ? '用户不存在' : '加载失败'" :hint="errorText">
        <RouterLink class="btn small" to="/">返回发现页</RouterLink>
      </EmptyState>
    </div>

    <template v-else-if="profile">
      <div class="profile-grid">
        <div class="card profile-card">
          <div class="row">
            <div class="avatar" aria-hidden="true">{{ avatarInitial(profile.user?.username) }}</div>
            <div class="who">
              <div class="row who-head">
                <strong class="name">{{ profile.user?.username ?? '未知用户' }}</strong>
                <span class="badge role-pill">{{ roleLabel(profile.user?.role) }}</span>
              </div>
              <p class="muted" :class="{ 'bio-empty': !profile.user?.bio }">
                {{ bioText(profile.user?.bio) }}
              </p>
            </div>
          </div>
          <p v-if="profile.user?.created_at" class="muted joined num">
            加入于 {{ shortDate(profile.user.created_at) }}
          </p>
        </div>

        <div class="card stats num">
          <div class="stat">
            <strong>{{ stats.published }}</strong>
            <span class="muted">已发布路线</span>
          </div>
          <div v-if="profile.comment_count != null" class="stat">
            <strong>{{ stats.comments }}</strong>
            <span class="muted">收到的评论</span>
          </div>
        </div>
      </div>

      <h3 class="section-title">已发布路线</h3>
      <EmptyState v-if="!routeCards.length" :title="EMPTY_ROUTES" hint="这位作者还没有公开路线" />
      <ul v-else class="list route-list-grid">
        <li v-for="card in routeCards" :key="card.route.id" class="card route-card">
          <RouterLink class="route-link route-media-row" :to="`/routes/${card.route.id}`">
            <img
              v-if="!brokenCovers[card.route.id]"
              :src="resolveRouteCover({ id: card.route.id, title: card.route.title, coverUrl: card.route.cover_url, tags: card.route.theme_tags ?? [] })"
              alt=""
              class="mini-route-cover"
              loading="lazy"
              @error="markCoverBroken(card.route.id)"
            />
            <div class="route-copy">
              <strong>{{ card.route.title }}</strong>
              <p v-if="card.route.summary" class="summary">{{ card.route.summary }}</p>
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
        </li>
      </ul>
    </template>
  </div>
</template>

<style scoped>
.page-title {
  margin: 0;
}

.profile-grid {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(0, 1fr);
  gap: 14px;
  align-items: stretch;
}

@media (max-width: 760px) {
  .profile-grid {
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
}

.who-head {
  flex-wrap: wrap;
}

.role-pill {
  background: var(--brand-soft);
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
  margin: 12px 0 0;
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

.list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.route-list-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}

@media (max-width: 760px) {
  .route-list-grid {
    grid-template-columns: 1fr;
  }
}

.route-card {
  margin-bottom: 0;
  transition: border-color 150ms ease, transform 150ms ease;
}

.route-card:hover {
  border-color: rgba(37, 99, 235, 0.35);
  transform: translateY(-2px);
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
  width: 96px;
  height: 68px;
  border-radius: 9px;
  object-fit: cover;
  flex-shrink: 0;
}

.route-copy {
  min-width: 0;
  flex: 1;
}

.route-link p {
  margin: 6px 0 0;
}

.summary {
  font-size: 13px;
  color: var(--ink-2);
}
</style>
