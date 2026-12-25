import type { IconName } from '@/shared/ui/Icon.vue'

export interface ThemePalette {
  from: string
  to: string
  glow: string
  icon: IconName
}

export interface CoverNode {
  x: number
  y: number
}

export interface CoverPattern {
  palette: ThemePalette
  gridX: number[]
  gridY: number[]
  contours: string[]
  nodes: CoverNode[]
  trackPath: string
}

/**
 * 封面 URL 协议白名单：只放行 http(s)、站内绝对路径、data:image 与 blob:。
 * cover_url 来自后端或用户输入，直接进 <img src> 前必须过这一层。
 */
export function sanitizeCoverUrl(url?: string | null): string | null {
  if (typeof url !== 'string') return null
  const trimmed = url.trim()
  if (!trimmed) return null
  // URL 解析器会剥掉内嵌的 \t/\n/\r，"/\t/evil.com" 会变成协议相对地址。
  if (/[\u0000-\u001f\u007f]/.test(trimmed)) return null
  const lower = trimmed.toLowerCase()
  if (lower.startsWith('https://') || lower.startsWith('http://')) return trimmed
  // `//host` 与 `/\host` 会被浏览器当成跨站地址，不算站内路径。
  if (trimmed.startsWith('/') && !trimmed.startsWith('//') && !trimmed.startsWith('/\\')) {
    return trimmed
  }
  if (lower.startsWith('data:image/') || lower.startsWith('blob:')) return trimmed
  return null
}

/** FNV-1a 32-bit 哈希：确定性把任意路线 id 映射到非负整数。 */
export function hashString(input: string): number {
  let hash = 0x811c9dc5
  for (let i = 0; i < input.length; i += 1) {
    hash ^= input.charCodeAt(i)
    hash = Math.imul(hash, 0x01000193) >>> 0
  }
  return hash >>> 0
}

function nextRand(state: { seed: number }): number {
  // 线性同余生成器，保证跨平台完全一致
  state.seed = (Math.imul(state.seed, 1664525) + 1013904223) >>> 0
  return state.seed / 0xffffffff
}

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, Math.round(value * 10) / 10))
}

/** 根据路线主题标签选择色板与图标，没命中时回退钴蓝。 */
export function themePalette(tags: readonly string[] = []): ThemePalette {
  const joined = tags.join(' ')
  if (/历史|书院|博物馆|文物|非遗/.test(joined)) {
    return { from: '#1e3a8a', to: '#312e81', glow: '#6366f1', icon: 'layers' }
  }
  if (/市井|美食|街巷|民俗|老街|小吃/.test(joined)) {
    return { from: '#a6521b', to: '#86391d', glow: '#f0a347', icon: 'pin' }
  }
  if (/江景|自然|夜景|山水|洲|日落/.test(joined)) {
    return { from: '#0f766e', to: '#0c4a6e', glow: '#06b6d4', icon: 'map' }
  }
  if (/建筑|近代史|城墙|旧址/.test(joined)) {
    return { from: '#475569', to: '#3b0764', glow: '#a855f7', icon: 'route' }
  }
  return { from: '#1d4ed8', to: '#1e40af', glow: '#3b82f6', icon: 'route' }
}

/** 生成限定在 0..100 viewBox 内的确定性城市等高线与路线点位几何图案。 */
export function coverPattern(id: string, tags: readonly string[] = []): CoverPattern {
  const palette = themePalette(tags)
  const state = { seed: hashString(`${id || 'cw'}::${tags.join('|')}`) || 1 }

  const gridStep = 20
  const offsetX = Math.round(nextRand(state) * 10)
  const offsetY = Math.round(nextRand(state) * 10)
  const gridX: number[] = []
  const gridY: number[] = []
  for (let x = offsetX; x < 100; x += gridStep) gridX.push(clamp(x, 0, 100))
  for (let y = offsetY; y < 100; y += gridStep) gridY.push(clamp(y, 0, 100))

  const contourCount = 2 + (state.seed % 2)
  const contours: string[] = []
  for (let i = 0; i < contourCount; i += 1) {
    const baseY = clamp(20 + i * 26 + (nextRand(state) - 0.5) * 12, 8, 92)
    const c1y = clamp(baseY - 14 + nextRand(state) * 28, 4, 96)
    const c2y = clamp(baseY - 14 + nextRand(state) * 28, 4, 96)
    const endY = clamp(baseY + (nextRand(state) - 0.5) * 18, 6, 94)
    contours.push(`M 0 ${baseY} C 32 ${c1y}, 68 ${c2y}, 100 ${endY}`)
  }

  const nodeCount = 3 + (hashString(id || 'cw') % 3) // 3..5 个点位
  const nodes: CoverNode[] = []
  const spanX = 72 / Math.max(nodeCount - 1, 1)
  for (let i = 0; i < nodeCount; i += 1) {
    const x = clamp(14 + i * spanX + (nextRand(state) - 0.5) * 6, 8, 92)
    const y = clamp(24 + nextRand(state) * 52, 14, 86)
    nodes.push({ x, y })
  }

  const trackPath = nodes
    .map((pt, idx) => `${idx === 0 ? 'M' : 'L'} ${pt.x} ${pt.y}`)
    .join(' ')

  return { palette, gridX, gridY, contours, nodes, trackPath }
}
