import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fetchHome } from '@/api/endpoints'
import type { Schemas } from '@/api/types'
import {
  buildQuickThemes,
  loadShowcaseData,
  resetShowcaseCache,
} from '../featured'
import indexSource from '../index.vue?raw'
import showcaseSource from '../FeaturedShowcase.vue?raw'
import featuredSource from '../featured.ts?raw'
import { buildMockHome, handleMock, mockRoutePublishedAt } from '@/shared/mock/handlers'

vi.mock('@/api/endpoints', () => ({
  fetchHome: vi.fn(),
}))

type RouteSummary = Schemas['RouteSummary']
type HomeResponse = Schemas['HomeResponse']

function makeRoute(
  id: string,
  channel: 'official' | 'user',
  favoriteCount: number,
  themeTags: string[] = [],
): RouteSummary {
  return {
    id,
    title: `路线 ${id}`,
    channel,
    favorite_count: favoriteCount,
    theme_tags: themeTags,
  }
}

function makeHome(overrides: Partial<HomeResponse> = {}): HomeResponse {
  return {
    featured_official: [makeRoute('o1', 'official', 10, ['历史'])],
    trending_community: [makeRoute('u1', 'user', 8, ['市井'])],
    themes: [{ tag: '历史', route_count: 1 }],
    topics: [
      {
        id: 'shuyuan',
        title: '书院与文脉',
        subtitle: '书院 · 历史 · 教育　共 1 条',
        theme: '书院',
        route_count: 1,
      },
    ],
    ...overrides,
  }
}

describe('buildQuickThemes', () => {
  const fallback = ['历史', '建筑', '市井', '美食', '江景', '夜景']

  it('加载中或加载失败时回退主题不带计数，不伪造 0', () => {
    const themes = buildQuickThemes([], [], fallback)
    expect(themes.map((theme) => theme.tag)).toEqual(fallback)
    expect(themes.every((theme) => theme.route_count === null)).toBe(true)
  })

  it('只给 data.themes 已确认的主题展示计数，未命中为 null，真实 0 保留', () => {
    const themes = buildQuickThemes(
      ['历史', '建筑', '红色'],
      [
        { tag: '历史', route_count: 2 },
        { tag: '红色', route_count: 0 },
      ],
      fallback,
    )
    expect(themes).toEqual([
      { tag: '历史', route_count: 2 },
      { tag: '建筑', route_count: null },
      { tag: '红色', route_count: 0 },
    ])
  })

  it('未传预设主题时优先使用已确认的 data.themes', () => {
    const themes = buildQuickThemes([], [{ tag: '教育', route_count: 3 }], fallback)
    expect(themes).toEqual([{ tag: '教育', route_count: 3 }])
  })
})

describe('loadShowcaseData 消费 GET /home', () => {
  beforeEach(() => {
    vi.mocked(fetchHome).mockReset()
    resetShowcaseCache()
  })

  it('透传 city 并直接返回 /home 的生成类型数据，不在本地二次聚合或截断', async () => {
    const home = makeHome({
      featured_official: [
        makeRoute('o2', 'official', 30, ['教育', '历史']),
        makeRoute('o1', 'official', 10, ['历史']),
      ],
      themes: Array.from({ length: 12 }, (_, index) => ({
        tag: `主题${index + 1}`,
        route_count: index === 0 ? 3 : 1,
      })),
      topics: Array.from({ length: 5 }, (_, index) => ({
        id: `topic-${index + 1}`,
        title: `专题${index + 1}`,
        subtitle: '来自服务端',
        theme: '历史',
        route_count: 1,
      })),
    })
    vi.mocked(fetchHome).mockResolvedValue({ data: home, etag: '"home-v1"', notModified: false })

    const data = await loadShowcaseData({ city: ' 长沙 ' })

    expect(fetchHome).toHaveBeenCalledWith({
      city: '长沙',
      ifNoneMatch: undefined,
      signal: undefined,
    })
    expect(data).toBe(home)
    expect(data.topics).toHaveLength(5)
  })

  it('同城第二次请求透传上一次 ETag，304 时复用缓存数据', async () => {
    const home = makeHome()
    vi.mocked(fetchHome)
      .mockResolvedValueOnce({ data: home, etag: '"home-v1"', notModified: false })
      .mockResolvedValueOnce({ data: null, etag: '"home-v1"', notModified: true })

    const first = await loadShowcaseData()
    const second = await loadShowcaseData()

    expect(vi.mocked(fetchHome).mock.calls[1]?.[0]).toEqual({
      city: undefined,
      ifNoneMatch: '"home-v1"',
      signal: undefined,
    })
    expect(second).toBe(first)
    expect(second).toBe(home)
  })

  it('切换城市时不携带其他城市的 ETag，并更新缓存', async () => {
    const changsha = makeHome()
    const other = makeHome({ topics: [] })
    vi.mocked(fetchHome)
      .mockResolvedValueOnce({ data: changsha, etag: '"changsha-v1"', notModified: false })
      .mockResolvedValueOnce({ data: other, etag: '"other-v1"', notModified: false })

    await loadShowcaseData({ city: '长沙' })
    const result = await loadShowcaseData({ city: '武汉' })

    expect(vi.mocked(fetchHome).mock.calls[1]?.[0]).toEqual({
      city: '武汉',
      ifNoneMatch: undefined,
      signal: undefined,
    })
    expect(result).toBe(other)
  })

  it('服务端给空专题时原样保留，前端不再本地造专题', async () => {
    const home = makeHome({ topics: [] })
    vi.mocked(fetchHome).mockResolvedValue({ data: home, etag: null, notModified: false })

    const data = await loadShowcaseData()

    expect(data.topics).toEqual([])
  })
})

