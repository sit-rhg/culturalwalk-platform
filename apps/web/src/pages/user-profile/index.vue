<script setup lang="ts">
// 公开作者主页（REQ-10）：无需登录即可浏览作者简介与已发布路线
import { computed, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'

import type { Schemas } from '@/api/types'
import { errorMessage as readError } from '@/api/adapters'
import { fetchUserProfile } from '@/api/endpoints'
import { ApiError } from '@/shared/api'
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
let loadSeq = 0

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
    <h2 class="page-title">作者主页</h2>

    <Skeleton v-if="loading" :lines="5" />

    <div v-else-if="errorText" class="card">
      <EmptyState :title="notFound ? '用户不存在' : '加载失败'" :hint="errorText">
        <RouterLink class="btn small" to="/">返回发现页</RouterLink>
      </EmptyState>
    </div>

    <template v-else-if="profile">
      <div class="card">
        <div class="row">
          <div class="avatar" aria-hidden="true">{{ avatarInitial(profile.user?.username) }}</div>
          <div class="who">
            <div class="row who-head">
              <strong class="name">{{ profile.user?.username ?? '未知用户' }}</strong>
              <span class="badge">{{ roleLabel(profile.user?.role) }}</span>
            </div>
            <p class="muted" :class="{ 'bio-empty': !profile.user?.bio }">
              {{ bioText(profile.user?.bio) }}
            </p>
          </div>
        </div>
        <p v-if="profile.user?.created_at" class="muted joined">
          加入于 {{ shortDate(profile.user.created_at) }}
        </p>
      </div>

      <div class="card stats">
        <div class="stat">
          <strong>{{ stats.published }}</strong>
          <span class="muted">已发布路线</span>
        </div>
        <div class="stat">
          <strong>{{ stats.comments }}</strong>
          <span class="muted">收到的评论</span>
        </div>
      </div>

      <h3 class="section-title">已发布路线</h3>
      <EmptyState v-if="!routeCards.length" :title="EMPTY_ROUTES" hint="这位作者还没有公开路线" />
      <ul v-else class="list">
        <li v-for="card in routeCards" :key="card.route.id" class="card route-card">
          <RouterLink class="route-link" :to="`/routes/${card.route.id}`">
            <strong>{{ card.route.title }}</strong>
            <p v-if="card.route.summary" class="summary">{{ card.route.summary }}</p>
            <p class="muted">{{ card.meta.duration }} · {{ card.meta.cost }}</p>
            <p class="muted">{{ card.meta.comments }} 条评论 · {{ card.meta.favorites }} 次收藏</p>
          </RouterLink>
        </li>
      </ul>
    </template>
  </div>
</template>

<style scoped>
.page-title {
  font-size: 18px;
  margin: 0 0 12px;
}

.avatar {
  flex: 0 0 auto;
  width: 52px;
  height: 52px;
  border-radius: 50%;
  background: var(--brand);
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
  text-align: center;
}

.stat {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.stat strong {
  font-size: 20px;
  color: var(--brand);
}

.list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.route-link {
  display: block;
}

.route-link p {
  margin: 6px 0 0;
}

.summary {
  font-size: 13px;
  color: var(--ink);
}
</style>
