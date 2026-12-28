<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import type { Schemas } from '@/api/types'
import RouteCover from '@/modules/route-cover/index.vue'
import { resolvePlacePrimaryPhoto } from '@/shared/demo-photos'
import { costText, durationLabel } from '@/shared/format'
import Icon from '@/shared/ui/Icon.vue'
import Skeleton from '@/shared/ui/Skeleton.vue'
import { MARQUEE_SPOTS, buildQuickThemes, loadShowcaseData, pickFeatured } from './featured'
import type { HomeTheme, HomeTopic } from './featured'

const props = defineProps<{
  fallback: Schemas['RouteSummary'][]
  themes: string[]
  activeTheme: string
}>()

const emit = defineEmits<{
  theme: [tag: string]
  search: [keyword: string]
}>()

const officialPool = ref<Schemas['RouteSummary'][]>([])
const themeCounts = ref<HomeTheme[]>([])
const curatedTopics = ref<HomeTopic[]>([])
const loadingOfficial = ref(true)
const trackRef = ref<HTMLElement | null>(null)
const currentIndex = ref(0)
const paused = ref(false)
const reduceMotion = ref(false)
const brokenPhotos = ref<Record<string, boolean>>({})

function markBrokenPhoto(url: string | null): void {
  if (!url || brokenPhotos.value[url]) return
  brokenPhotos.value = { ...brokenPhotos.value, [url]: true }
}

function spotThumb(label: string): string | null {
  const url = resolvePlacePrimaryPhoto(label)
  if (!url || brokenPhotos.value[url]) return null
  return url
}

const AUTO_INTERVAL_MS = 4500
let timer: ReturnType<typeof setInterval> | null = null
let rafId: number | null = null

const slides = computed(() => {
  const source = officialPool.value.length ? officialPool.value : props.fallback
  return pickFeatured(source, 5)
})

const FALLBACK_QUICK_THEMES = ['历史', '建筑', '市井', '美食', '江景', '夜景']

const quickThemes = computed(() =>
  buildQuickThemes(props.themes, themeCounts.value, FALLBACK_QUICK_THEMES),
)

const AGENT_CHIPS = [
  { label: '查资料', icon: 'search' as const },
  { label: '排行程', icon: 'route' as const },
  { label: '挑问题', icon: 'layers' as const },
  { label: '核价格', icon: 'wallet' as const },
]

function goTo(index: number): void {
  const total = slides.value.length
  if (!total) return
  const next = ((index % total) + total) % total
  currentIndex.value = next
  const el = trackRef.value
  if (el) {
    el.scrollTo({
      left: next * el.clientWidth,
      behavior: reduceMotion.value ? 'auto' : 'smooth',
    })
  }
}

function step(delta: number): void {
  goTo(currentIndex.value + delta)
}

function handleScroll(): void {
  if (rafId !== null) return
  rafId = requestAnimationFrame(() => {
    rafId = null
    const el = trackRef.value
    if (!el || el.clientWidth <= 0) return
    const idx = Math.round(el.scrollLeft / el.clientWidth)
    if (idx !== currentIndex.value && idx >= 0 && idx < slides.value.length) {
      currentIndex.value = idx
    }
  })
}

function stopTimer(): void {
  if (timer) {
    clearInterval(timer)
    timer = null
  }
}

function startTimer(): void {
  stopTimer()
  if (reduceMotion.value || slides.value.length <= 1) return
  timer = setInterval(() => {
    if (!paused.value && slides.value.length > 1) {
      goTo(currentIndex.value + 1)
    }
  }, AUTO_INTERVAL_MS)
}

function pause(): void {
  paused.value = true
}

function resume(): void {
  paused.value = false
}

watch(
  () => slides.value.length,
  (len) => {
    if (currentIndex.value >= len) currentIndex.value = 0
    if (typeof window !== 'undefined') startTimer()
  },
)

let loadController: AbortController | null = null