describe('mock GET /home 与 B-12 契约一致', () => {
  it('输出 6/6/12/5 上限、theme tag 去重并支持 city 别名', () => {
    const official = Array.from({ length: 8 }, (_, index) =>
      makeRoute(`o-${index}`, 'official', 100 - index, [` 主题${index} `, `主题${index}`]),
    )
    const communityTags = ['历史', '街巷', '博物馆', '亲子', '夜景', '江景', '散步', '书院']
    const community = Array.from({ length: 8 }, (_, index) =>
      makeRoute(`u-${index}`, 'user', 50, [
        index === 0 ? ' 共享 ' : '共享',
        communityTags[index],
      ]),
    )
    const routes = [...official, ...community]

    const home = buildMockHome(new URLSearchParams({ city: '长沙市' }), routes, new Map())

    expect(home.featured_official).toHaveLength(6)
    expect(home.trending_community).toHaveLength(6)
    expect(home.themes).toHaveLength(12)
    expect(home.topics).toHaveLength(5)
    expect(home.topics.every((topic) => topic.route_count >= 1)).toBe(true)
    expect(new Set(home.themes.map((theme) => theme.tag)).size).toBe(home.themes.length)
    expect(home.themes.find((theme) => theme.tag === '共享')?.route_count).toBe(8)
    expect(home.themes.some((theme) => theme.tag === ' 共享 ')).toBe(false)

    for (const city of ['长沙', '长沙市', 'changsha', 'CHANGSHA', ' 长沙 ']) {
      const aliased = buildMockHome(new URLSearchParams({ city }), routes, new Map())
      expect(aliased.featured_official).toHaveLength(6)
    }
    expect(buildMockHome(new URLSearchParams({ city: '武汉' }), routes, new Map())).toEqual({
      featured_official: [],
      trending_community: [],
      themes: [],
      topics: [],
    })
  })

  it('专题主 theme 不存在时回退到真实主题标签', () => {
    const home = buildMockHome(
      new URLSearchParams(),
      [makeRoute('r-history', 'official', 1, ['历史'])],
      new Map(),
    )

    expect(home.themes).toEqual([{ tag: '历史', route_count: 1 }])
    expect(home.topics.find((topic) => topic.id === 'shuyuan')?.theme).toBe('历史')
    expect(home.topics.find((topic) => topic.id === 'bowuguan')?.theme).toBe('历史')
  })

  it('同收藏数按 published_at desc 再按 route_id desc 破平局', () => {
    const routes = [
      makeRoute('r-a', 'official', 10, ['历史']),
      makeRoute('r-b', 'official', 10, ['历史']),
      makeRoute('r-c', 'official', 10, ['历史']),
      makeRoute('r-d', 'official', 11, ['历史']),
    ]
    const timestamps = new Map<string, string>([
      ['r-a', '2026-01-01T00:00:00.000Z'],
      ['r-b', '2026-01-02T00:00:00.000Z'],
      ['r-c', '2026-01-02T00:00:00.000Z'],
      ['r-d', '2025-12-31T00:00:00.000Z'],
    ])
    expect(
      buildMockHome(new URLSearchParams(), routes, timestamps).featured_official.map((r) => r.id),
    ).toEqual(['r-d', 'r-c', 'r-b', 'r-a'])

    const missingTimes = [
      makeRoute('r-a', 'official', 10, ['历史']),
      makeRoute('r-b', 'official', 10, ['历史']),
      makeRoute('r-c', 'official', 10, ['历史']),
    ]
    expect(
      buildMockHome(new URLSearchParams(), missingTimes, new Map()).featured_official.map(
        (r) => r.id,
      ),
    ).toEqual(['r-c', 'r-b', 'r-a'])
  })

  it('发布时把真实 nowIso 写入 route -> published_at 映射', async () => {
    const before = mockRoutePublishedAt('r-jiangbian')
    const submission = await handleMock<Schemas['SubmissionDetail']>(
      'GET',
      '/submissions/s-003',
      new URLSearchParams(),
      undefined,
      null,
      { demo: true },
    )
    if (!submission.current_publication_id) throw new Error('s-003 当前没有可下线的发布')
    await handleMock(
      'POST',
      `/publications/${submission.current_publication_id}/unpublish`,
      new URLSearchParams(),
      { reason: '测试发布前下线当前版本' },
      null,
      { demo: true },
    )
    await handleMock('POST', '/submissions/s-003/publish', new URLSearchParams(), {}, null, {
      demo: true,
    })
    const after = mockRoutePublishedAt('r-jiangbian')

    expect(before).toBeTruthy()
    expect(after).toBeTruthy()
    expect(after).not.toBe(before)
    expect(Number.isNaN(Date.parse(after ?? ''))).toBe(false)
  })
})

