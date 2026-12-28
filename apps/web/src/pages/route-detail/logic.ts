/**
 * 路线详情页的纯逻辑：从组件里抽出来，才能直接跑 vitest。
 * 只做展示层换算，不发请求。
 */

import type { Schemas } from '@/api/types'
import { toAmapCoord } from '@/shared/geo'

type RouteDetail = Schemas['RouteDetail']
export type RouteItem = NonNullable<NonNullable<RouteDetail['days']>[number]['items']>[number]
type PlanDetail = Schemas['PlanDetail']
export type PlanDayItem = NonNullable<NonNullable<PlanDetail['days_plan']>[number]['items']>[number]

export type MapPolyline = [number, number][]

export interface MapPin {
  /** 与时间线一致的序号，从 1 开始 */
  index: number
  name: string
  x: number
  y: number
  /** 稳定标识（目前用 place.id），供调用方关联站点，不参与投影计算 */
  key?: string
  /** 原始坐标；有有限数值时 RouteMap 才启用高德模式 */
  lat?: number
  lon?: number
  crs?: string | null
  district?: string | null
}

const DEFAULT_VIEW = 100
const DEFAULT_PAD = 12
/** 普通点外径约 10.2（r=4.6 + 描边），最小中心距 11.5 保证邻近点清晰不压数字。 */
const DEFAULT_MIN_GAP = 11.5

function round(value: number): number {
  return Math.round(value * 100) / 100
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), max)
}

/**
 * 确定性防叠点错开：当多个点位坐标完全相同或投影后过近（小于点位外径）时，
 * 先将重合簇按顺时针小圆环散开，再做有限轮两两斥力松弛并夹回画布安全边界，
 * 让每个点位编号都独立可见，同时尽量保持原始相对方位。
 */
export function separateOverlappingPoints(
  points: { x: number; y: number }[],
  view: number = DEFAULT_VIEW,
  pad: number = DEFAULT_PAD,
  minGap: number = DEFAULT_MIN_GAP,
): { x: number; y: number }[] {
  if (points.length <= 1) {
    return points.map((p) => ({ x: round(p.x), y: round(p.y) }))
  }

  const out = points.map((p) => ({ x: p.x, y: p.y }))
  const margin = Math.min(Math.max(pad * 0.75, 8.5), view / 2)
  const upper = view - margin

  // 1. 重合簇（间距 < 0.05）先按正多边形小圆环散开，避免两两重合时斥力方向为零向量
  const visited = new Array<boolean>(out.length).fill(false)
  for (let i = 0; i < out.length; i++) {
    if (visited[i]) continue
    const cluster = [i]
    visited[i] = true
    for (let j = i + 1; j < out.length; j++) {
      if (visited[j]) continue
      if (Math.hypot(out[j].x - out[i].x, out[j].y - out[i].y) < 0.05) {
        visited[j] = true
        cluster.push(j)
      }
    }
    const k = cluster.length
    if (k > 1) {
      const cx = out[i].x
      const cy = out[i].y
      const radius = Math.max(minGap / (2 * Math.sin(Math.PI / k)), minGap * 0.58)
      cluster.forEach((idx, m) => {
        const angle = -Math.PI / 2 + (2 * Math.PI * m) / k
        out[idx].x = clamp(cx + Math.cos(angle) * radius, margin, upper)
        out[idx].y = clamp(cy + Math.sin(angle) * radius, margin, upper)
      })
    }
  }

  // 2. 有限轮两两斥力松弛：拉开极近点位，并化解边界夹值引发的二次挤压
  const maxIterations = 16
  for (let iter = 0; iter < maxIterations; iter++) {
    let moved = false
    for (let i = 0; i < out.length; i++) {
      for (let j = i + 1; j < out.length; j++) {
        const dx = out[j].x - out[i].x
        const dy = out[j].y - out[i].y
        const dist = Math.hypot(dx, dy)
        if (dist < minGap) {
          let ux: number
          let uy: number
          if (dist < 1e-4) {
            const angle = (((i * 7 + j * 13) % 12) * Math.PI) / 6
            ux = Math.cos(angle)
            uy = Math.sin(angle)
          } else {
            ux = dx / dist
            uy = dy / dist
          }
          const push = (minGap - dist) / 2 + 0.05
          out[i].x -= ux * push
          out[i].y -= uy * push
          out[j].x += ux * push
          out[j].y += uy * push
          moved = true
        }
      }
    }
    for (const p of out) {
      p.x = clamp(p.x, margin, upper)
      p.y = clamp(p.y, margin, upper)
    }
    if (!moved) break
  }

  return out.map((p) => ({ x: round(p.x), y: round(p.y) }))
}

/**
 * 经纬度 → viewBox 坐标。用等比缩放，避免长沙这种几公里的范围被拉成方块。
 * 单点、全部重合或空列表都不做除法，直接居中/返回空。
 */
