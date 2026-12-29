<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  getLoadedAmap,
  hasAmapKey,
  loadAmap,
  type AmapMap,
  type AmapMarker,
  type AmapNamespace,
  type AmapPolyline,
} from '@/modules/route-map/amap-loader'
import { bindAmapTrackpadGestures } from '@/modules/route-map/wheel-gesture'
import { toAmapCoord } from '@/shared/geo'

import { findEntryByPinIndex, type MapPin } from './logic'

const props = withDefaults(
  defineProps<{
    pins: MapPin[]
    activePin?: number | null
    polylines?: [number, number][][]
    forceFallback?: boolean
  }>(),
  { activePin: null, polylines: () => [], forceFallback: false },
)

const emit = defineEmits<{
  select: [index: number]
}>()

// 与 projectPoints 的默认 view 保持一致，两边都改才生效
const VIEW = 100
const FALLBACK_NOTICE = '在线地图暂不可用，已切换为点位示意图'

const isClient = typeof window !== 'undefined'
const shouldUseAmapInitially =
  isClient && !props.forceFallback && hasAmapKey() && props.pins.some(
    (pin) => typeof pin.lat === 'number' && typeof pin.lon === 'number' && Number.isFinite(pin.lat) && Number.isFinite(pin.lon),
  )

// 客户端有 Key 时不再先闪一帧 SVG 示意图：预热就绪直接进 amap，仍在下载则展示柔和加载态
const mode = ref<'svg' | 'loading' | 'amap'>(
  shouldUseAmapInitially ? (getLoadedAmap() ? 'amap' : 'loading') : 'svg',
)
const fallbackNotice = ref('')
const stageEl = ref<HTMLElement | null>(null)
const mapEl = ref<HTMLElement | null>(null)

const trackPoints = computed(() => props.pins.map((pin) => `${pin.x},${pin.y}`).join(' '))
const activeLabel = computed(() => {
  if (props.activePin == null || props.activePin < 0 || props.activePin >= props.pins.length) {
    return null
  }
  return props.pins[props.activePin]
})

/** SVG 按 DOM 顺序绘制：选中点位排到末尾置顶，避免被后续相邻点遮挡；未选中时保持原序。 */
const orderedPins = computed(() => {
  const list = props.pins.map((pin, origIdx) => ({ pin, origIdx }))
  const active = props.activePin
  if (active == null || active < 0 || active >= list.length) return list
  return [...list.slice(0, active), ...list.slice(active + 1), list[active]]
})

interface ResolvedPin {
  pin: MapPin
  idx: number
  coord: { lat: number; lon: number }
}

/** 只有带有限坐标的点才能进高德模式；坐标系统一在这里纠偏成 GCJ-02。 */
const validPins = computed<ResolvedPin[]>(() => {
  const result: ResolvedPin[] = []
  props.pins.forEach((pin, idx) => {
    if (typeof pin.lat !== 'number' || typeof pin.lon !== 'number') return
    if (!Number.isFinite(pin.lat) || !Number.isFinite(pin.lon)) return
    result.push({ pin, idx, coord: toAmapCoord(pin.lat, pin.lon, pin.crs) })
  })
  return result
})

const modeLabel = computed(() => {
  if (mode.value === 'amap') return '高德地图'
  if (mode.value === 'loading') return '地图加载中'
  return '点位示意图'
})

let map: AmapMap | null = null
let unbindGestures: (() => void) | null = null
let amapCtor: AmapNamespace | null = null
let markerEntries: { idx: number; pin: MapPin; coord: { lat: number; lon: number }; marker: AmapMarker }[] = []
let routeLines: AmapPolyline[] = []
let loading = false
let destroyed = false
let redrawQueued = false

function createMarkerElement(pin: MapPin, active: boolean): HTMLElement | null {
  if (typeof document === 'undefined') return null
  const el = document.createElement('div')
  el.className = active ? 'route-pin is-active' : 'route-pin'
  el.textContent = String(pin.index)
  el.setAttribute('aria-hidden', 'true')
  return el
}

function toAmapPath(line: [number, number][]): [number, number][] {
  const path: [number, number][] = []
  for (const point of line) {
    if (!Array.isArray(point) || point.length < 2) continue
    const lat = point[0]
    const lon = point[1]
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) continue
    const coord = toAmapCoord(lat, lon)
    path.push([coord.lon, coord.lat])
  }
  return path
}