onMounted(async () => {
  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    reduceMotion.value = window.matchMedia('(prefers-reduced-motion: reduce)').matches
  }
  const controller = new AbortController()
  loadController = controller
  try {
    const data = await loadShowcaseData({ signal: controller.signal })
    if (controller.signal.aborted) return
    officialPool.value = data.featured_official
    themeCounts.value = data.themes
    curatedTopics.value = data.topics
  } catch {
    if (controller.signal.aborted) return
    officialPool.value = []
  } finally {
    if (!controller.signal.aborted) {
      loadingOfficial.value = false
      startTimer()
    }
  }
})

onBeforeUnmount(() => {
  loadController?.abort()
  loadController = null
  stopTimer()
  if (rafId !== null && typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(rafId)
    rafId = null
  }
})
</script>

<template>
  <section class="showcase-wrap" aria-label="精选漫步导览">
    <div class="bento-grid">
      <!-- 左侧深色主舱：精选路线滚动宣传栏 -->
      <div
        class="spotlight-deck"
        @mouseenter="pause"
        @mouseleave="resume"
        @touchstart.passive="pause"
        @touchend.passive="resume"
        @focusin="pause"
        @focusout="resume"
      >
        <div v-if="loadingOfficial && !slides.length" class="spotlight-skeleton">
          <Skeleton :lines="4" height="18px" />
        </div>

        <template v-else-if="slides.length">
          <div
            ref="trackRef"
            class="spotlight-track no-scrollbar"
            @scroll.passive="handleScroll"
          >
            <RouterLink
              v-for="item in slides"
              :key="item.id"
              :to="`/routes/${item.id}`"
              class="slide-card"
            >
              <RouteCover
                :id="item.id"
                :title="item.title"
                :tags="item.theme_tags ?? []"
                :cover-url="item.cover_url"
                variant="hero"
                class="slide-bg"
              />
              <div class="slide-scrim" aria-hidden="true"></div>
              <div class="slide-content">
                <div class="slide-top">
                  <span class="glow-badge" :class="{ official: item.channel === 'official' }">
                    <Icon name="sparkles" :size="12" />
                    {{ item.channel === 'official' ? '官方精选' : '热门漫步' }}
                  </span>
                  <span class="slide-city">长沙文化导览</span>
                </div>

                <h3 class="slide-title">{{ item.title }}</h3>
                <p v-if="item.summary" class="slide-summary">{{ item.summary }}</p>

                <div v-if="item.theme_tags?.length" class="trail-chain" aria-hidden="true">
                  <template v-for="(tag, idx) in item.theme_tags.slice(0, 4)" :key="tag">
                    <span class="trail-node">
                      <span class="trail-dot"></span>
                      <span>{{ tag }}</span>
                    </span>
                    <span v-if="idx < Math.min(item.theme_tags.length, 4) - 1" class="trail-line"></span>
                  </template>
                </div>

                <div class="slide-foot">
                  <div class="slide-metrics num">
                    <span class="metric-pill">
                      <Icon name="clock" :size="12" />
                      {{ durationLabel(item.duration_minutes) }}
                    </span>
                    <span class="metric-pill">
                      <Icon name="wallet" :size="12" />
                      {{ costText(item.cost) }}
                    </span>
                    <span class="metric-pill">
                      <Icon name="heart" :size="12" />
                      {{ item.favorite_count ?? 0 }}
                    </span>
                  </div>
                  <span class="explore-cta">
                    立即探索
                    <Icon name="arrow-right" :size="14" class="cta-arrow" />
                  </span>
                </div>
              </div>
            </RouterLink>
          </div>

          <button
            v-if="slides.length > 1"
            type="button"
            class="nav-circle prev"
            aria-label="上一条精选路线"
            @click="step(-1)"
          >
            <Icon name="chevron-left" :size="16" />
          </button>
          <button
            v-if="slides.length > 1"
            type="button"
            class="nav-circle next"
            aria-label="下一条精选路线"
            @click="step(1)"
          >
            <Icon name="chevron-right" :size="16" />
          </button>

          <div v-if="slides.length > 1" class="dots" aria-label="精选轮播进度">
            <button
              v-for="(item, idx) in slides"
              :key="'dot-' + item.id"
              type="button"
              class="dot-pill"
              :class="{ active: idx === currentIndex, paused }"
              :aria-label="`切换到第 ${idx + 1} 条精选`"
              @click="goTo(idx)"
            >
              <span v-if="idx === currentIndex" class="dot-fill"></span>
            </button>
          </div>
        </template>
      </div>

      <!-- 右侧双层紧凑 Bento 副舱 -->
      <div class="bento-side">
        <div class="side-card ai-card">
          <div class="side-head">
            <span class="ai-icon" aria-hidden="true">
              <Icon name="sparkles" :size="15" />
            </span>
            <p class="side-title">AI 私人文化行程定制</p>
          </div>
          <div class="agent-row">
            <span v-for="ag in AGENT_CHIPS" :key="ag.label" class="agent-pill">
              <Icon :name="ag.icon" :size="11" />
              {{ ag.label }}
            </span>
          </div>
          <RouterLink to="/planner" custom v-slot="{ href, navigate }">
            <a :href="href" class="ai-cta" @click="navigate">
              <span>开始定制</span>
              <Icon name="arrow-right" :size="14" />
            </a>
          </RouterLink>
        </div>

        <div class="side-card themes-card">
          <div class="side-head spread">
            <p class="side-title">长沙热门主题速览</p>
            <span class="side-hint">点选筛选</span>
          </div>
          <div class="theme-matrix">
            <button
              v-for="item in quickThemes"
              :key="'quick-' + item.tag"
              type="button"
              class="matrix-btn"
              :class="{ active: activeTheme === item.tag }"
              :aria-pressed="activeTheme === item.tag"
              @click="emit('theme', item.tag)"
            >
              <span class="matrix-label">{{ item.tag }}</span>
              <span v-if="item.route_count !== null" class="matrix-count num">
                {{ item.route_count }} 条
              </span>
            </button>
          </div>
        </div>
      </div>
    </div>

    <div
      v-if="curatedTopics.length"
      class="topics-strip no-scrollbar"
      aria-label="长沙文化策展专题"
    >
      <button
        v-for="topic in curatedTopics"
        :key="topic.id"
        type="button"
        class="topic-card"
        :class="{ active: activeTheme === topic.theme }"
        :aria-pressed="activeTheme === topic.theme"
        @click="emit('theme', topic.theme)"
      >
        <span class="topic-head">
          <strong class="topic-title">{{ topic.title }}</strong>
          <span class="topic-count num">{{ topic.route_count }} 条路线</span>
        </span>
        <span class="topic-subtitle">{{ topic.subtitle }}</span>
      </button>
    </div>

    <!-- 紧贴橱窗下方的 36px 街区亮点无缝跑马灯 -->
    <div class="marquee-bar" aria-label="长沙文化地标速览">
      <div class="marquee-track">
        <div class="marquee-group">
          <button
            v-for="spot in MARQUEE_SPOTS"
            :key="'m1-' + spot.label"
            type="button"
            class="marquee-chip"
            @click="emit('search', spot.keyword)"
          >
            <img
              v-if="spotThumb(spot.label)"
              :src="spotThumb(spot.label)!"
              alt=""
              class="spot-thumb"
              loading="lazy"
              @error="markBrokenPhoto(spotThumb(spot.label))"
            />
            <Icon v-else name="pin" :size="12" class="pin-ico" />
            <strong>{{ spot.label }}</strong>
            <span class="sep">·</span>
            <span class="tag">{{ spot.tagline }}</span>
          </button>
        </div>
        <div class="marquee-group" aria-hidden="true">
          <button
            v-for="spot in MARQUEE_SPOTS"
            :key="'m2-' + spot.label"
            type="button"
            tabindex="-1"
            class="marquee-chip"
            @click="emit('search', spot.keyword)"
          >
            <img
              v-if="spotThumb(spot.label)"
              :src="spotThumb(spot.label)!"
              alt=""
              class="spot-thumb"
              loading="lazy"
              @error="markBrokenPhoto(spotThumb(spot.label))"
            />
            <Icon v-else name="pin" :size="12" class="pin-ico" />
            <strong>{{ spot.label }}</strong>
            <span class="sep">·</span>
            <span class="tag">{{ spot.tagline }}</span>
          </button>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.showcase-wrap {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-bottom: 14px;
}

