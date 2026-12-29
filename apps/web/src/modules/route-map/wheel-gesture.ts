/**
 * 高德地图触控板/滚轮手势控制器：
 * - 关闭高德默认 scrollWheel（默认会把双指滑动当缩放）；
 * - 双指滑动（普通 wheel，无 ctrl/meta）→ panBy 平移地图；
 * - 双指捏合（wheel 带 ctrlKey/metaKey，或 Safari gesturestart/gesturechange）→ 平滑缩放地图。
 */

import type { AmapMap } from './amap-loader'

export const MAP_MIN_ZOOM = 3
export const MAP_MAX_ZOOM = 20
const WHEEL_ZOOM_SENSITIVITY = 0.01
const MAX_WHEEL_ZOOM_STEP = 1.5
const LINE_DELTA_PX = 16
const PAGE_DELTA_PX = 400

export interface WheelLikeEvent {
  deltaX: number
  deltaY: number
  deltaMode?: number
  ctrlKey: boolean
  metaKey: boolean
  preventDefault(): void
}

interface SafariGestureEvent extends Event {
  scale?: number
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), max)
}

function normalizeDelta(value: number, deltaMode: number | undefined): number {
  if (!Number.isFinite(value)) return 0
  if (deltaMode === 1) return value * LINE_DELTA_PX
  if (deltaMode === 2) return value * PAGE_DELTA_PX
  return value
}

/**
 * 处理地图容器上的单次 wheel 事件：
 * - ctrlKey / metaKey（macOS 触控板双指捏合或 Ctrl+滚轮）→ 缩放；
 * - 普通 wheel（macOS 触控板双指滑动）→ 平移。
 */
export function handleAmapWheel(event: WheelLikeEvent, map: AmapMap): 'pan' | 'zoom' | 'noop' {
  const dx = normalizeDelta(event.deltaX, event.deltaMode)
  const dy = normalizeDelta(event.deltaY, event.deltaMode)
  if (dx === 0 && dy === 0) return 'noop'

  event.preventDefault()

  if (event.ctrlKey || event.metaKey) {
    if (typeof map.getZoom !== 'function' || typeof map.setZoom !== 'function') return 'noop'
    const currentZoom = map.getZoom()
    if (typeof currentZoom !== 'number' || !Number.isFinite(currentZoom)) return 'noop'
    const zoomDelta = clamp(-dy * WHEEL_ZOOM_SENSITIVITY, -MAX_WHEEL_ZOOM_STEP, MAX_WHEEL_ZOOM_STEP)
    const nextZoom = Math.round(clamp(currentZoom + zoomDelta, MAP_MIN_ZOOM, MAP_MAX_ZOOM) * 100) / 100
    map.setZoom(nextZoom, true)
    return 'zoom'
  }

  if (typeof map.panBy !== 'function') return 'noop'
  map.panBy(-dx, -dy, 0)
  return 'pan'
}

/**
 * 在地图容器上绑定触控板双指平移 + 捏合缩放监听，返回解绑函数。
 */
export function bindAmapTrackpadGestures(container: HTMLElement, map: AmapMap): () => void {
  const onWheel = (event: WheelEvent) => {
    handleAmapWheel(event, map)
  }

  // 兼容 macOS Safari 触控板双指捏合（非标准 gesturestart / gesturechange）
  let gestureBaseZoom: number | null = null
  const onGestureStart = (raw: Event) => {
    raw.preventDefault()
    if (typeof map.getZoom === 'function') {
      const z = map.getZoom()
      gestureBaseZoom = typeof z === 'number' && Number.isFinite(z) ? z : null
    }
  }
  const onGestureChange = (raw: Event) => {
    raw.preventDefault()
    const event = raw as SafariGestureEvent
    if (
      gestureBaseZoom == null ||
      typeof event.scale !== 'number' ||
      !Number.isFinite(event.scale) ||
      event.scale <= 0 ||
      typeof map.setZoom !== 'function'
    ) {
      return
    }
    const nextZoom =
      Math.round(clamp(gestureBaseZoom + Math.log2(event.scale), MAP_MIN_ZOOM, MAP_MAX_ZOOM) * 100) /
      100
    map.setZoom(nextZoom, true)
  }
  const onGestureEnd = () => {
    gestureBaseZoom = null
  }

  container.addEventListener('wheel', onWheel, { passive: false })
  container.addEventListener('gesturestart', onGestureStart, { passive: false })
  container.addEventListener('gesturechange', onGestureChange, { passive: false })
  container.addEventListener('gestureend', onGestureEnd)

  return () => {
    container.removeEventListener('wheel', onWheel)
    container.removeEventListener('gesturestart', onGestureStart)
    container.removeEventListener('gesturechange', onGestureChange)
    container.removeEventListener('gestureend', onGestureEnd)
  }
}