function clearOverlays(): void {
  for (const entry of markerEntries) entry.marker.setMap(null)
  for (const line of routeLines) line.setMap(null)
  markerEntries = []
  routeLines = []
}

function drawOverlays(fit: boolean): void {
  if (!map || !amapCtor) return
  clearOverlays()
  const AMap = amapCtor

  for (const entry of validPins.value) {
    const marker = new AMap.Marker({
      position: new AMap.LngLat(entry.coord.lon, entry.coord.lat),
      content: createMarkerElement(entry.pin, entry.idx === props.activePin) ?? String(entry.pin.index),
      anchor: 'center',
      title: `${entry.pin.index}. ${entry.pin.name}`,
      zIndex: entry.idx === props.activePin ? 120 : 100,
    })
    marker.on('click', () => emit('select', entry.idx))
    marker.setMap(map)
    markerEntries.push({ ...entry, marker })
  }

  const realLines = props.polylines.map(toAmapPath).filter((line) => line.length >= 2)
  let paths: [number, number][][] = realLines
  if (!paths.length) {
    const sequence = validPins.value.map(
      (entry) => [entry.coord.lon, entry.coord.lat] as [number, number],
    )
    paths = sequence.length >= 2 ? [sequence] : []
  }

  for (const path of paths) {
    const line = new AMap.Polyline({
      path,
      strokeColor: '#2563eb',
      strokeWeight: 4,
      strokeOpacity: 0.78,
      lineJoin: 'round',
      lineCap: 'round',
      showDir: false,
      zIndex: 50,
    })
    line.setMap(map)
    routeLines.push(line)
  }

  if (fit) {
    map.setFitView([...markerEntries.map((entry) => entry.marker), ...routeLines])
  }
}

function refreshActive(pan: boolean): void {
  if (!map) return
  const active = props.activePin
  for (const entry of markerEntries) {
    const content = createMarkerElement(entry.pin, entry.idx === active)
    if (content) entry.marker.setContent(content)
  }
  if (!pan || active == null) return
  const target = findEntryByPinIndex(markerEntries, active)
  if (target) map.panTo([target.coord.lon, target.coord.lat])
}

function scheduleRedraw(): void {
  if (redrawQueued) return
  redrawQueued = true
  queueMicrotask(() => {
    redrawQueued = false
    if (destroyed || mode.value !== 'amap' || !map) return
    if (!validPins.value.length) {
      fallbackToSvg(false)
      return
    }
    drawOverlays(true)
    refreshActive(false)
  })
}

function destroyMap(): void {
  unbindGestures?.()
  unbindGestures = null
  clearOverlays()
  if (map) {
    map.destroy()
    map = null
  }
  amapCtor = null
}

function fallbackToSvg(showNotice: boolean): void {
  destroyMap()
  mode.value = 'svg'
  if (showNotice) fallbackNotice.value = FALLBACK_NOTICE
}

function mountMapInstance(AMap: AmapNamespace): void {
  if (destroyed || !mapEl.value || !validPins.value.length) return
  try {
    amapCtor = AMap
    const first = validPins.value[0]
    map = new AMap.Map(mapEl.value, {
      zoom: 13,
      center: [first.coord.lon, first.coord.lat],
      resizeEnable: true,
      scrollWheel: false,
      viewMode: '2D',
    })
    unbindGestures = bindAmapTrackpadGestures(mapEl.value, map)
    drawOverlays(true)
    refreshActive(false)
  } catch {
    fallbackToSvg(true)
  }
}

async function activateAmap(): Promise<void> {
  if (loading || destroyed || map) return
  if (props.forceFallback || !hasAmapKey() || !validPins.value.length) {
    mode.value = 'svg'
    return
  }

  // 预热已就绪：直接同步初始化高德地图，消除额外微任务与 SVG 闪切
  const ready = getLoadedAmap()
  if (ready) {
    if (mode.value !== 'amap') {
      mode.value = 'amap'
      await nextTick()
    }
    mountMapInstance(ready)
    return
  }

  loading = true
  mode.value = 'loading'
  let AMap: AmapNamespace | null = null
  try {
    AMap = await loadAmap()
  } catch {
    AMap = null
  }
  loading = false
  if (destroyed) return
  if (!AMap) {
    fallbackToSvg(true)
    return
  }
  // mapEl 由 v-if="mode === 'amap'" 渲染，必须先把 mode 切过去才能在 nextTick 后拿到容器
  if (props.forceFallback || !validPins.value.length) {
    mode.value = 'svg'
    return
  }

  mode.value = 'amap'
  await nextTick()
  mountMapInstance(AMap)
}