.bento-grid {
  display: grid;
  grid-template-columns: minmax(0, 68fr) minmax(0, 32fr);
  gap: 14px;
  height: 260px;
}

.spotlight-deck {
  position: relative;
  height: 100%;
  border-radius: 16px;
  overflow: hidden;
  background: var(--night);
  box-shadow: var(--shadow-md);
  min-width: 0;
}

.spotlight-skeleton {
  height: 100%;
  padding: 24px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  background: linear-gradient(135deg, #0f172a, #1e293b);
}

.spotlight-track {
  display: flex;
  width: 100%;
  height: 100%;
  overflow-x: auto;
  scroll-snap-type: x mandatory;
  scroll-behavior: smooth;
}

.slide-card {
  position: relative;
  flex: 0 0 100%;
  width: 100%;
  height: 100%;
  scroll-snap-align: start;
  display: block;
  color: #fff;
  overflow: hidden;
}

.slide-bg {
  position: absolute;
  inset: 0;
}

.slide-scrim {
  position: absolute;
  inset: 0;
  background: linear-gradient(
    92deg,
    rgba(15, 23, 42, 0.88) 0%,
    rgba(15, 23, 42, 0.62) 48%,
    rgba(15, 23, 42, 0.14) 100%
  );
}

.slide-content {
  position: relative;
  z-index: 2;
  height: 100%;
  padding: 18px 54px 34px 54px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 8px;
}

.slide-top {
  display: flex;
  align-items: center;
  gap: 10px;
}

.glow-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 10px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
  color: #fde68a;
  background: rgba(217, 119, 6, 0.24);
  border: 1px solid rgba(251, 191, 36, 0.42);
}

