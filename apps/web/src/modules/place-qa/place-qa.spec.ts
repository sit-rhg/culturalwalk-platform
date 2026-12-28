import { describe, expect, it, vi, beforeAll, afterEach } from 'vitest'
import type { Schemas } from '@/api/types'
import drawerSource from './PlaceQaDrawer.vue?raw'
import routeDetailSource from '@/pages/route-detail/index.vue?raw'

// shared/api 会在模块加载时读取登录态；Node 环境先补最小 localStorage。
const memory = new Map<string, string>()
vi.stubGlobal('localStorage', {
  getItem: (key: string) => memory.get(key) ?? null,
  setItem: (key: string, value: string) => void memory.set(key, value),
  removeItem: (key: string) => void memory.delete(key),
})

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('askPlaceQa 接口入口', () => {
  const fetchMock = vi.fn()
  let endpoints: typeof import('@/api/endpoints')

  beforeAll(async () => {
    vi.stubEnv('VITE_USE_MOCK', 'false')
    vi.resetModules()
    endpoints = await import('@/api/endpoints')
  })

  afterEach(() => {
    fetchMock.mockReset()
  })

  it('POST /places/{place_id}/qa，裁剪问题，匿名请求不附加 Authorization', async () => {
    vi.stubGlobal('fetch', fetchMock)
    const payload: Schemas['PlaceQaOutput'] = {
      answer: '书院创建于北宋开宝九年（976 年）。',
      citations: [],
      grounded: true,
      degraded: false,
    }
    fetchMock.mockResolvedValueOnce(jsonResponse(200, payload))

    const result = await endpoints.askPlaceQa('p-yuelushuyuan', '  何时创建？  ')

    expect(result).toEqual(payload)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(String(url)).toBe('/api/v1/places/p-yuelushuyuan/qa')
    expect(init.method).toBe('POST')
    expect(JSON.parse(String(init.body))).toEqual({ question: '何时创建？' })
    expect(new Headers(init.headers).get('Authorization')).toBeNull()
  })
})

describe('mock POST /places/:place_id/qa', () => {
  async function ask(placeId: string, question: string, token: string | null = null) {
    const { handleMock } = await import('@/shared/mock/handlers')
    return handleMock<Schemas['PlaceQaOutput']>(
      'POST',
      '/places/' + placeId + '/qa',
      new URLSearchParams(),
      { question },
      token,
    )
  }

  it('只用 verified/likely 且有 sources 的事实，返回固定四字段且 degraded=false', async () => {
    const result = await ask('p-yuelushuyuan', '讲堂里的忠孝廉节四字有什么来历？')
    const keys = Object.keys(result).sort()
    expect(keys).toEqual(['answer', 'citations', 'degraded', 'grounded'])
    expect(result.grounded).toBe(true)
    expect(result.degraded).toBe(false)
    expect(result.citations.length).toBeGreaterThan(0)
    expect(result.citations.every((fact) => ['verified', 'likely'].includes(fact.confidence))).toBe(true)
    expect(result.citations.every((fact) => (fact.sources?.length ?? 0) > 0)).toBe(true)
    expect(result.answer).toContain('根据本站已核实史料')
  })

  it('无命中时返回规范兜底文案与 grounded=false', async () => {
    const result = await ask('p-yuelushuyuan', '附近哪家奶茶店最好喝？')
    expect(result).toEqual({
      answer: '现有已核实文献暂未记载该问题相关史实。',
      citations: [],
      grounded: false,
      degraded: false,
    })
  })

  it('忽略 unverified 与无 sources 的史料', async () => {
    const result = await ask('p-aiwanting', '爱晚亭的匾额是谁写的？')
    expect(result.grounded).toBe(false)
    expect(result.citations).toEqual([])
    expect(result.citations.some((fact) => fact.id === 'f-004')).toBe(false)
  })

  it('非法问题 422，未知地点 404', async () => {
    await expect(ask('p-yuelushuyuan', '  a  ')).rejects.toMatchObject({ status: 422 })
    await expect(ask('p-does-not-exist', '这里有什么历史？')).rejects.toMatchObject({ status: 404 })
  })

  it('原型键名不会被当成站点，返回 404', async () => {
    await expect(ask('constructor', '这里有什么历史？')).rejects.toMatchObject({ status: 404 })
    await expect(ask('__proto__', '这里有什么历史？')).rejects.toMatchObject({ status: 404 })
  })
})