onMounted(() => {
  if (props.forceFallback || !hasAmapKey() || !validPins.value.length) return
  void activateAmap()
})

watch(
  () => props.pins,
  () => {
    if (mode.value !== 'amap') return
    if (!validPins.value.length) {
      fallbackToSvg(false)
      return
    }
    scheduleRedraw()
  },
  { deep: true },
)

watch(
  () => props.polylines,
  () => {
    if (mode.value === 'amap') scheduleRedraw()
  },
  { deep: true },
)

watch(
  () => props.activePin,
  () => {
    if (mode.value === 'amap') refreshActive(true)
  },
)

watch(
  () => props.forceFallback,
  (forced) => {
    if (!forced) return
    if (mode.value !== 'svg') fallbackToSvg(false)
  },
)

onBeforeUnmount(() => {
  destroyed = true
  destroyMap()
})
</script>

<template>
  <figure class="map-wrap">
    <div ref="stageEl" class="map-stage">
      <div
        v-if="mode === 'amap'"
        ref="mapEl"
        class="amap-map"
        role="region"
        aria-label="路线高德地图"
      ></div>

      <div
        v-else-if="mode === 'loading'"
        class="amap-map amap-loading"
        role="status"
        aria-label="正在加载高德地图"
      >
        <span class="amap-loading-text">正在加载高德地图…</span>
      </div>

      <svg
        v-else
        class="map"
        :viewBox="'0 0 ' + VIEW + ' ' + VIEW"
        role="img"
        aria-label="路线点位示意图"
        preserveAspectRatio="xMidYMid meet"
      >
        <rect x="0" y="0" :width="VIEW" :height="VIEW" class="map-bg" />
        <g class="grid">
          <line v-for="n in 4" :key="'v' + n" :x1="n * 20" y1="0" :x2="n * 20" :y2="VIEW" />
          <line v-for="n in 4" :key="'h' + n" x1="0" :y1="n * 20" :x2="VIEW" :y2="n * 20" />
        </g>

        <polyline v-if="pins.length > 1" :points="trackPoints" class="track" />

        <g
          v-for="{ pin, origIdx } in orderedPins"
          :key="`${origIdx}-${pin.index}`"
          class="pin-group"
          role="button"
          tabindex="0"
          :aria-label="`${pin.index}. ${pin.name}`"
          @click="emit('select', origIdx)"
          @keydown.enter.prevent="emit('select', origIdx)"
          @keydown.space.prevent="emit('select', origIdx)"
        >
          <title>{{ pin.index }}. {{ pin.name }}</title>
          <circle
            v-if="origIdx === activePin"
            :cx="pin.x"
            :cy="pin.y"
            r="8.2"
            class="pin-pulse"
          />
          <circle :cx="pin.x" :cy="pin.y" r="7.2" class="pin-focus-ring" />
          <circle
            :cx="pin.x"
            :cy="pin.y"
            :r="origIdx === activePin ? 5.6 : 4.6"
            class="pin-dot"
            :class="{ 'is-active': origIdx === activePin }"
          />
          <text :x="pin.x" :y="pin.y + 1.7" class="pin-index">{{ pin.index }}</text>
        </g>
      </svg>

      <div v-if="activeLabel && mode === 'svg'" class="active-pill">
        <span class="active-num num">{{ activeLabel.index }}</span>
        <span>{{ activeLabel.name }}</span>
      </div>
      <span class="mode-note">{{ modeLabel }}</span>
    </div>

    <p v-if="fallbackNotice" class="fallback-notice" role="status">{{ fallbackNotice }}</p>

    <figcaption v-if="mode === 'svg'" class="muted">
      仅展示点位，不代表最短路径或实时路况；需要导航请用每个节点的「在地图里打开」。
    </figcaption>
    <figcaption v-else class="muted">
      在线地图由高德提供；路线仅供参考，出行请以实时路况为准。
    </figcaption>
  </figure>
</template>

<style scoped>
.map-wrap {
  margin: 0;
}

.map-stage {
  position: relative;
}