.glow-badge.official {
  color: #dbeafe;
  background: rgba(37, 99, 235, 0.36);
  border-color: rgba(147, 197, 253, 0.5);
}

.slide-city {
  font-size: 12px;
  color: rgba(226, 232, 240, 0.72);
}

.slide-title {
  margin: 0;
  font-size: 21px;
  font-weight: 700;
  line-height: 1.28;
  color: #fff;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.slide-summary {
  margin: 0;
  font-size: 13px;
  line-height: 1.5;
  color: rgba(226, 232, 240, 0.84);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.trail-chain {
  display: flex;
  align-items: center;
  flex-wrap: nowrap;
  gap: 6px;
  overflow: hidden;
}

.trail-node {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 9px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.1);
  border: 1px solid rgba(255, 255, 255, 0.16);
  font-size: 11.5px;
  color: #f8fafc;
  white-space: nowrap;
}

.trail-dot {
  width: 5px;
  height: 5px;
  border-radius: 999px;
  background: #60a5fa;
}

.trail-line {
  width: 14px;
  height: 1px;
  border-top: 1px dashed rgba(255, 255, 255, 0.35);
  flex-shrink: 0;
}

.slide-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.slide-metrics {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.metric-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 9px;
  border-radius: 999px;
  background: rgba(15, 23, 42, 0.55);
  border: 1px solid rgba(255, 255, 255, 0.16);
  font-size: 12px;
  color: #e2e8f0;
}

.explore-cta {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 12px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.12);
  color: #fff;
  border: 1px solid rgba(255, 255, 255, 0.28);
  font-size: 12.5px;
  font-weight: 600;
  white-space: nowrap;
  transition: background-color 150ms ease;
}