describe('A-11 契约切换静态保障', () => {
  it('featured 使用生成的 Home 类型与 /home，不再保留 /routes 适配器或临时类型', () => {
    expect(featuredSource).toContain("Schemas['HomeResponse']")
    expect(featuredSource).toContain("Schemas['HomeTheme']")
    expect(featuredSource).toContain("Schemas['HomeTopic']")
    expect(featuredSource).toContain('fetchHome')
    expect(featuredSource).not.toContain('fetchRoutePage')
    expect(featuredSource).not.toContain('临时视图类型')
    expect(featuredSource).not.toContain('computeTopics')
  })

  it('筛选 DOM 顺序与桌面视觉/Tab 顺序一致，且只统计折叠区 4 项', () => {
    expect(indexSource).toContain('const moreFiltersOpen = ref(false)')
    expect(indexSource).toContain('更多筛选（已选 {{ secondaryFilterCount }} 项）')

    const start = indexSource.indexOf('<div id="browse-more-filters"')
    expect(start).toBeGreaterThan(-1)
    const end = indexSource.indexOf('</div>', start)
    const markup = indexSource.slice(start, end)
    const labels = [...markup.matchAll(/<select[^>]*aria-label="([^"]+)"/g)].map(
      (match) => match[1],
    )
    expect(labels).toEqual(['时长', '来源', '适合人群', '预算', '排序'])

    const countBlock =
      indexSource.match(/const secondaryFilterCount = computed\(([\s\S]*?)\n\)/)?.[1] ?? ''
    expect(countBlock).toContain('filters.value.duration')
    expect(countBlock).toContain('filters.value.channel')
    expect(countBlock).toContain('filters.value.audience')
    expect(countBlock).toContain('filters.value.budget')
    expect(countBlock).not.toContain('filters.value.sort')

    // 不再用 CSS order 改写视觉顺序，避免桌面和移动端展开后 Tab 焦点跳序。
    expect(indexSource).not.toMatch(/\border\s*:/)
    const mobileCss = indexSource.slice(indexSource.indexOf('@media (max-width: 640px)'))
    expect(mobileCss).toContain('display: contents')
    expect(mobileCss).toMatch(/\.secondary-cell\s*\{[^}]*display:\s*none/)
    expect(mobileCss).not.toMatch(/\.sort-cell\s*\{[^}]*display:\s*none/)
    expect(mobileCss).toContain('.selects.open .secondary-cell')
  })

  it('主题按钮仅在计数已知时显示路线数', () => {
    expect(showcaseSource).toContain('buildQuickThemes')
    expect(showcaseSource).toMatch(/v-if="item\.route_count !== null"/)
    expect(showcaseSource).not.toContain('counts.get(tag) ?? 0')
  })

  it('组件卸载中止首页请求，并忽略取消后的回写', () => {
    expect(showcaseSource).toContain('new AbortController()')
    expect(showcaseSource).toContain('loadShowcaseData({ signal: controller.signal })')
    expect(showcaseSource).toContain('loadController?.abort()')
    expect(showcaseSource).toContain('if (controller.signal.aborted) return')
  })
})