.map {
  display: block;
  width: 100%;
  height: auto;
  aspect-ratio: 1 / 1;
  max-height: 320px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: linear-gradient(145deg, #f8fafc 0%, #eff6ff 100%);
}

.amap-map {
  width: 100%;
  height: 320px;
  border: 1px solid var(--line);
  border-radius: 12px;
  overflow: hidden;
  background: #eff6ff;
  animation: amap-fade-in 200ms cubic-bezier(0.22, 1, 0.36, 1);
}

@keyframes amap-fade-in {
  from {
    opacity: 0;
  }
  to {
    opacity: 1;
  }
}

@media (prefers-reduced-motion: reduce) {
  .amap-map {
    animation: none;
  }
}

.amap-loading {
  display: flex;
  align-items: center;
  justify-content: center;
  background: linear-gradient(145deg, #f8fafc 0%, #eff6ff 100%);
}

.amap-loading-text {
  font-size: 13px;
  color: var(--muted, #64748b);
}

.map-bg {
  fill: transparent;
}

.grid line {
  stroke: rgba(100, 116, 139, 0.16);
  stroke-width: 0.4;
}

.track {
  fill: none;
  stroke: rgba(37, 99, 235, 0.45);
  stroke-width: 1.1;
  stroke-dasharray: 2.4 2;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.pin-group {
  cursor: pointer;
  outline: none;
}

.pin-group:focus,
.pin-group:focus-visible {
  outline: none;
}

.pin-focus-ring {
  fill: none;
  stroke: var(--brand);
  stroke-width: 1.1;
  stroke-dasharray: 2 1.2;
  opacity: 0;
  pointer-events: none;
  transition: opacity 150ms ease;
}

.pin-group:focus-visible .pin-focus-ring {
  opacity: 0.9;
}

.pin-pulse {
  fill: rgba(37, 99, 235, 0.22);
  stroke: rgba(37, 99, 235, 0.55);
  stroke-width: 0.6;
  transform-box: fill-box;
  transform-origin: center;
  animation: map-pulse 1.5s ease-out infinite;
}

@keyframes map-pulse {
  0% {
    transform: scale(0.78);
    opacity: 0.95;
  }
  100% {
    transform: scale(1.38);
    opacity: 0;
  }
}

.pin-dot {
  fill: var(--night);
  stroke: #fff;
  stroke-width: 1;
  transition: fill 150ms ease;
}

.pin-group:hover .pin-dot,
.pin-dot.is-active {
  fill: var(--brand);
}

.pin-index {
  fill: #fff;
  font-size: 4.3px;
  font-weight: 700;
  text-anchor: middle;
  pointer-events: none;
}

.active-pill {
  position: absolute;
  left: 10px;
  bottom: 10px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 999px;
  background: rgba(15, 23, 42, 0.86);
  color: #fff;
  font-size: 12px;
  font-weight: 500;
  backdrop-filter: blur(8px);
  max-width: calc(100% - 100px);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.active-num {
  width: 18px;
  height: 18px;
  border-radius: 999px;
  background: var(--brand);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  font-weight: 700;
  flex-shrink: 0;
}

.mode-note {
  position: absolute;
  right: 10px;
  bottom: 10px;
  padding: 2px 8px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.88);
  color: #64748b;
  font-size: 11px;
  line-height: 1.6;
  pointer-events: none;
  backdrop-filter: blur(6px);
}

/* 高德 Marker 的内容由 JS 插入，没有 scoped 属性，需用 :deep 命中 */
:deep(.route-pin) {
  width: 28px;
  height: 28px;
  border-radius: 999px;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--night, #0f172a);
  color: #fff;
  border: 2px solid #fff;
  box-shadow: 0 1px 5px rgba(15, 23, 42, 0.35);
  font-size: 12px;
  font-weight: 700;
  line-height: 1;
  transition: transform 150ms ease, background-color 150ms ease;
}

:deep(.route-pin.is-active) {
  background: var(--brand, #2563eb);
  transform: scale(1.25);
}

.fallback-notice {
  margin: 8px 0 0;
  font-size: 12px;
  line-height: 1.5;
  color: #64748b;
}

figcaption {
  margin-top: 8px;
  font-size: 12px;
  line-height: 1.5;
}

@media (prefers-reduced-motion: reduce) {
  .pin-pulse {
    animation: none;
  }

  :deep(.route-pin) {
    transition: none;
  }
}
</style>
