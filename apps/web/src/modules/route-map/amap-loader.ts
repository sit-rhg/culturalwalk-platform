/**
 * 高德 JS API v2 动态加载器。
 * 无 Key 时不插 <script>；失败/超时后清掉单例，下次仍可重试并回退到 SVG。
 */

export const AMAP_LOAD_TIMEOUT_MS = 8000
export const AMAP_SCRIPT_BASE = 'https://webapi.amap.com/maps?v=2.0&key='

export interface AmapLngLat {
  getLng(): number
  getLat(): number
}

export interface AmapOverlay {
  setMap(map: AmapMap | null): void
}

export interface AmapMarker extends AmapOverlay {
  on(event: 'click', handler: () => void): void
  setContent(content: string | HTMLElement): void
}

export type AmapPolyline = AmapOverlay

export interface AmapMap {
  setFitView(overlays?: AmapOverlay[]): void
  panTo(position: [number, number] | AmapLngLat): void
  panBy?(x: number, y: number, duration?: number): void
  getZoom?(): number
  setZoom?(zoom: number, immediately?: boolean, duration?: number): void
  destroy(): void
}

export interface AmapMapOptions {
  zoom?: number
  center?: [number, number] | AmapLngLat
  resizeEnable?: boolean
  scrollWheel?: boolean
  viewMode?: string
}

export interface AmapMarkerOptions {
  position?: [number, number] | AmapLngLat
  content?: string | HTMLElement
  title?: string
  anchor?: string
  zIndex?: number
}

export interface AmapPolylineOptions {
  path?: ([number, number] | AmapLngLat)[]
  strokeColor?: string
  strokeWeight?: number
  strokeOpacity?: number
  strokeStyle?: string
  lineJoin?: string
  lineCap?: string
  showDir?: boolean
  zIndex?: number
}

export interface AmapNamespace {
  Map: new (container: HTMLElement, options?: AmapMapOptions) => AmapMap
  Marker: new (options: AmapMarkerOptions) => AmapMarker
  Polyline: new (options: AmapPolylineOptions) => AmapPolyline
  LngLat: new (lon: number, lat: number) => AmapLngLat
}

export interface AmapWindow {
  AMap?: AmapNamespace
  _AMapSecurityConfig?: { securityJsCode?: string }
}

declare global {
  interface Window {
    _AMapSecurityConfig?: { securityJsCode?: string }
    AMap?: AmapNamespace
  }
}

export interface AmapScriptCallbacks {
  onLoad: () => void
  onError: () => void
}

export interface AmapScriptHandle {
  remove: () => void
}

export type AmapScriptInjector = (src: string, callbacks: AmapScriptCallbacks) => AmapScriptHandle

export interface LoadAmapOptions {
  /** 显式指定 Key，主要给离线测试用；缺省读 VITE_AMAP_KEY */
  key?: string
  /** 显式指定安全密钥；缺省读 VITE_AMAP_SECURITY_CODE */
  securityCode?: string
  timeoutMs?: number
  /** 脚本注入器依赖注入，缺省用 document 创建 <script> */
  inject?: AmapScriptInjector
  win?: AmapWindow | null
  doc?: Document | null
}

let amapPromise: Promise<AmapNamespace | null> | null = null
let pendingPreloadFailure = false

function readEnvKey(): string {
  const env = (import.meta as ImportMeta & { env?: ImportMetaEnv }).env
  const value = env?.VITE_AMAP_KEY
  return typeof value === 'string' ? value : ''
}

function readEnvSecurityCode(): string {
  const env = (import.meta as ImportMeta & { env?: ImportMetaEnv }).env
  const value = env?.VITE_AMAP_SECURITY_CODE
  return typeof value === 'string' ? value : ''
}

/** RouteMap 用它决定是否走高德模式：无 Key 时不发起任何外部请求。 */
export function hasAmapKey(): boolean {
  return readEnvKey().trim().length > 0
}

/** 同步读取已加载到 window 的高德命名空间，用于预热完成后零帧渲染。 */
export function getLoadedAmap(win?: AmapWindow | null): AmapNamespace | null {
  const target =
    win !== undefined
      ? win
      : typeof window !== 'undefined'
        ? (window as AmapWindow)
        : null
  return target?.AMap ?? null
}

function resolveWindow(options: LoadAmapOptions): AmapWindow | null {
  if ('win' in options) return options.win ?? null
  return typeof window !== 'undefined' ? (window as AmapWindow) : null
}