describe('suggestions 与问答纯逻辑', () => {
  it('按站点名和 culture_tags 确定性生成最多 4 条唯一建议', async () => {
    const { buildPlaceQaSuggestion } = await import('./suggestions')
    const first = buildPlaceQaSuggestion('岳麓书院', ['书院', '历史', '建筑'])
    const second = buildPlaceQaSuggestion('岳麓书院', ['书院', '历史', '建筑'])
    expect(first).toEqual(second)
    expect(first.length).toBeLessThanOrEqual(4)
    expect(first.length).toBeGreaterThan(0)
    expect(new Set(first).size).toBe(first.length)
    expect(first.some((item) => item.includes('岳麓书院'))).toBe(true)
    expect(first.some((item) => item.includes('书院'))).toBe(true)
    expect(first.some((item) => item.includes('历史'))).toBe(true)
  })

  it('没有 culture_tags 时仍生成不超过 4 条建议', async () => {
    const { buildPlaceQaSuggestion } = await import('./suggestions')
    const items = buildPlaceQaSuggestion('橘子洲头', [])
    expect(items.length).toBeGreaterThan(0)
    expect(items.length).toBeLessThanOrEqual(4)
    expect(items.every((item) => item.includes('橘子洲头'))).toBe(true)
  })

  it('超长站点名与标签生成的建议仍在 2..120 字内且唯一、最多 4 条', async () => {
    const { buildPlaceQaSuggestion, PLACE_QA_MIN_LENGTH, PLACE_QA_MAX_LENGTH } = await import(
      './suggestions'
    )
    const items = buildPlaceQaSuggestion('很长的站点名'.repeat(30), [
      '考古'.repeat(80),
      '建筑'.repeat(80),
      '历史',
    ])
    expect(items.length).toBeGreaterThan(0)
    expect(items.length).toBeLessThanOrEqual(4)
    expect(new Set(items).size).toBe(items.length)
    for (const item of items) {
      expect(item.length).toBeGreaterThanOrEqual(PLACE_QA_MIN_LENGTH)
      expect(item.length).toBeLessThanOrEqual(PLACE_QA_MAX_LENGTH)
    }
  })

  it('问题按 trim 后 2..120 字校验，计数同步', async () => {
    const { inspectPlaceQuestion } = await import('./suggestions')
    expect(inspectPlaceQuestion('  a  ')).toMatchObject({ valid: false, length: 1, trimmed: 'a' })
    expect(inspectPlaceQuestion('  历史  ')).toMatchObject({ valid: true, length: 2, trimmed: '历史' })
    expect(inspectPlaceQuestion('x'.repeat(121))).toMatchObject({ valid: false, length: 121 })
  })

  it('发送中或已满 10 轮时禁止继续发送', async () => {
    const { canSubmitPlaceQuestion } = await import('./suggestions')
    expect(canSubmitPlaceQuestion('历史渊源', false, 0)).toBe(true)
    expect(canSubmitPlaceQuestion('历史渊源', true, 0)).toBe(false)
    expect(canSubmitPlaceQuestion('历史渊源', false, 10)).toBe(false)
    expect(canSubmitPlaceQuestion('a', false, 0)).toBe(false)
  })

  it('IME 组合输入中的 Enter 不触发发送，Shift+Enter 也不发送', async () => {
    const { shouldSubmitOnEnter } = await import('./suggestions')
    expect(shouldSubmitOnEnter({ key: 'Enter', shiftKey: false, isComposing: true }, false)).toBe(false)
    expect(shouldSubmitOnEnter({ key: 'Enter', shiftKey: false, isComposing: false }, true)).toBe(false)
    expect(shouldSubmitOnEnter({ key: 'Enter', shiftKey: true, isComposing: false }, false)).toBe(false)
    expect(shouldSubmitOnEnter({ key: 'Enter', shiftKey: false, isComposing: false }, false)).toBe(true)
  })

  it('Esc 在 IME 组合输入中不会关闭抽屉', async () => {
    const { shouldCloseOnEscape } = await import('./suggestions')
    expect(shouldCloseOnEscape({ key: 'Escape', isComposing: true }, false)).toBe(false)
    expect(shouldCloseOnEscape({ key: 'Escape', isComposing: false, keyCode: 229 }, false)).toBe(false)
    expect(shouldCloseOnEscape({ key: 'Escape', isComposing: false }, true)).toBe(false)
    expect(shouldCloseOnEscape({ key: 'Enter', isComposing: false }, false)).toBe(false)
    expect(shouldCloseOnEscape({ key: 'Escape', isComposing: false }, false)).toBe(true)
  })

  it('Tab 焦点陷阱在首尾循环，并能从抽屉外收回焦点', async () => {
    const { nextFocusableIndex } = await import('./suggestions')
    expect(nextFocusableIndex(0, -1, false)).toBe(-1)
    expect(nextFocusableIndex(4, -1, false)).toBe(0)
    expect(nextFocusableIndex(4, -1, true)).toBe(3)
    expect(nextFocusableIndex(4, 0, true)).toBe(3)
    expect(nextFocusableIndex(4, 3, false)).toBe(0)
    expect(nextFocusableIndex(4, 1, false)).toBe(2)
    expect(nextFocusableIndex(4, 1, true)).toBe(0)
    expect(nextFocusableIndex(4, 4, false)).toBe(0)
  })

  it('429 RATE_LIMITED 映射为卡面指定文案并可重试', async () => {
    const { classifyPlaceQaError } = await import('./suggestions')
    const view = classifyPlaceQaError({ status: 429, code: 'RATE_LIMITED' })
    expect(view).toMatchObject({
      kind: 'rate_limit',
      message: '提问太频繁，请稍后再试',
      retryable: true,
    })
  })

  it('404、网络错误都有就地文案与重试', async () => {
    const { classifyPlaceQaError } = await import('./suggestions')
    const notFound = classifyPlaceQaError({ status: 404, code: 'PLACE_NOT_FOUND' })
    expect(notFound).toMatchObject({ kind: 'not_found', retryable: true })
    expect(notFound.message).toBeTruthy()

    const network = classifyPlaceQaError({ status: 0, code: 'NETWORK_ERROR' })
    expect(network).toMatchObject({ kind: 'network', retryable: true })
    expect(network.message).toBeTruthy()
  })

  it('grounded/degraded 展示视图严格按契约分支', async () => {
    const { placeQaResultView } = await import('./suggestions')
    const citation: Schemas['PlaceFact'] = {
      id: 'f-1',
      claim: '书院创建于北宋。',
      confidence: 'verified',
      sources: [{ title: '方志', url: 'https://example.org/a' }],
    }

    const grounded = placeQaResultView(
      { answer: '书院创建于北宋。', citations: [citation], grounded: true, degraded: false },
      '岳麓书院',
    )
    expect(grounded.showGroundedFallback).toBe(false)
    expect(grounded.showDegradedNotice).toBe(false)
    expect(grounded.answer).toBe('书院创建于北宋。')
    expect(grounded.citations).toEqual([citation])

    const fallback = placeQaResultView(
      { answer: '随便编的', citations: [], grounded: false, degraded: false },
      '岳麓书院',
    )
    expect(fallback.showGroundedFallback).toBe(true)
    expect(fallback.fallbackText).toBe('现有已核实文献暂未记载该问题相关史实')
    expect(fallback.rewriteHint).toContain('岳麓书院')

    const degraded = placeQaResultView(
      { answer: '规则摘要', citations: [citation], grounded: true, degraded: true },
      '岳麓书院',
    )
    expect(degraded.showDegradedNotice).toBe(true)
    expect(degraded.degradedNotice).toBe('AI 讲解暂不可用，当前为核实史料规则摘要')
  })
})