.slide-card:hover .explore-cta {
  background: rgba(255, 255, 255, 0.2);
}

.cta-arrow {
  transition: transform 160ms ease;
}

.slide-card:hover .cta-arrow {
  transform: translateX(4px);
}

.nav-circle {
  position: absolute;
  top: 50%;
  transform: translateY(-50%);
  z-index: 4;
  width: 32px;
  height: 32px;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.24);
  background: rgba(15, 23, 42, 0.48);
  color: #fff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  backdrop-filter: blur(8px);
  transition: background-color 140ms ease;
}

.nav-circle {
  opacity: 0.72;
  transition: opacity 150ms ease, background-color 150ms ease;
}

.nav-circle:hover,
.spotlight-deck:hover .nav-circle {
  opacity: 1;
}

.nav-circle:hover {
  background: rgba(var(--brand-rgb), 0.85);
}

.nav-circle.prev {
  left: 10px;
}

.nav-circle.next {
  right: 10px;
}

.dots {
  position: absolute;
  left: 54px;
  bottom: 11px;
  z-index: 4;
  display: flex;
  align-items: center;
  gap: 6px;
}

.dot-pill {
  position: relative;
  height: 5px;
  width: 14px;
  padding: 0;
  border: none;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.3);
  overflow: hidden;
  cursor: pointer;
  transition: width 200ms ease;
}

.dot-pill.active {
  width: 34px;
}

.dot-fill {
  position: absolute;
  inset: 0;
  background: #fff;
  transform-origin: left center;
  animation: dot-progress 4.5s linear forwards;
}

.dot-pill.paused .dot-fill {
  animation-play-state: paused;
}

@keyframes dot-progress {
  from {
    transform: scaleX(0);
  }
  to {
    transform: scaleX(1);
  }
}

/* 右侧双层 Bento 副舱 */
.bento-side {
  display: grid;
  grid-template-rows: 1fr 1fr;
  gap: 10px;
  height: 100%;
  min-width: 0;
}

.side-card {
  background: var(--surface);
  border: 1px solid var(--line-soft);
  border-radius: 14px;
  padding: 11px 14px;
  box-shadow: var(--shadow-sm);
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  min-width: 0;
  overflow: hidden;
}

.ai-card {
  background: linear-gradient(135deg, #eff6ff 0%, #ffffff 65%);
  border-color: rgba(37, 99, 235, 0.18);
}

.side-head {
  display: flex;
  align-items: center;
  gap: 7px;
}

.side-head.spread {
  justify-content: space-between;
}

.ai-icon {
  width: 24px;
  height: 24px;
  border-radius: 7px;
  background: var(--brand);
  color: #fff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.side-title {
  margin: 0;
  font-size: 13.5px;
  font-weight: 650;
  color: var(--ink);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.side-hint {
  font-size: 11px;
  color: var(--muted);
  white-space: nowrap;
}

.agent-row {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.agent-pill {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 2px 7px;
  border-radius: 999px;
  background: rgba(37, 99, 235, 0.08);
  color: var(--brand);
  font-size: 11px;
  font-weight: 500;
}

.ai-cta {
  display: inline-flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 11px;
  border-radius: 9px;
  background: var(--night);
  color: #fff;
  border: 1px solid var(--night);
  font-size: 12.5px;
  font-weight: 600;
  transition: background-color 140ms ease, border-color 140ms ease;
}

.ai-cta:hover {
  background: #1f2937;
  border-color: #1f2937;
}

.theme-matrix {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 6px;
}

.matrix-btn {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 4px;
  height: 30px;
  padding: 0 7px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: #f8fafc;
  color: var(--ink-2);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  overflow: hidden;
  transition:
    background-color 140ms ease,
    border-color 140ms ease,
    color 140ms ease;
}

.matrix-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}

.matrix-count {
  flex-shrink: 0;
  font-size: 10px;
  opacity: 0.72;
}

.matrix-btn:hover {
  border-color: rgba(37, 99, 235, 0.4);
  color: var(--brand);
  background: var(--brand-soft);
}

.matrix-btn.active {
  background: var(--brand);
  border-color: var(--brand);
  color: #fff;
}

.matrix-btn:focus-visible,
.topic-card:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 2px;
}

/* 本地策展专题：始终横向滚动，不撑宽页面 */
.topics-strip {
  display: flex;
  gap: 8px;
  max-width: 100%;
  min-width: 0;
  overflow-x: auto;
  padding: 2px 2px 4px;
  scroll-snap-type: x proximity;
}

.topic-card {
  flex: 0 0 auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 190px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--surface);
  color: var(--ink);
  text-align: left;
  cursor: pointer;
  scroll-snap-align: start;
  box-shadow: var(--shadow-sm);
  transition:
    background-color 140ms ease,
    border-color 140ms ease;
}

