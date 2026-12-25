import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { describe, expect, it } from 'vitest'

import RouteMap from '../RouteMap.vue'

describe('RouteMap', () => {
  it('按序号画点位，并带上「不代表最短路径」的旁注', async () => {
    const html = await renderToString(
      createSSRApp(RouteMap, {
        pins: [
          { index: 1, name: '岳麓书院', x: 30, y: 40 },
          { index: 2, name: '爱晚亭', x: 70, y: 60 },
        ],
      }),
    )
    expect(html).toContain('仅展示点位，不代表最短路径或实时路况')
    expect(html).toContain('viewBox="0 0 100 100"')
    expect(html.match(/class="pin-dot"/g)).toHaveLength(2)
    expect([...html.matchAll(/class="pin-index"[^>]*>(\d)</g)].map((hit) => hit[1])).toEqual(['1', '2'])
  })

  it('无 Key / SSR 时保持 SVG 底座，并标注当前为点位示意图', async () => {
    const html = await renderToString(
      createSSRApp(RouteMap, {
        pins: [
          { index: 1, name: '岳麓书院', x: 30, y: 40, lat: 28.1855, lon: 112.9513 },
          { index: 2, name: '爱晚亭', x: 70, y: 60, lat: 28.1834, lon: 112.9442, crs: 'GCJ-02' },
        ],
        polylines: [
          [
            [28.1855, 112.9513],
            [28.1834, 112.9442],
          ],
        ],
      }),
    )
    expect(html).toContain('viewBox="0 0 100 100"')
    expect(html).toContain('点位示意图')
    expect(html).toContain('仅展示点位，不代表最短路径或实时路况')
    expect(html).not.toContain('amap-map')
    expect(html).not.toContain('在线地图暂不可用')
  })

  it('forceFallback 时即使传入坐标和折线也只渲染 SVG，不出现高德容器', async () => {
    const html = await renderToString(
      createSSRApp(RouteMap, {
        pins: [{ index: 1, name: '岳麓书院', x: 50, y: 50, lat: 28.1855, lon: 112.9513 }],
        polylines: [],
        forceFallback: true,
      }),
    )
    expect(html).toContain('viewBox="0 0 100 100"')
    expect(html).toContain('点位示意图')
    expect(html).not.toContain('amap-map')
    expect(html.match(/class="pin-dot"/g)).toHaveLength(1)
  })
})