function resolveDocument(options: LoadAmapOptions): Document | null {
  if ('doc' in options) return options.doc ?? null
  return typeof document !== 'undefined' ? document : null
}

function defaultInjector(doc: Document): AmapScriptInjector {
  return (src, { onLoad, onError }) => {
    const script = doc.createElement('script')
    script.src = src
    script.async = true
    script.onload = onLoad
    script.onerror = onError
    doc.head.appendChild(script)
    return {
      remove: () => {
        script.onload = null
        script.onerror = null
        script.remove()
      },
    }
  }
}

function beginLoad(
  src: string,
  win: AmapWindow,
  inject: AmapScriptInjector,
  timeoutMs: number,
  settle: (amap: AmapNamespace | null) => void,
): void {
  let done = false
  let succeeded = false
  let handle: AmapScriptHandle | null = null
  let timer: ReturnType<typeof setTimeout> | null = null

  const finish = (amap: AmapNamespace | null): void => {
    if (done) return
    done = true
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
    if (amap === null) {
      handle?.remove()
      handle = null
      amapPromise = null
    } else {
      succeeded = true
    }
    settle(amap)
  }

  timer = setTimeout(() => finish(null), timeoutMs)

  try {
    handle = inject(src, {
      onLoad: () => finish(win.AMap ?? null),
      onError: () => finish(null),
    })
    // 注入器同步触发失败时 handle 还没拿到，补一次清理
    if (done && !succeeded && handle) {
      ;(handle as AmapScriptHandle).remove()
      handle = null
    }
  } catch {
    finish(null)
  }
}

/**
 * 加载高德 JS API。无 Key / SSR 时直接返回 null（零请求）；
 * 有 Key 时模块级 Promise 单例，失败或 8s 超时后清理并返回 null 以便重试。
 */
export function loadAmap(options: LoadAmapOptions = {}): Promise<AmapNamespace | null> {
  if (amapPromise) return amapPromise

  const explicitOptions = 'key' in options || 'inject' in options || 'win' in options || 'doc' in options
  if (!explicitOptions && pendingPreloadFailure) {
    // 消费本轮预热刚产生的失败结果，避免同一次页面加载在 10ms 内重复发第二次脚本请求；
    // 消费后立即清零，下次页面刷新或重新挂载仍会重试。
    pendingPreloadFailure = false
    return Promise.resolve(null)
  }

  const key = (options.key ?? readEnvKey()).trim()
  if (!key) return Promise.resolve(null)

  const win = resolveWindow(options)
  const doc = resolveDocument(options)
  if (!win || !doc) return Promise.resolve(null)

  if (win.AMap) return Promise.resolve(win.AMap)

  const securityCode = (options.securityCode ?? readEnvSecurityCode()).trim()
  if (securityCode) {
    win._AMapSecurityConfig = { securityJsCode: securityCode }
  }

  const src = AMAP_SCRIPT_BASE + encodeURIComponent(key)
  const inject = options.inject ?? defaultInjector(doc)
  const timeoutMs = options.timeoutMs ?? AMAP_LOAD_TIMEOUT_MS

  let settle!: (amap: AmapNamespace | null) => void
  const promise = new Promise<AmapNamespace | null>((resolve) => {
    settle = resolve
  })
  amapPromise = promise
  beginLoad(src, win, inject, timeoutMs, settle)
  return promise
}

/**
 * 提前静默预热高德 JS SDK（例如进入规划页填表期间或详情页拉取数据时并行预加载）。
 * 无 Key 或 SSR 环境下零副作用、零外部请求。
 */
export function preloadAmap(options: LoadAmapOptions = {}): Promise<AmapNamespace | null> {
  const key = (options.key ?? readEnvKey()).trim()
  if (!key) return Promise.resolve(null)
  const already = getLoadedAmap('win' in options ? options.win : undefined)
  if (already) return Promise.resolve(already)
  if (amapPromise) return amapPromise

  const explicitOptions = 'key' in options || 'inject' in options || 'win' in options || 'doc' in options
  if (!explicitOptions && pendingPreloadFailure) return Promise.resolve(null)

  return loadAmap(options).then((amap) => {
    if (!amap && !explicitOptions) {
      pendingPreloadFailure = true
    }
    return amap
  })
}

/** 仅测试用：清掉模块级单例，避免用例之间互相影响。 */
export function resetAmapLoaderForTest(): void {
  amapPromise = null
  pendingPreloadFailure = false
}
