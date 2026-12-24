<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { resolveRouteCover } from '@/shared/demo-photos'
import Icon from '@/shared/ui/Icon.vue'
import { coverPattern } from './cover'

const props = withDefaults(
  defineProps<{
    id: string
    title?: string | null
    tags?: readonly string[]
    coverUrl?: string | null
    variant?: 'card' | 'hero'
    eager?: boolean
    alt?: string
  }>(),
  {
    title: null,
    tags: () => [],
    coverUrl: null,
    variant: 'card',
    eager: false,
    alt: '',
  },
)

const imgBroken = ref(false)
const hasAlt = computed(() => props.alt.trim().length > 0)
watch(
  () => [props.id, props.title, props.coverUrl],
  () => {
    imgBroken.value = false
  },
)

const effectiveCoverUrl = computed(() => {
  if (imgBroken.value) return null
  return resolveRouteCover({
    id: props.id,
    title: props.title,
    coverUrl: props.coverUrl,
    tags: props.tags,
  })
})

const pattern = computed(() => coverPattern(props.id, props.tags))
const gradId = computed(() => {
  const safe = props.id.replace(/[^a-zA-Z0-9_-]/g, '') || 'default'
  return `cw-cov-${props.variant}-${safe.slice(0, 12)}`
})
const glowId = computed(() => `${gradId.value}-glow`)
</script>

<template>
  <div
    class="route-cover"
    :class="`variant-${variant}`"
    :aria-hidden="hasAlt ? undefined : 'true'"
  >
    <template v-if="effectiveCoverUrl">
      <img
        :src="effectiveCoverUrl"
        :alt="alt"
        :loading="eager ? 'eager' : 'lazy'"
        decoding="async"
        class="cover-img"
        @error="imgBroken = true"
      />
      <div v-if="variant === 'card'" class="photo-vignette"></div>
    </template>
    <svg
      v-else
      class="cover-svg"
      viewBox="0 0 100 100"
      preserveAspectRatio="xMidYMid slice"
    >
      <defs>
        <linearGradient :id="gradId" x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" :stop-color="variant === 'hero' ? '#0f172a' : pattern.palette.from" />
          <stop offset="100%" :stop-color="variant === 'hero' ? '#1e293b' : pattern.palette.to" />
        </linearGradient>
        <radialGradient :id="glowId" cx="78%" cy="22%" r="65%">
          <stop offset="0%" :stop-color="pattern.palette.glow" :stop-opacity="variant === 'hero' ? 0.42 : 0.34" />
          <stop offset="100%" :stop-color="pattern.palette.glow" stop-opacity="0" />
        </radialGradient>
      </defs>

      <rect x="0" y="0" width="100" height="100" :fill="`url(#${gradId})`" />
      <rect x="0" y="0" width="100" height="100" :fill="`url(#${glowId})`" />

      <g class="grid-lines">
        <line v-for="x in pattern.gridX" :key="'vx' + x" :x1="x" y1="0" :x2="x" y2="100" />
        <line v-for="y in pattern.gridY" :key="'hy' + y" x1="0" :y1="y" x2="100" :y2="y" />
      </g>

      <g class="contours">
        <path v-for="(d, idx) in pattern.contours" :key="'c' + idx" :d="d" />
      </g>

      <path :d="pattern.trackPath" class="track" />
      <g v-for="(node, idx) in pattern.nodes" :key="'n' + idx">
        <circle :cx="node.x" :cy="node.y" r="3.4" :fill="pattern.palette.glow" fill-opacity="0.32" />
        <circle :cx="node.x" :cy="node.y" r="1.6" fill="#ffffff" />
      </g>
    </svg>

    <span v-if="!effectiveCoverUrl && variant === 'card'" class="theme-emblem">
      <Icon :name="pattern.palette.icon" :size="15" />
    </span>
  </div>
</template>

<style scoped>
.route-cover {
  position: relative;
  width: 100%;
  height: 100%;
  overflow: hidden;
  background: var(--night);
}

.cover-img,
.cover-svg {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
  transition: transform 280ms ease;
}

.photo-vignette {
  position: absolute;
  inset: 0;
  background: linear-gradient(
    180deg,
    rgba(15, 23, 42, 0.36) 0%,
    rgba(15, 23, 42, 0.04) 45%,
    rgba(15, 23, 42, 0.42) 100%
  );
  pointer-events: none;
}

.grid-lines line {
  stroke: rgba(255, 255, 255, 0.08);
  stroke-width: 0.35;
}

.contours path {
  fill: none;
  stroke: rgba(255, 255, 255, 0.16);
  stroke-width: 0.55;
}

.track {
  fill: none;
  stroke: rgba(255, 255, 255, 0.72);
  stroke-width: 0.7;
  stroke-dasharray: 2 1.8;
}

.theme-emblem {
  position: absolute;
  right: 10px;
  bottom: 10px;
  width: 28px;
  height: 28px;
  border-radius: 8px;
  background: rgba(15, 23, 42, 0.42);
  border: 1px solid rgba(255, 255, 255, 0.18);
  color: #fff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  backdrop-filter: blur(6px);
}
</style>
