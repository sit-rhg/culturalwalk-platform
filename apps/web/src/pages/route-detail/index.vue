<script setup lang="ts">
import { computed, onMounted, ref, shallowRef, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'

import type { Schemas } from '@/api/types'
import { errorMessage as readError, favoriteState } from '@/api/adapters'
import { fetchRouteDetail, setRouteFavorite } from '@/api/endpoints'
import CommentThread from '@/modules/comment-thread/index.vue'
import PlaceQaDrawer from '@/modules/place-qa/PlaceQaDrawer.vue'
import RouteCover from '@/modules/route-cover/index.vue'
import { preloadAmap } from '@/modules/route-map/amap-loader'
import ForkConfirmModal from '@/modules/route-fork/ForkConfirmModal.vue'
import { forkActionLabel, useForkRoute } from '@/modules/route-fork/use-fork-route'
import { ApiError } from '@/shared/api'
import { audienceLabel } from '@/shared/audience'
import { resolvePlacePhotos, resolvePlacePrimaryPhoto } from '@/shared/demo-photos'
import {
  channelLabel,
  confidenceLabel,
  costText,
  durationLabel,
  moneyRange,
  shortDate,
  transportLabel,
} from '@/shared/format'
import { currentUser, isLoggedIn } from '@/shared/session'
import EmptyState from '@/shared/ui/EmptyState.vue'
import Icon from '@/shared/ui/Icon.vue'
import Skeleton from '@/shared/ui/Skeleton.vue'

import RouteMap from './RouteMap.vue'
import {
  amapMarkerUrl,
  buildMapPins,
  confidenceTone,
  dayLabel,
  startTimeLabel,
} from './logic'

type RouteDetail = Schemas['RouteDetail']
type RouteItem = NonNullable<NonNullable<RouteDetail['days']>[number]['items']>[number]

const route = useRoute()
const router = useRouter()

const routeId = computed(() => {
  const raw = route.params.id
  return Array.isArray(raw) ? (raw[0] ?? '') : String(raw ?? '')
})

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

const detail = ref<RouteDetail | null>(null)
// 没核价的节点按“待核实”说，别显示成 ¥0（看上去像免费）。
const priceText = computed(() => costText(detail.value?.cost))
const loading = ref(true)
const loadError = ref('')
const notFound = ref(false)
const favoriteBusy = ref(false)
const favoriteHint = ref('')
const favoriteOk = ref(false)
const activeOffset = ref<number | null>(null)
const mapDockEl = ref<HTMLElement | null>(null)
const qaPlace = ref<Schemas['PlaceDetail'] | null>(null)
const qaTrigger = shallowRef<HTMLElement | null>(null)
const photoIndexByOffset = ref<Record<number, number>>({})
const brokenPhotos = ref<Record<string, boolean>>({})
let loadSeq = 0

function markPhotoBroken(url: string | null | undefined): void {
  if (!url || brokenPhotos.value[url]) return
  brokenPhotos.value = { ...brokenPhotos.value, [url]: true }
}

async function load(): Promise<void> {
  const seq = ++loadSeq
  const id = routeId.value
  loading.value = true
  loadError.value = ''
  notFound.value = false
  favoriteHint.value = ''
  activeOffset.value = null
  photoIndexByOffset.value = {}
  try {
    const loaded = await fetchRouteDetail(id)
    if (seq !== loadSeq) return
    detail.value = loaded
  } catch (error) {
    if (seq !== loadSeq) return
    detail.value = null
    notFound.value = error instanceof ApiError && error.status === 404
    loadError.value = readError(error, '网络异常，稍后再试')
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

onMounted(() => {
  // 与路线详情请求并行预热高德 SDK，减少详情页首次地图等待
  void preloadAmap()
  void load()
})
watch(routeId, load)

const days = computed(() =>
  [...(detail.value?.days ?? [])]
    .sort((a, b) => (a.day_index ?? 0) - (b.day_index ?? 0))
    .map((day) => ({
      ...day,
      items: [...(day.items ?? [])].sort((a, b) => (a.position ?? 0) - (b.position ?? 0)),
    })),
)

const dayOffsets = computed<number[]>(() => {
  const offsets: number[] = []
  let cursor = 0
  for (const day of days.value) {
    offsets.push(cursor)
    cursor += day.items?.length ?? 0
  }
  return offsets
})

const allItems = computed<RouteItem[]>(() => days.value.flatMap((day) => day.items ?? []))
const mapPins = computed(() => buildMapPins(allItems.value))

/** 与 buildMapPins 相同顺序：记录每个有效坐标地图点位对应的全局节点 offset */
const pinOffsets = computed<number[]>(() => {
  const result: number[] = []
  allItems.value.forEach((item, offset) => {
    if (item.place && Number.isFinite(item.place.lat) && Number.isFinite(item.place.lon)) {
      result.push(offset)
    }
  })
  return result
})

const activePinIndex = computed(() => {
  if (activeOffset.value == null) return null
  const idx = pinOffsets.value.indexOf(activeOffset.value)
  return idx >= 0 ? idx : null
})

const verifiedCount = computed(
  () => allItems.value.filter((item) => confidenceTone(item.confidence) === 'ok').length,
)

const stopOverview = computed(() =>
  allItems.value.map((item, offset) => {
    const rawThumb = resolvePlacePrimaryPhoto(item.place?.name)
    return {
      offset,
      seq: item.position ?? offset + 1,
      name: item.place?.name ?? '未命名点位',
      thumb: rawThumb && !brokenPhotos.value[rawThumb] ? rawThumb : null,
    }
  }),
)

function photosForPlace(name?: string | null): readonly string[] {
  return resolvePlacePhotos(name).filter((url) => !brokenPhotos.value[url])
}

function currentPlacePhoto(offset: number, name?: string | null): string | null {
  const list = photosForPlace(name)
  if (!list.length) return null
  const idx = photoIndexByOffset.value[offset] ?? 0
  return list[idx] ?? list[0] ?? null
}

function pickPlacePhoto(offset: number, idx: number): void {
  photoIndexByOffset.value = { ...photoIndexByOffset.value, [offset]: idx }
}

const errorTitle = computed(() => (notFound.value ? '这条路线不存在或已下架' : '路线加载失败'))
/** 后端只允许路线作者置顶评论，管理员也不行 */
const isAuthor = computed(
  () => Boolean(detail.value?.author?.id) && detail.value?.author?.id === currentUser.value?.id,
)
const canPin = computed(() => isAuthor.value)
const forkLabel = computed(() => forkActionLabel(isAuthor.value))

function handleFork(): void {
  if (!detail.value) return
  openForkDialog({ routeId: routeId.value, isAuthor: isAuthor.value })
}

function scrollBehavior(): ScrollBehavior {
  if (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  ) {
    return 'auto'
  }
  return 'smooth'
}

function focusStop(offset: number | undefined): void {
  if (offset == null) return
  activeOffset.value = offset
  if (typeof document !== 'undefined') {
    const el = document.getElementById(`stop-${offset}`)
    el?.scrollIntoView({ behavior: scrollBehavior(), block: 'center' })
  }
}

/** 从时间线节点跳回侧栏/顶部地图，并高亮对应点位。 */
function locateOnMap(offset: number): void {
  activeOffset.value = offset
  mapDockEl.value?.scrollIntoView({ behavior: scrollBehavior(), block: 'start' })
}

function openPlaceQa(place: Schemas['PlaceDetail'], trigger?: EventTarget | null): void {
  qaTrigger.value = trigger instanceof HTMLElement ? trigger : null
  qaPlace.value = place
}

function closePlaceQa(): void {
  qaPlace.value = null
  qaTrigger.value = null
}

function onCommentCreated(): void {
  if (detail.value && typeof detail.value.comment_count === 'number') {
    detail.value = { ...detail.value, comment_count: detail.value.comment_count + 1 }
  }
}

async function toggleFavorite(): Promise<void> {
  if (!detail.value || favoriteBusy.value) return
  if (!isLoggedIn.value) {
    await router.push({ path: '/login', query: { redirect: route.fullPath } })
    return
  }
  const targetRouteId = routeId.value
  const target = !detail.value.is_favorited
  favoriteBusy.value = true
  favoriteHint.value = ''
  try {
    // 收藏接口返回 204，没有 body，收藏态与计数在本地同步翻转
    const next = await setRouteFavorite(targetRouteId, target)
    if (routeId.value !== targetRouteId) return
    if (detail.value) detail.value = favoriteState(detail.value, next)
    favoriteOk.value = true
    favoriteHint.value = next ? '已加入收藏' : '已取消收藏'
  } catch (error) {
    if (routeId.value !== targetRouteId) return
    favoriteOk.value = false
    favoriteHint.value = readError(error, '收藏失败，稍后再试')
  } finally {
    if (routeId.value === targetRouteId) favoriteBusy.value = false
  }
}
</script>

<template>
  <div class="route-detail">
    <div v-if="loading" class="stack">
      <div class="card"><Skeleton :lines="3" height="20px" /></div>
      <div class="card"><Skeleton :lines="5" /></div>
    </div>

    <div v-else-if="loadError" class="card">
      <EmptyState role="alert" :title="errorTitle" :hint="loadError">
        <RouterLink class="btn small back" to="/">返回路线列表</RouterLink>
      </EmptyState>
    </div>

    <template v-else-if="detail">
      <header class="card hero-card">
        <div class="crumb-row">
          <RouterLink to="/" custom v-slot="{ href, navigate }">
            <a :href="href" class="crumb-link" @click="navigate">← 发现</a>
          </RouterLink>
          <span class="badge channel-pill" :class="{ official: detail.channel === 'official' }">
            {{ channelLabel(detail.channel) }}
          </span>
        </div>

        <div class="hero-top">
          <div class="hero-main">
            <h1 class="title">{{ detail.title }}</h1>
            <p v-if="detail.summary" class="summary">{{ detail.summary }}</p>

            <div class="meta-bar muted">
              <span class="meta-item">
                <Icon name="user" :size="13" />
                <RouterLink
                  v-if="detail.author?.id"
                  class="author-link"
                  :to="`/users/${detail.author.id}`"
                >
                  {{ detail.author?.username ?? '匿名作者' }}
                </RouterLink>
                <span v-else>{{ detail.author?.username ?? '匿名作者' }}</span>
              </span>
              <span>·</span>
              <span class="num">{{ detail.comment_count ?? 0 }} 条评论</span>
              <span>·</span>
              <span class="num">{{ detail.favorite_count ?? 0 }} 次收藏</span>
            </div>

            <div v-if="detail.theme_tags?.length || detail.audience?.length" class="chips tag-group">
              <RouterLink
                v-for="tag in detail.theme_tags ?? []"
                :key="'t-' + tag"
                class="chip"
                :to="{ path: '/', query: { theme: tag } }"
              >
                {{ tag }}
              </RouterLink>
              <span v-for="aud in detail.audience ?? []" :key="'a-' + aud" class="badge aud-tag">
                {{ audienceLabel(aud) }}
              </span>
            </div>
          </div>

          <div class="hero-visual">
            <div class="hero-photo-frame">
              <RouteCover
                :id="detail.id ?? routeId"
                :title="detail.title"
                :tags="detail.theme_tags ?? []"
                :cover-url="detail.cover_url"
                variant="hero"
                eager
                :alt="detail.title || '路线封面'"
                class="hero-photo"
              />
              <span class="hero-photo-tag">路线封面</span>
            </div>
            <div class="hero-actions">
              <button
                class="btn small fav-btn"
                :class="{ ghost: detail.is_favorited }"
                type="button"
                :disabled="favoriteBusy"
                :aria-pressed="Boolean(detail.is_favorited)"
                @click="toggleFavorite"
              >
                <Icon name="heart" :size="14" />
                {{ detail.is_favorited ? '已收藏' : '收藏' }}
              </button>
              <button
                class="btn ghost small"
                type="button"
                :aria-label="`${forkLabel}：${detail.title}`"
                @click="handleFork"
              >
                {{ forkLabel }}
              </button>
              <span
                v-if="favoriteHint"
                :role="favoriteOk ? 'status' : 'alert'"
                :class="favoriteOk ? 'ok-text' : 'error-text'"
              >
                {{ favoriteHint }}
              </span>
            </div>
          </div>
        </div>

        <div class="kpi-grid num">
          <div class="kpi-tile">
            <span class="kpi-label"><Icon name="clock" :size="13" /> 总时长</span>
            <strong class="kpi-val">{{ durationLabel(detail.duration_minutes) }}</strong>
          </div>
          <div class="kpi-tile">
            <span class="kpi-label"><Icon name="pin" :size="13" /> 站点总数</span>
            <strong class="kpi-val">{{ allItems.length }} 站</strong>
          </div>
          <div class="kpi-tile">
            <span class="kpi-label"><Icon name="wallet" :size="13" /> 预估花费</span>
            <strong class="kpi-val">{{ priceText }}</strong>
          </div>
          <div class="kpi-tile">
            <span class="kpi-label"><Icon name="check" :size="13" /> 来源核验</span>
            <strong class="kpi-val">{{ verifiedCount }} / {{ allItems.length }}</strong>
          </div>
        </div>
      </header>

      <div class="detail-split">
        <div class="timeline-col">
          <h3 class="section-title flush-top">路线节点</h3>
          <p v-if="!days.length" class="muted">这条路线还没有排节点。</p>

          <section v-for="(day, dIdx) in days" :key="day.day_index ?? dIdx" class="card day-card">
            <p class="day-head">
              <span>{{ dayLabel(day.day_index) }}</span>
              <span class="badge num">{{ day.items?.length ?? 0 }} 个点位</span>
            </p>
            <ol class="timeline">
              <li
                v-for="(item, index) in day.items ?? []"
                :id="'stop-' + (dayOffsets[dIdx] + index)"
                :key="(item.place?.id ?? 'item') + '-' + index"
                class="node"
                :class="{ 'is-active': activeOffset === dayOffsets[dIdx] + index }"
                tabindex="0"
                @mouseenter="activeOffset = dayOffsets[dIdx] + index"
                @focusin="activeOffset = dayOffsets[dIdx] + index"
                @click="activeOffset = dayOffsets[dIdx] + index"
              >
                <div class="node-card">
                  <div class="node-head">
                    <span class="seq num">{{ item.position ?? index + 1 }}</span>
                    <strong class="place-name">{{ item.place?.name ?? '未命名点位' }}</strong>
                    <span v-if="item.place?.district" class="muted">· {{ item.place.district }}</span>
                    <span class="time mono">{{ startTimeLabel(item.start_time) }}</span>
                    <span class="badge conf-pill" :class="'tone-' + confidenceTone(item.confidence)">
                      {{ confidenceLabel(item.confidence) }}
                    </span>
                  </div>

                  <div class="facts-pills num">
                    <span class="fact-chip">
                      <Icon name="clock" :size="12" /> 停留 {{ durationLabel(item.stay_minutes) }}
                    </span>
                    <span class="fact-chip">
                      <Icon name="route" :size="12" /> {{ transportLabel(item.transport) }}
                    </span>
                    <span class="fact-chip">
                      <Icon name="wallet" :size="12" /> {{ moneyRange(item.price_min, item.price_max) }}
                    </span>
                  </div>

                  <div
                    v-if="currentPlacePhoto(dayOffsets[dIdx] + index, item.place?.name)"
                    class="place-showcase"
                  >
                    <div class="place-main-shot">
                      <img
                        :src="currentPlacePhoto(dayOffsets[dIdx] + index, item.place?.name)!"
                        :alt="item.place?.name ?? ''"
                        loading="lazy"
                        @error="markPhotoBroken(currentPlacePhoto(dayOffsets[dIdx] + index, item.place?.name))"
                      />
                      <span class="shot-badge">实景参考 · 高德</span>
                    </div>
                    <div
                      v-if="photosForPlace(item.place?.name).length > 1"
                      class="place-thumbs"
                      aria-label="切换景点实景角度"
                    >
                      <button
                        v-for="(ph, pIdx) in photosForPlace(item.place?.name)"
                        :key="ph"
                        type="button"
                        class="thumb-btn"
                        :class="{ active: (photoIndexByOffset[dayOffsets[dIdx] + index] ?? 0) === pIdx }"
                        @click.stop="pickPlacePhoto(dayOffsets[dIdx] + index, pIdx)"
                      >
                        <img :src="ph" alt="" loading="lazy" @error="markPhotoBroken(ph)" />
                      </button>
                    </div>
                  </div>

                  <p v-if="item.note" class="node-note">作者备注：{{ item.note }}</p>
                  <p v-if="item.place?.open_hours" class="muted open-hours">
                    开放时间：{{ item.place.open_hours }}
                    <span v-if="item.place.open_hours_verified_at">
                      （核验于 {{ shortDate(item.place.open_hours_verified_at) }}）
                    </span>
                  </p>

                  <div class="node-foot">
                    <details v-if="item.place" class="sources">
                      <summary>文化说明与来源（{{ item.place?.facts?.length ?? 0 }} 条）</summary>
                      <p v-if="item.place?.summary" class="muted place-summary">
                        {{ item.place?.summary }}
                      </p>
                      <ul v-if="item.place?.facts?.length" class="fact-list">
                        <li v-for="fact in item.place.facts" :key="fact.id">
                          <p class="claim">
                            {{ fact.claim }}
                            <span class="badge" :class="'tone-' + confidenceTone(fact.confidence)">
                              {{ confidenceLabel(fact.confidence) }}
                            </span>
                          </p>
                          <ul v-if="fact.sources?.length" class="source-list">
                            <li v-for="(source, sourceIndex) in fact.sources" :key="sourceIndex">
                              <a v-if="source.url" :href="source.url" target="_blank" rel="noreferrer">
                                {{ source.title ?? source.url }}
                              </a>
                              <span v-else>{{ source.title ?? '未命名来源' }}</span>
                              <span v-if="source.publisher" class="muted"> · {{ source.publisher }}</span>
                            </li>
                          </ul>
                          <p v-else class="muted no-source">暂无来源</p>
                        </li>
                      </ul>
                      <p v-else class="muted no-source">暂无来源</p>
                    </details>

                    <div v-if="item.place" class="node-actions">
                      <button
                        v-if="item.place && Number.isFinite(item.place.lat) && Number.isFinite(item.place.lon)"
                        type="button"
                        class="btn ghost small nav"
                        @click="locateOnMap(dayOffsets[dIdx] + index)"
                      >
                        <Icon name="map" :size="13" />
                        定位到地图
                      </button>
                      <button
                        type="button"
                        class="btn ghost small"
                        :aria-label="'问问这站的历史：' + item.place.name"
                        @click.stop="openPlaceQa(item.place, $event.currentTarget)"
                      >
                        <Icon name="chat" :size="13" />
                        问问这站的历史
                      </button>
                      <a
                        class="btn ghost small nav"
                        :href="amapMarkerUrl(item.place.name, item.place.lat, item.place.lon, item.place.crs)"
                        target="_blank"
                        rel="noreferrer"
                      >
                        <Icon name="map" :size="13" />
                        在地图里打开
                      </a>
                    </div>
                  </div>
                </div>
              </li>
            </ol>
          </section>
        </div>

        <aside class="map-col">
          <div ref="mapDockEl" class="sticky-dock">
            <div class="card map-card">
              <div class="dock-head">
                <h3 class="section-title flush">点位示意</h3>
                <span class="muted">悬停或点击双向联动</span>
              </div>
              <RouteMap
                v-if="mapPins.length"
                :pins="mapPins"
                :active-pin="activePinIndex"
                @select="(i) => focusStop(pinOffsets[i])"
              />
              <p v-else class="muted">这条路线还没有带坐标的节点。</p>
            </div>

            <div v-if="stopOverview.length" class="card overview-card">
              <p class="dock-sub">站点速览</p>
              <ol class="stop-index-list">
                <li v-for="stop in stopOverview" :key="stop.offset">
                  <button
                    type="button"
                    class="stop-btn"
                    :class="{ active: activeOffset === stop.offset }"
                    @mouseenter="activeOffset = stop.offset"
                    @click="focusStop(stop.offset)"
                  >
                    <span class="stop-dot num">{{ stop.seq }}</span>
                    <img
                      v-if="stop.thumb"
                      :src="stop.thumb"
                      alt=""
                      class="stop-mini-img"
                      loading="lazy"
                      @error="markPhotoBroken(stop.thumb)"
                    />
                    <span class="stop-name">{{ stop.name }}</span>
                  </button>
                </li>
              </ol>
            </div>
          </div>
        </aside>
      </div>

      <section class="comments-wrap">
        <h3 class="section-title">评论</h3>
        <CommentThread :route-id="routeId" :can-pin="canPin" @created="onCommentCreated" />
      </section>
    </template>

    <PlaceQaDrawer
      :open="qaPlace !== null"
      :place="qaPlace"
      :trigger="qaTrigger"
      @close="closePlaceQa"
    />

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
.route-detail {
  min-width: 0;
}

.hero-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 18px 20px;
}

.crumb-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.crumb-link {
  font-size: 13px;
  font-weight: 500;
  color: var(--muted);
  transition: color 140ms ease;
}

.crumb-link:hover {
  color: var(--brand);
}

.channel-pill.official {
  background: var(--brand-soft);
  color: var(--brand);
}

.hero-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.hero-main {
  flex: 1 1 320px;
  min-width: 0;
}

.title {
  margin: 0;
  font-size: 22px;
  font-weight: 700;
  line-height: 1.3;
}

.summary {
  margin: 8px 0 0;
  font-size: 14px;
  line-height: 1.6;
  color: var(--ink-2);
}

.meta-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
  margin-top: 10px;
}

.meta-item {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.tag-group {
  margin-top: 10px;
}

.aud-tag {
  height: 28px;
  background: #f1f5f9;
  color: var(--ink-2);
}

.hero-visual {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 10px;
  flex-shrink: 0;
}

.hero-photo-frame {
  position: relative;
  width: 268px;
  height: 152px;
  border-radius: 12px;
  overflow: hidden;
  border: 1px solid var(--line-soft);
  box-shadow: var(--shadow-sm);
}

.hero-photo {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.hero-photo-tag {
  position: absolute;
  right: 8px;
  bottom: 8px;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 500;
  color: #fff;
  background: rgba(15, 23, 42, 0.62);
  backdrop-filter: blur(6px);
}

.hero-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.place-showcase {
  margin: 10px 0 8px;
  display: flex;
  gap: 8px;
  align-items: stretch;
}

.place-main-shot {
  position: relative;
  flex: 1;
  height: 186px;
  border-radius: 10px;
  overflow: hidden;
  background: #e2e8f0;
}

.place-main-shot img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.shot-badge {
  position: absolute;
  left: 8px;
  bottom: 8px;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  color: #fff;
  background: rgba(15, 23, 42, 0.58);
  backdrop-filter: blur(6px);
}

.place-thumbs {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 74px;
  flex-shrink: 0;
}

.thumb-btn {
  flex: 1;
  padding: 0;
  border: 2px solid transparent;
  border-radius: 8px;
  overflow: hidden;
  cursor: pointer;
  background: #e2e8f0;
  opacity: 0.72;
  transition: opacity 140ms ease, border-color 140ms ease;
}

.thumb-btn:hover,
.thumb-btn.active {
  opacity: 1;
  border-color: var(--brand);
}

.thumb-btn img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.stop-mini-img {
  width: 26px;
  height: 26px;
  border-radius: 6px;
  object-fit: cover;
  flex-shrink: 0;
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
  padding-top: 12px;
  border-top: 1px solid var(--line-soft);
}

.kpi-tile {
  background: #f8fafc;
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  padding: 9px 12px;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.kpi-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
  color: var(--muted);
}

.kpi-val {
  font-size: 15px;
  font-weight: 650;
  color: var(--ink);
}

.detail-split {
  display: grid;
  grid-template-columns: minmax(0, 62fr) minmax(0, 38fr);
  gap: 18px;
  align-items: start;
  margin-top: 4px;
}

.timeline-col,
.map-col {
  min-width: 0;
}

.sticky-dock {
  position: sticky;
  top: 76px;
  scroll-margin-top: 84px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.dock-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
}

.section-title.flush,
.section-title.flush-top {
  margin: 0 0 10px;
}

.dock-head .section-title.flush {
  margin: 0;
}

.dock-sub {
  margin: 0 0 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
}

.stop-index-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.stop-btn {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--ink-2);
  font-size: 13px;
  text-align: left;
  cursor: pointer;
  transition: background-color 140ms ease, border-color 140ms ease, color 140ms ease;
}

.stop-btn:hover,
.stop-btn.active {
  background: var(--brand-soft);
  border-color: rgba(37, 99, 235, 0.25);
  color: var(--brand);
}

.stop-dot {
  width: 20px;
  height: 20px;
  border-radius: 999px;
  background: #e2e8f0;
  color: var(--ink);
  font-size: 11px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.stop-btn.active .stop-dot {
  background: var(--brand);
  color: #fff;
}

.stop-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.day-card {
  padding: 16px;
}

.day-head {
  margin: 0 0 12px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 14.5px;
  font-weight: 650;
}

.timeline {
  list-style: none;
  margin: 0;
  padding: 0 0 0 12px;
  border-left: 2px solid var(--line);
}

.node {
  position: relative;
  padding: 0 0 14px 16px;
  outline: none;
}

.node:last-child {
  padding-bottom: 0;
}

.node::before {
  content: '';
  position: absolute;
  left: -7px;
  top: 14px;
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: var(--surface);
  border: 2.5px solid var(--muted);
  transition: border-color 150ms ease, background-color 150ms ease, transform 150ms ease;
}

.node.is-active::before {
  border-color: var(--brand);
  background: var(--brand);
  transform: scale(1.15);
}

.node-card {
  padding: 12px 14px;
  border-radius: 12px;
  border: 1px solid var(--line-soft);
  background: #f8fafc;
  transition: border-color 150ms ease, background-color 150ms ease, box-shadow 150ms ease;
}

.node.is-active .node-card {
  background: var(--surface);
  border-color: rgba(37, 99, 235, 0.45);
  box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.1);
}

.node-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
}

.seq {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 22px;
  height: 22px;
  padding: 0 6px;
  border-radius: 999px;
  background: var(--night);
  color: #fff;
  font-size: 11.5px;
  font-weight: 650;
}

.node.is-active .seq {
  background: var(--brand);
}

.place-name {
  font-size: 15px;
  color: var(--ink);
}

.time {
  color: var(--muted);
}

.conf-pill {
  margin-left: auto;
}

.facts-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 8px 0 6px;
}

