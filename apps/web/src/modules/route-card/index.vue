<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import type { Schemas } from '@/api/types'
import RouteCover from '@/modules/route-cover/index.vue'
import { audienceLabel } from '@/shared/audience'
import { channelLabel, costText, durationLabel } from '@/shared/format'
import Icon from '@/shared/ui/Icon.vue'

const props = defineProps<{ route: Schemas['RouteSummary'] }>()

const themes = computed(() => (props.route.theme_tags ?? []).slice(0, 3))
const audiences = computed(() => (props.route.audience ?? []).slice(0, 2))
// 一个节点都没核价时不能显示 ¥0：那是“还没算”，不是“免费”。
const priceText = computed(() => costText(props.route.cost))
const channelText = computed(() =>
  props.route.channel === 'official' ? '官方精选' : channelLabel(props.route.channel),
)
const authorName = computed(() => props.route.author?.username ?? '匿名作者')
const authorInitial = computed(() => authorName.value.slice(0, 1).toUpperCase())
</script>

<template>
  <RouterLink :to="`/routes/${route.id}`" class="route-card">
    <div class="cover-box">
      <RouteCover
        :id="route.id"
        :title="route.title"
        :tags="route.theme_tags ?? []"
        :cover-url="route.cover_url"
        variant="card"
        class="cover-media"
      />
      <span class="glass-badge channel-badge" :class="{ official: route.channel === 'official' }">
        {{ channelText }}
      </span>
      <span class="glass-badge duration-badge num">
        <Icon name="clock" :size="12" />
        {{ durationLabel(route.duration_minutes) }}
      </span>
      <span class="photo-credit" aria-hidden="true">实景</span>
    </div>

    <div class="card-body">
      <h3 class="title">{{ route.title }}</h3>
      <p v-if="route.summary" class="summary">{{ route.summary }}</p>

      <div v-if="themes.length || audiences.length" class="tag-row">
        <span v-for="tag in themes" :key="'t-' + tag" class="pill theme-pill">{{ tag }}</span>
        <span v-for="aud in audiences" :key="'a-' + aud" class="pill aud-pill">
          {{ audienceLabel(aud) }}
        </span>
      </div>
    </div>

    <div class="card-foot">
      <div class="foot-left">
        <span class="author-chip">
          <span class="mini-avatar" aria-hidden="true">{{ authorInitial }}</span>
          <span class="author-name">{{ authorName }}</span>
        </span>
        <span class="price num">{{ priceText }}</span>
      </div>
      <div class="foot-stats num">
        <span class="stat-item">
          <Icon name="heart" :size="13" />
          <span>{{ route.favorite_count ?? 0 }} 收藏</span>
        </span>
        <span class="stat-item">
          <Icon name="chat" :size="13" />
          <span>{{ route.comment_count ?? 0 }} 评论</span>
        </span>
      </div>
    </div>
  </RouterLink>
</template>

<style scoped>
.route-card {
  display: flex;
  flex-direction: column;
  background: var(--surface);
  border: 1px solid var(--line-soft);
  border-radius: var(--radius);
  overflow: hidden;
  box-shadow: var(--shadow-sm);
  min-width: 0;
  transition:
    transform 180ms ease,
    border-color 180ms ease,
    box-shadow 180ms ease;
}

.route-card:hover {
  transform: translateY(-3px);
  border-color: rgba(37, 99, 235, 0.35);
  box-shadow: var(--shadow-md);
}

.route-card:hover :deep(.cover-img),
.route-card:hover :deep(.cover-svg) {
  transform: scale(1.03);
}

.cover-box {
  position: relative;
  height: 152px;
  overflow: hidden;
  flex-shrink: 0;
}

.photo-credit {
  position: absolute;
  right: 10px;
  bottom: 8px;
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 10.5px;
  font-weight: 500;
  color: rgba(255, 255, 255, 0.92);
  background: rgba(15, 23, 42, 0.52);
  border: 1px solid rgba(255, 255, 255, 0.18);
  backdrop-filter: blur(6px);
}

.glass-badge {
  position: absolute;
  top: 10px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 9px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
  color: #fff;
  background: rgba(15, 23, 42, 0.56);
  border: 1px solid rgba(255, 255, 255, 0.2);
  backdrop-filter: blur(8px);
}

.channel-badge {
  left: 10px;
}

.channel-badge.official {
  background: rgba(37, 99, 235, 0.85);
  border-color: rgba(147, 197, 253, 0.5);
}

.duration-badge {
  right: 10px;
}

.card-body {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px 14px 10px;
  min-width: 0;
}

.title {
  margin: 0;
  font-size: 15px;
  font-weight: 650;
  line-height: 1.38;
  color: var(--ink);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.summary {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--muted);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.tag-row {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: auto;
  padding-top: 4px;
}

.pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 500;
  line-height: 1.35;
}

.theme-pill {
  background: var(--brand-soft);
  color: var(--brand);
}

.aud-pill {
  background: #f1f5f9;
  color: var(--ink-2);
}

.card-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 9px 14px 11px;
  border-top: 1px solid var(--line-soft);
  font-size: 12px;
  color: var(--muted);
}

.foot-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex: 1;
}

.author-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
}

.mini-avatar {
  width: 18px;
  height: 18px;
  border-radius: 999px;
  background: #e2e8f0;
  color: var(--ink-2);
  font-size: 10px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.author-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 96px;
}

.price {
  font-weight: 600;
  color: var(--ink);
  white-space: nowrap;
}

.foot-stats {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.stat-item {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  white-space: nowrap;
}
</style>