export function projectPoints(
  coords: { lat: number; lon: number }[],
  view: number = DEFAULT_VIEW,
  pad: number = DEFAULT_PAD,
): { x: number; y: number }[] {
  if (coords.length === 0) return []
  const center = view / 2
  const inner = Math.max(view - pad * 2, 1)
  const lats = coords.map((coord) => coord.lat)
  const lons = coords.map((coord) => coord.lon)
  const minLat = Math.min(...lats)
  const maxLat = Math.max(...lats)
  const minLon = Math.min(...lons)
  const maxLon = Math.max(...lons)
  const span = Math.max(maxLat - minLat, maxLon - minLon)
  if (!span) return coords.map(() => ({ x: round(center), y: round(center) }))

  const scale = inner / span
  const midLat = (minLat + maxLat) / 2
  const midLon = (minLon + maxLon) / 2
  return coords.map((coord) => ({
    x: round(center + (coord.lon - midLon) * scale),
    // 纬度越大越靠北，屏幕 y 轴向下，所以取反
    y: round(center - (coord.lat - midLat) * scale),
  }))
}

/** 高德 uri 的经纬度顺序是 lon,lat，且使用 GCJ-02；WGS84/OGC:CRS84 会先纠偏再拼接。 */
export function amapMarkerUrl(
  name: string,
  lat: number,
  lon: number,
  crs?: string | null,
): string {
  const coord = toAmapCoord(lat, lon, crs)
  return (
    'https://uri.amap.com/marker?position=' +
    coord.lon +
    ',' +
    coord.lat +
    '&name=' +
    encodeURIComponent(name)
  )
}

/** 时间线序号 + 坐标；没有 place 或坐标非有限数字的节点跳过，防止 NaN 导致整图塌缩。 */
export function buildMapPins(items: RouteItem[]): MapPin[] {
  const usable: { index: number; place: Schemas['PlaceDetail'] }[] = []
  items.forEach((item, offset) => {
    if (
      item.place &&
      Number.isFinite(item.place.lat) &&
      Number.isFinite(item.place.lon)
    ) {
      usable.push({ index: item.position ?? offset + 1, place: item.place })
    }
  })
  const coords = separateOverlappingPoints(
    projectPoints(usable.map((entry) => ({ lat: entry.place.lat, lon: entry.place.lon }))),
  )
  return usable.map((entry, i) => ({
    index: entry.index,
    name: entry.place.name,
    x: coords[i].x,
    y: coords[i].y,
    key: entry.place.id,
    lat: entry.place.lat,
    lon: entry.place.lon,
    crs: entry.place.crs ?? null,
    district: entry.place.district ?? null,
  }))
}

/**
 * 按点位在原始 props.pins 中的下标精确查找。
 * markerEntries 会过滤掉无效坐标，数组位置与原始下标不再一致，不能拿它兜底。
 */
export function findEntryByPinIndex<T extends { idx: number }>(
  entries: readonly T[],
  activeIndex: number | null | undefined,
): T | undefined {
  if (activeIndex == null) return undefined
  return entries.find((entry) => entry.idx === activeIndex)
}

/** 规划结果页按天复用点位投影；序号取 order，缺失时按当天顺序兜底。 */
export function buildPlanDayPins(items: PlanDayItem[]): MapPin[] {
  const usable: { index: number; place: Schemas['Place'] }[] = []
  items.forEach((item, offset) => {
    const place = item.place
    if (place && Number.isFinite(place.lat) && Number.isFinite(place.lon)) {
      usable.push({ index: item.order ?? offset + 1, place })
    }
  })
  const coords = separateOverlappingPoints(
    projectPoints(usable.map((entry) => ({ lat: entry.place.lat, lon: entry.place.lon }))),
  )
  return usable.map((entry, i) => ({
    index: entry.index,
    name: entry.place.name,
    x: coords[i].x,
    y: coords[i].y,
    key: entry.place.id,
    lat: entry.place.lat,
    lon: entry.place.lon,
    crs: entry.place.crs ?? null,
    district: entry.place.district ?? null,
  }))
}

/**
 * 提取当天各段 leg_from_prev.polyline（后端已是 WGS84 的 [lat, lon] 序列）。
 * 少于 2 个有限点的段丢弃，避免地图画出退化折线。
 */
export function extractDayPolylines(items: PlanDayItem[]): MapPolyline[] {
  const lines: MapPolyline[] = []
  for (const item of items) {
    const raw = item.leg_from_prev?.polyline
    if (!Array.isArray(raw)) continue
    const points: MapPolyline = []
    for (const pair of raw) {
      if (!Array.isArray(pair) || pair.length < 2) continue
      const lat = pair[0]
      const lon = pair[1]
      if (!Number.isFinite(lat) || !Number.isFinite(lon)) continue
      points.push([lat, lon])
    }
    if (points.length >= 2) lines.push(points)
  }
  return lines
}

export function startTimeLabel(value: string | null | undefined): string {
  const text = (value ?? '').trim()
  return text || '时间自定'
}

export function dayLabel(dayIndex: number | undefined): string {
  return '第 ' + (dayIndex ?? 1) + ' 天'
}

/** 可信度 → 徽标色档，样式在页面的 <style scoped> 里。 */
export function confidenceTone(value: string | null | undefined): 'ok' | 'warn' | 'dim' {
  if (value === 'verified') return 'ok'
  if (value === 'likely') return 'warn'
  return 'dim'
}