describe('PlaceQaDrawer 结构与可访问性', () => {
  it('打开时渲染 dialog 语义、站点副标题、输入约束与建议 chips', async () => {
    const { createSSRApp } = await import('vue')
    const { renderToString } = await import('vue/server-renderer')
    const Drawer = (await import('./PlaceQaDrawer.vue')).default
    const { PLACE_MAP } = await import('@/shared/mock/places')
    const place = PLACE_MAP['p-yuelushuyuan']!

    const html = await renderToString(createSSRApp(Drawer, { open: true, place }))

    expect(html).toContain('role="dialog"')
    expect(html).toContain('aria-modal="true"')
    expect(html).toMatch(/aria-labelledby="[^"]+"/)
    expect(html).toContain('岳麓书院')
    expect(html).toContain('仅依据本站已核实史料作答，不编造野史')
    expect(html).toContain('aria-live="polite"')
    expect(html).toContain('maxlength="120"')
    expect(html).toContain('历史渊源是什么？')
    expect(html).toContain('输入你的问题')
    expect(html).toContain('发送问题')
    expect(html).toContain('关闭问答')
    expect(html).toContain('问问这站的历史')
  })

  it('关闭时不渲染 dialog', async () => {
    const { createSSRApp } = await import('vue')
    const { renderToString } = await import('vue/server-renderer')
    const Drawer = (await import('./PlaceQaDrawer.vue')).default
    const { PLACE_MAP } = await import('@/shared/mock/places')

    const html = await renderToString(
      createSSRApp(Drawer, { open: false, place: PLACE_MAP['p-yuelushuyuan'] }),
    )
    expect(html).not.toContain('role="dialog"')
  })

  it('样式包含移动端 85vh、>=768px 右侧 420px 抽屉约束', () => {
    expect(drawerSource).toContain('max-height: 85vh')
    expect(drawerSource).toContain('width: 420px')
    expect(drawerSource).toMatch(/@media \(min-width: 768px\)/)
  })

  it('抽屉具备焦点陷阱、显式触发元素还原、输入不被发送禁用与中性引用标签', () => {
    expect(drawerSource).toContain('nextFocusableIndex')
    expect(drawerSource).toContain("event.key === 'Tab'")
    expect(drawerSource).toContain('props.trigger')
    expect(drawerSource).toContain('panelElement')
    const textarea = drawerSource.match(/<textarea[\s\S]*?\/>/)?.[0] ?? ''
    expect(textarea).toContain('maxlength')
    expect(textarea).not.toContain(':disabled')
    expect(drawerSource).toContain('<span class="muted qa-citation-label">参考史料</span>')
    expect(drawerSource).not.toContain('<span class="muted qa-citation-label">已核实史料</span>')
  })

  it('route-detail 将当前触发按钮传给抽屉并在关闭后归还焦点', () => {
    expect(routeDetailSource).toContain('shallowRef<HTMLElement | null>(null)')
    expect(routeDetailSource).toContain(
      '@click.stop="openPlaceQa(item.place, $event.currentTarget)"',
    )
    expect(routeDetailSource).toContain(':trigger="qaTrigger"')
  })
})