.fact-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 9px;
  border-radius: 999px;
  background: var(--surface);
  border: 1px solid var(--line);
  font-size: 12px;
  color: var(--ink-2);
}

.tone-ok {
  color: var(--ok);
  background: var(--ok-soft);
}

.tone-warn {
  color: var(--amber);
  background: var(--amber-soft);
}

.tone-dim {
  color: var(--muted);
  background: #f1f5f9;
}

.node-note {
  margin: 6px 0;
  padding: 7px 11px;
  border-left: 3px solid var(--brand);
  background: var(--brand-soft);
  border-radius: 0 8px 8px 0;
  font-size: 13px;
  line-height: 1.5;
  color: var(--ink);
}

.open-hours {
  margin: 4px 0 6px;
  font-size: 12.5px;
}

.node-foot {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 8px;
}

.node-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.sources {
  flex: 1 1 220px;
  font-size: 13px;
}

.sources summary {
  cursor: pointer;
  color: var(--brand);
  font-weight: 500;
}

.place-summary {
  margin: 8px 0 6px;
  line-height: 1.6;
}

.fact-list,
.source-list {
  margin: 6px 0;
  padding-left: 18px;
  line-height: 1.6;
}

.source-list a {
  color: var(--brand);
  text-decoration: underline;
  text-underline-offset: 2px;
}

.claim {
  margin: 0 0 4px;
}

.no-source {
  margin: 4px 0;
}

.ok-text {
  color: var(--ok);
  font-size: 12.5px;
}

.back {
  margin-top: 10px;
}

.author-link {
  color: var(--brand);
  font-weight: 500;
  text-decoration: underline;
  text-underline-offset: 2px;
}

.comments-wrap {
  margin-top: 6px;
}

@media (max-width: 1023px) {
  .detail-split {
    grid-template-columns: 1fr;
  }

  .map-col {
    order: -1;
  }

  .sticky-dock {
    position: static;
  }

  .kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .hero-visual {
    width: 100%;
    align-items: flex-start;
  }

  .hero-photo-frame {
    width: 100%;
    height: 176px;
  }

  .place-main-shot {
    height: 156px;
  }

  .place-thumbs {
    width: 60px;
  }

  .hero-actions {
    align-items: center;
  }
}
</style>
