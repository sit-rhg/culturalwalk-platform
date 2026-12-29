import { describe, expect, it } from 'vitest'
import { DEMO_ROUTE_COVERS, resolvePlacePhotos, resolveRouteCover, sanitizeCoverUrl } from '../demo-photos'

describe('demo-photos 高德实景映射', () => {
  it('11 条演示路线各自映射到互不重复的专属封面图', () => {
    const urls = Object.entries(DEMO_ROUTE_COVERS).map(([title, expected]) => {
      const actual = resolveRouteCover({ id: title, title })
      expect(actual).toBe(expected)
      return actual
    })
    expect(urls).toHaveLength(11)
    expect(new Set(urls).size).toBe(11)
  })

  it('后端传入真实 coverUrl 时优先使用后端地址', () => {
    expect(
      resolveRouteCover({
        id: 'r1',
        title: '湘江夜：橘子洲头与太平街的灯',
        coverUrl: 'https://example.com/custom.webp',
      }),
    ).toBe('https://example.com/custom.webp')
  })

  it('coverUrl 先经协议白名单净化，危险地址回退到实景图', () => {
    const title = '湘江夜：橘子洲头与太平街的灯'
    expect(resolveRouteCover({ id: 'r1', title, coverUrl: '  https://example.com/custom.webp  ' })).toBe(
      'https://example.com/custom.webp',
    )
    expect(resolveRouteCover({ id: 'r1', title, coverUrl: 'javascript:alert(1)' })).toBe(
      DEMO_ROUTE_COVERS[title],
    )
    expect(
      resolveRouteCover({ id: 'r1', title, coverUrl: 'data:text/html,<script>alert(1)</script>' }),
    ).toBe(DEMO_ROUTE_COVERS[title])
    expect(resolveRouteCover({ id: 'r1', title, coverUrl: '/' })).toBe('/')
    expect(resolveRouteCover({ id: 'r1', title, coverUrl: 'data:image/png;base64,AAAA' })).toBe(
      'data:image/png;base64,AAAA',
    )
    expect(sanitizeCoverUrl('blob:https://example.com/uuid')).toBe('blob:https://example.com/uuid')
  })

  it('新建自定义路线也能按景点关键词或主题稳定分配高德实景图', () => {
    const p1 = resolveRouteCover({ id: 'new-1', title: '城南漫步：第一师范与白沙井' })
    expect(p1).toContain('/demo-photos/places/')
    const p2 = resolveRouteCover({ id: 'new-2', title: '周末随行', tags: ['夜景'] })
    expect(p2).toContain('/demo-photos/')
  })

  it('核心景点返回多角度画廊，别名也能正确命中', () => {
    expect(resolvePlacePhotos('岳麓书院')).toHaveLength(3)
    expect(resolvePlacePhotos('湖南省博物馆')).toEqual(resolvePlacePhotos('湖南博物院'))
    expect(resolvePlacePhotos('')).toEqual([])
  })
})