.topic-card:hover {
  border-color: rgba(37, 99, 235, 0.4);
  background: var(--brand-soft);
}

.topic-card.active {
  border-color: var(--brand);
  background: var(--brand-soft);
}

.topic-card.active .topic-title {
  color: var(--brand);
}

.topic-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}

.topic-title {
  font-size: 13px;
  font-weight: 700;
}

.topic-count {
  flex-shrink: 0;
  color: var(--muted);
  font-size: 11px;
  white-space: nowrap;
}

.topic-subtitle {
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.45;
}

/* 36px 街区跑马灯 */
.marquee-bar {
  height: 36px;
  background: var(--surface);
  border: 1px solid var(--line-soft);
  border-radius: 999px;
  overflow: hidden;
  display: flex;
  align-items: center;
  box-shadow: var(--shadow-sm);
}

.marquee-track {
  display: flex;
  align-items: center;
  width: max-content;
  animation: cw-marquee 40s linear infinite;
}

.marquee-bar:hover .marquee-track,
.marquee-bar:focus-within .marquee-track {
  animation-play-state: paused;
}

.marquee-group {
  display: flex;
  align-items: center;
  gap: 8px;
  padding-right: 8px;
}

.marquee-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 26px;
  padding: 0 11px;
  border-radius: 999px;
  border: 1px solid transparent;
  background: #f8fafc;
  color: var(--ink);
  font-size: 12px;
  cursor: pointer;
  white-space: nowrap;
  transition:
    background-color 140ms ease,
    border-color 140ms ease,
    color 140ms ease;
}

.marquee-chip:hover {
  background: var(--brand-soft);
  border-color: rgba(37, 99, 235, 0.25);
  color: var(--brand);
}

.marquee-chip strong {
  font-weight: 600;
}

.marquee-chip .sep,
.marquee-chip .tag {
  color: var(--muted);
}

.pin-ico {
  color: var(--amber);
}

.spot-thumb {
  width: 18px;
  height: 18px;
  border-radius: 999px;
  object-fit: cover;
  flex-shrink: 0;
  border: 1px solid rgba(15, 23, 42, 0.12);
}

@keyframes cw-marquee {
  from {
    transform: translateX(0);
  }
  to {
    transform: translateX(-50%);
  }
}

@media (max-width: 900px) {
  .bento-grid {
    grid-template-columns: 1fr;
    height: auto;
  }

  .spotlight-deck {
    height: 220px;
  }

  .slide-content {
    padding: 14px 48px 28px 48px;
  }

  .dots {
    left: 48px;
  }

  .slide-title {
    font-size: 17px;
  }

  .trail-chain {
    display: none;
  }

  .bento-side {
    grid-template-rows: auto;
    grid-template-columns: 1fr 1fr;
    height: auto;
  }

  .side-card {
    gap: 8px;
  }
}

@media (max-width: 560px) {
  .bento-side {
    grid-template-columns: 1fr;
  }

  .slide-content {
    padding: 14px 16px 30px;
  }

  .dots {
    left: 16px;
  }

  .nav-circle {
    display: none;
  }

  .explore-cta {
    display: none;
  }
}
</style>
