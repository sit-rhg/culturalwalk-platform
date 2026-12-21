<script setup lang="ts">
import { computed } from 'vue'
import type { MapPin } from './logic'

const props = withDefaults(
  defineProps<{
    pins: MapPin[]
    activePin?: number | null
  }>(),
  { activePin: null },
)

const emit = defineEmits<{
  select: [index: number]
}>()

// 与 projectPoints 的默认 view 保持一致，两边都改才生效
const VIEW = 100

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
</script>

<template>
  <figure class="map-wrap">
    <div class="map-stage">
      <svg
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

      <div v-if="activeLabel" class="active-pill">
        <span class="active-num num">{{ activeLabel.index }}</span>
        <span>{{ activeLabel.name }}</span>
      </div>
    </div>

    <figcaption class="muted">
      仅展示点位，不代表最短路径或实时路况；需要导航请用每个节点的「在地图里打开」。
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
  max-width: calc(100% - 20px);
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

figcaption {
  margin-top: 8px;
  font-size: 12px;
  line-height: 1.5;
}
</style>
