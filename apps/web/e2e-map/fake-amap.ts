import type { Page } from '@playwright/test'

export const FALLBACK_NOTICE = '在线地图暂不可用，已切换为点位示意图'

export interface AmapLog {
  mapInits: {
    center: [number, number]
    zoom: number | null
    scrollWheel: boolean | null
    viewMode: string | null
    containerClass: string
  }[]
  markerCreates: {
    id: number
    title: string
    lon: number
    lat: number
    zIndex: number | null
  }[]
  polylineCreates: {
    id: number
    path: [number, number][]
    strokeColor: string | null
    strokeWeight: number | null
  }[]
  markerClicks: string[]
  fitViews: {
    markerCount: number
    lineCount: number
    total: number
  }[]
  panTos: [number, number][]
  panBys: [number, number, number | null][]
  zooms: number[]
  destroyCount: number
  liveMarkers: {
    id: number
    title: string
    lon: number
    lat: number
  }[]
  livePolylines: {
    id: number
    path: [number, number][]
  }[]
}

/**
 * 在页面脚本执行前注入最小可观测的 AMap 替身。
 * 所有记录都是纯数据，DOM 节点只用于让 marker 的点击/高亮真实可操作。
 */
export async function installFakeAmap(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const log = {
      mapInits: [] as {
        center: [number, number]
        zoom: number | null
        scrollWheel: boolean | null
        viewMode: string | null
        containerClass: string
      }[],
      markerCreates: [] as {
        id: number
        title: string
        lon: number
        lat: number
        zIndex: number | null
      }[],
      polylineCreates: [] as {
        id: number
        path: [number, number][]
        strokeColor: string | null
        strokeWeight: number | null
      }[],
      markerClicks: [] as string[],
      fitViews: [] as { markerCount: number; lineCount: number; total: number }[],
      panTos: [] as [number, number][],
      panBys: [] as [number, number, number | null][],
      zooms: [] as number[],
      destroyCount: 0,
      liveMarkers: [] as { id: number; title: string; lon: number; lat: number }[],
      livePolylines: [] as { id: number; path: [number, number][] }[],
    }
    ;(window as unknown as { __amapLog: typeof log }).__amapLog = log

    const toPair = (value: any): [number, number] => {
      if (Array.isArray(value)) return [Number(value[0]), Number(value[1])]
      if (value && typeof value === 'object') {
        return [
          Number(value.lon ?? value.lng ?? value.getLng?.()),
          Number(value.lat ?? value.getLat?.()),
        ]
      }
      return [Number.NaN, Number.NaN]
    }

    const clonePath = (path: any[]): [number, number][] =>
      path.map((point) => toPair(point))

    const makeContentElement = (content: any): HTMLElement => {
      if (content instanceof HTMLElement) return content
      const el = document.createElement('div')
      el.textContent = content == null ? '' : String(content)
      return el
    }

    let markerSeq = 0
    let lineSeq = 0

    class FakeLngLat {
      lon: number
      lat: number

      constructor(lon: number, lat: number) {
        this.lon = Number(lon)
        this.lat = Number(lat)
      }
    }

    class FakeMarker {
      options: any
      markerMap: FakeMap | null = null
      contentEl: HTMLElement | null = null
      boundEl: HTMLElement | null = null
      handler: (() => void) | null = null
      markerId: number
      title: string
      position: [number, number]
      slot = -1

      constructor(options: any) {
        this.options = options
        this.markerId = ++markerSeq
        this.title = String(options?.title ?? '')
        this.position = toPair(options?.position)
        log.markerCreates.push({
          id: this.markerId,
          title: this.title,
          lon: this.position[0],
          lat: this.position[1],
          zIndex: options?.zIndex ?? null,
        })
      }

      on(event: string, handler: () => void): void {
        if (event !== 'click') return
        this.handler = handler
        this.bindClick()
      }

      bindClick(): void {
        if (!this.contentEl || !this.handler || this.boundEl === this.contentEl) return
        this.boundEl = this.contentEl
        this.contentEl.addEventListener('click', (event) => {
          event.stopPropagation()
          log.markerClicks.push(this.title)
          this.handler?.()
        })
      }

      placeContent(): void {
        if (!this.contentEl) return
        this.contentEl.style.position = 'absolute'
        this.contentEl.style.left = 24 + this.slot * 48 + 'px'
        this.contentEl.style.top = '48px'
      }

      setContent(content: any): void {
        this.options.content = content
        if (!this.markerMap) return
        if (this.contentEl?.parentNode) this.contentEl.parentNode.removeChild(this.contentEl)
        this.contentEl = makeContentElement(content)
        this.bindClick()
        this.placeContent()
        this.markerMap.container.appendChild(this.contentEl)
      }

      setMap(nextMap: FakeMap | null): void {
        if (nextMap) {
          this.markerMap = nextMap
          this.slot = nextMap.markers.size
          this.contentEl = makeContentElement(this.options.content)
          this.bindClick()
          this.placeContent()
          nextMap.container.appendChild(this.contentEl)
          nextMap.markers.add(this)
          log.liveMarkers.push({
            id: this.markerId,
            title: this.title,
            lon: this.position[0],
            lat: this.position[1],
          })
          return
        }
        if (this.contentEl?.parentNode) this.contentEl.parentNode.removeChild(this.contentEl)
        this.contentEl = null
        if (this.markerMap) {
          this.markerMap.markers.delete(this)
          const index = log.liveMarkers.findIndex((item) => item.id === this.markerId)
          if (index >= 0) log.liveMarkers.splice(index, 1)
          this.markerMap = null
        }
      }
    }

    class FakePolyline {
      options: any
      lineMap: FakeMap | null = null
      lineId: number
      path: [number, number][]

      constructor(options: any) {
        this.options = options
        this.lineId = ++lineSeq
        this.path = Array.isArray(options?.path) ? clonePath(options.path) : []
        log.polylineCreates.push({
          id: this.lineId,
          path: this.path.map((point) => [point[0], point[1]]),
          strokeColor: options?.strokeColor ?? null,
          strokeWeight: options?.strokeWeight ?? null,
        })
      }

      setMap(nextMap: FakeMap | null): void {
        if (nextMap) {
          this.lineMap = nextMap
          nextMap.lines.add(this)
          log.livePolylines.push({
            id: this.lineId,
            path: this.path.map((point) => [point[0], point[1]]),
          })
          return
        }
        if (this.lineMap) {
          this.lineMap.lines.delete(this)
          const index = log.livePolylines.findIndex((item) => item.id === this.lineId)
          if (index >= 0) log.livePolylines.splice(index, 1)
          this.lineMap = null
        }
      }
    }

    class FakeMap {
      container: HTMLElement
      options: any
      currentZoom: number
      markers = new Set<FakeMarker>()
      lines = new Set<FakePolyline>()

      constructor(container: HTMLElement, options: any) {
        this.container = container
        this.options = options
        this.currentZoom = typeof options?.zoom === 'number' ? options.zoom : 13
        container.style.position = 'relative'
        container.replaceChildren()
        const center = toPair(options?.center)
        log.mapInits.push({
          center: [center[0], center[1]],
          zoom: options?.zoom ?? null,
          scrollWheel: typeof options?.scrollWheel === 'boolean' ? options.scrollWheel : null,
          viewMode: options?.viewMode ?? null,
          containerClass: typeof container.className === 'string' ? container.className : '',
        })
      }

      setFitView(overlays?: any[]): void {
        const list = Array.isArray(overlays) ? overlays : [...this.markers, ...this.lines]
        const markerCount = list.filter((item) => item instanceof FakeMarker).length
        const lineCount = list.filter((item) => item instanceof FakePolyline).length
        log.fitViews.push({ markerCount, lineCount, total: list.length })
      }

      panTo(target: any): void {
        const pair = toPair(target)
        log.panTos.push([pair[0], pair[1]])
      }

      panBy(x: number, y: number, duration?: number): void {
        log.panBys.push([Number(x), Number(y), typeof duration === 'number' ? duration : null])
      }

      getZoom(): number {
        return this.currentZoom
      }

      setZoom(next: number): void {
        this.currentZoom = Number(next)
        log.zooms.push(this.currentZoom)
      }

      destroy(): void {
        log.destroyCount += 1
        for (const marker of Array.from(this.markers)) marker.setMap(null)
        for (const line of Array.from(this.lines)) line.setMap(null)
        this.container.replaceChildren()
      }
    }

    ;(window as any).AMap = {
      Map: FakeMap,
      Marker: FakeMarker,
      Polyline: FakePolyline,
      LngLat: FakeLngLat,
    }
  })
}

export async function readAmapLog(page: Page): Promise<AmapLog> {
  return page.evaluate(() => {
    const log = (window as any).__amapLog
    if (!log) throw new Error('fake AMap log not installed')
    return JSON.parse(JSON.stringify(log))
  })
}
