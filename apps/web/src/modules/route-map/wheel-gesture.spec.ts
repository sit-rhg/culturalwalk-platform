import { describe, expect, it, vi } from 'vitest'

import type { AmapMap } from './amap-loader'
import {
  MAP_MAX_ZOOM,
  MAP_MIN_ZOOM,
  handleAmapWheel,
  type WheelLikeEvent,
} from './wheel-gesture'

function makeMap(initialZoom = 13) {
  let zoom = initialZoom
  const panBy = vi.fn()
  const setZoom = vi.fn((next: number) => {
    zoom = next
  })
  const map: AmapMap = {
    setFitView: vi.fn(),
    panTo: vi.fn(),
    panBy,
    getZoom: () => zoom,
    setZoom,
    destroy: vi.fn(),
  }
  return { map, panBy, setZoom, getZoom: () => zoom }
}

function wheelEvent(overrides: Partial<WheelLikeEvent> = {}): WheelLikeEvent {
  return {
    deltaX: 0,
    deltaY: 0,
    deltaMode: 0,
    ctrlKey: false,
    metaKey: false,
    preventDefault: vi.fn(),
    ...overrides,
  }
}

describe('handleAmapWheel（触控板双指平移 + 双指捏合缩放）', () => {
  it('双指滑动（无 ctrl/meta）调用 panBy(-deltaX, -deltaY, 0) 平移地图，不缩放', () => {
    const { map, panBy, setZoom } = makeMap(13)
    const ev = wheelEvent({ deltaX: 24, deltaY: -36 })

    expect(handleAmapWheel(ev, map)).toBe('pan')
    expect(ev.preventDefault).toHaveBeenCalledTimes(1)
    expect(panBy).toHaveBeenCalledWith(-24, 36, 0)
    expect(setZoom).not.toHaveBeenCalled()
  })

  it('双指捏合张开（ctrlKey=true, deltaY<0）放大地图，不平移', () => {
    const { map, panBy, setZoom } = makeMap(13)
    const ev = wheelEvent({ deltaY: -50, ctrlKey: true })

    expect(handleAmapWheel(ev, map)).toBe('zoom')
    expect(ev.preventDefault).toHaveBeenCalledTimes(1)
    expect(setZoom).toHaveBeenCalledWith(13.5, true)
    expect(panBy).not.toHaveBeenCalled()
  })

  it('双指捏合收拢（ctrlKey=true, deltaY>0）缩小地图并受 [3, 20] 边界钳位', () => {
    const { map, setZoom } = makeMap(MAP_MIN_ZOOM + 0.2)
    const shrink = wheelEvent({ deltaY: 80, ctrlKey: true })
    expect(handleAmapWheel(shrink, map)).toBe('zoom')
    expect(setZoom).toHaveBeenLastCalledWith(MAP_MIN_ZOOM, true)

    const { map: maxMap, setZoom: setMaxZoom } = makeMap(MAP_MAX_ZOOM - 0.1)
    const expand = wheelEvent({ deltaY: -100, metaKey: true })
    expect(handleAmapWheel(expand, maxMap)).toBe('zoom')
    expect(setMaxZoom).toHaveBeenLastCalledWith(MAP_MAX_ZOOM, true)
  })

  it('单次极大 deltaY 捏合会被钳制在单步上限内，防止地图瞬间缩爆', () => {
    const { map, setZoom } = makeMap(13)
    const ev = wheelEvent({ deltaY: -9999, ctrlKey: true })

    expect(handleAmapWheel(ev, map)).toBe('zoom')
    expect(setZoom).toHaveBeenCalledWith(14.5, true)
  })

  it('deltaX 和 deltaY 都为 0 时直接忽略且不拦截默认事件', () => {
    const { map, panBy, setZoom } = makeMap(13)
    const ev = wheelEvent({ deltaX: 0, deltaY: 0 })

    expect(handleAmapWheel(ev, map)).toBe('noop')
    expect(ev.preventDefault).not.toHaveBeenCalled()
    expect(panBy).not.toHaveBeenCalled()
    expect(setZoom).not.toHaveBeenCalled()
  })

  it('行模式 deltaMode=1 按 16px/行换算后平移', () => {
    const { map, panBy } = makeMap(13)
    const ev = wheelEvent({ deltaX: 0, deltaY: 3, deltaMode: 1 })

    expect(handleAmapWheel(ev, map)).toBe('pan')
    expect(panBy).toHaveBeenCalledWith(-0, -48, 0)
  })
})
