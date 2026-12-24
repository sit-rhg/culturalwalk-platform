import { describe, expect, it } from 'vitest'
import { coverPattern, hashString, sanitizeCoverUrl, themePalette } from './cover'

describe('sanitizeCoverUrl 协议白名单', () => {
  it('放行 http(s)、站内路径、data:image 与 blob，并去掉首尾空白', () => {
    expect(sanitizeCoverUrl('  https://example.com/a.webp  ')).toBe('https://example.com/a.webp')
    expect(sanitizeCoverUrl('http://example.com/a.webp')).toBe('http://example.com/a.webp')
    expect(sanitizeCoverUrl('HTTPS://example.com/a.webp')).toBe('HTTPS://example.com/a.webp')
    expect(sanitizeCoverUrl('/demo-photos/routes/route-01.webp')).toBe(
      '/demo-photos/routes/route-01.webp',
    )
    expect(sanitizeCoverUrl('data:image/png;base64,AAAA')).toBe('data:image/png;base64,AAAA')
    expect(sanitizeCoverUrl('blob:https://example.com/uuid')).toBe('blob:https://example.com/uuid')
  })

  it('拒绝空值与危险协议', () => {
    const blocked: (string | null | undefined)[] = [
      undefined,
      null,
      '',
      '   ',
      'javascript:alert(1)',
      '  javascript:alert(1)  ',
      'JaVaScRiPt:alert(1)',
      'data:text/html,<script>alert(1)</script>',
      'vbscript:msgbox(1)',
      'ftp://example.com/a.png',
      'file:///etc/passwd',
      '//evil.example/a.png',
      '/\\evil.example/a.png',
      '/\t/evil.com/x.png',
      '/\n/evil.com/x.png',
      '/\r\\evil.com/x.png',
      'https://example.com/a\tb.webp',
    ]
    for (const url of blocked) {
      expect(sanitizeCoverUrl(url)).toBeNull()
    }
  })
})

describe('route-cover 生成逻辑', () => {
  it('同一路线 id 与标签产出完全确定性的图案', () => {
    const a = coverPattern('route-001', ['历史', '书院'])
    const b = coverPattern('route-001', ['历史', '书院'])
    expect(a).toEqual(b)
    expect(hashString('route-001')).toBe(hashString('route-001'))
  })

  it('不同路线 id 产出差异化点位坐标', () => {
    const a = coverPattern('route-alpha', ['市井'])
    const b = coverPattern('route-beta', ['市井'])
    expect(a.nodes).not.toEqual(b.nodes)
    expect(a.trackPath).not.toBe(b.trackPath)
  })

  it('所有网格、节点坐标严格落在 0..100 范围内', () => {
    const pattern = coverPattern('route-bounds-check', ['江景', '夜景'])
    expect(pattern.nodes.length).toBeGreaterThanOrEqual(3)
    expect(pattern.nodes.length).toBeLessThanOrEqual(5)
    for (const node of pattern.nodes) {
      expect(node.x).toBeGreaterThanOrEqual(0)
      expect(node.x).toBeLessThanOrEqual(100)
      expect(node.y).toBeGreaterThanOrEqual(0)
      expect(node.y).toBeLessThanOrEqual(100)
    }
    for (const x of pattern.gridX) {
      expect(x).toBeGreaterThanOrEqual(0)
      expect(x).toBeLessThanOrEqual(100)
    }
    for (const y of pattern.gridY) {
      expect(y).toBeGreaterThanOrEqual(0)
      expect(y).toBeLessThanOrEqual(100)
    }
    expect(pattern.contours.length).toBeGreaterThanOrEqual(2)
  })

  it('按主题标签映射不同色板，未知主题回退默认钴蓝', () => {
    expect(themePalette(['历史', '书院']).from).toBe('#1e3a8a')
    expect(themePalette(['市井', '美食']).from).toBe('#a6521b')
    expect(themePalette(['江景', '自然']).from).toBe('#0f766e')
    expect(themePalette(['近代史', '建筑']).from).toBe('#475569')
    expect(themePalette(['漫步']).from).toBe('#1d4ed8')
  })
})
