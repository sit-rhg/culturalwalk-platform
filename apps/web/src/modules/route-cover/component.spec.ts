import { describe, expect, it } from 'vitest'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import RouteCover from './index.vue'

interface CoverProps {
  id: string
  title?: string | null
  tags?: readonly string[]
  coverUrl?: string | null
  variant?: 'card' | 'hero'
  eager?: boolean
  alt?: string
}

async function render(props: CoverProps): Promise<string> {
  return renderToString(createSSRApp({ render: () => h(RouteCover, props) }))
}

describe('RouteCover 组件', () => {
  it('默认懒加载、异步解码并保持装饰性 aria-hidden', async () => {
    const html = await render({ id: 'r1', title: '湘江夜：橘子洲头与太平街的灯' })
    expect(html).toContain('loading="lazy"')
    expect(html).toContain('decoding="async"')
    expect(html).toMatch(/ alt(?:=""|(?=[\s>]))/)
    expect(html).toContain('aria-hidden="true"')
    expect(html).toContain('class="cover-img"')
  })

  it('eager 与 alt 生效，容器不再对读屏隐藏', async () => {
    const html = await render({ id: 'r1', title: '路线', eager: true, alt: '路线封面' })
    expect(html).toContain('loading="eager"')
    expect(html).toContain('alt="路线封面"')
    expect(html).not.toContain('aria-hidden')
    expect(html).toContain('decoding="async"')
  })

  it('危险 coverUrl 不进入 img src，回退到实景图', async () => {
    const html = await render({ id: 'r1', coverUrl: 'javascript:alert(1)' })
    expect(html).not.toContain('javascript:')
    expect(html).toContain('/demo-photos/')
  })

  it('data:image 与 blob 封面直接进入 img src', async () => {
    const dataHtml = await render({ id: 'r1', coverUrl: 'data:image/png;base64,AAAA' })
    expect(dataHtml).toContain('src="data:image/png;base64,AAAA"')
    const blobHtml = await render({ id: 'r1', coverUrl: 'blob:https://example.com/uuid' })
    expect(blobHtml).toContain('src="blob:https://example.com/uuid"')
  })
})
