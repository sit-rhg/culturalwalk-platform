import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fetchRoutePage } from '@/api/endpoints'
import type { Schemas } from '@/api/types'
import { BASE_BROWSE_THEMES } from '../filters'
import { buildQuickThemes, loadShowcaseData } from '../featured'
import { TOPIC_SEEDS, computeTopics } from '../topics'
import indexSource from '../index.vue?raw'
import showcaseSource from '../FeaturedShowcase.vue?raw'

vi.mock('@/api/endpoints', () => ({
  fetchRoutePage: vi.fn(),
}))

type RouteSummary = Schemas['RouteSummary']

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

describe('topics', () => {
  it('4-5 个长沙策展专题，id 唯一且 theme 都来自真实基础主题', () => {
    expect(TOPIC_SEEDS.length).toBeGreaterThanOrEqual(4)
    expect(TOPIC_SEEDS.length).toBeLessThanOrEqual(5)
    expect(new Set(TOPIC_SEEDS.map((topic) => topic.id)).size).toBe(TOPIC_SEEDS.length)
    for (const topic of TOPIC_SEEDS) {
      expect(BASE_BROWSE_THEMES).toContain(topic.theme)
      expect(topic.title).toBeTruthy()
      expect(topic.subtitle).toBeTruthy()
    }
  })

  it('computeTopics 按 theme_tags 统计路线数，并隐藏零命中专题', () => {
    const routes: Pick<RouteSummary, 'theme_tags'>[] = [
      { theme_tags: ['教育', '历史'] },
      { theme_tags: ['教育'] },
      { theme_tags: ['红色'] },
      { theme_tags: [] },
      {},
    ]
    const topics = computeTopics(routes)
    expect(topics.map((topic) => topic.id)).toEqual(['academies', 'red-memory'])
    expect(topics.find((topic) => topic.id === 'academies')?.route_count).toBe(2)
    expect(topics.find((topic) => topic.id === 'red-memory')?.route_count).toBe(1)
    expect(topics.every((topic) => topic.route_count >= 1)).toBe(true)
  })

  it('computeTopics 空输入返回空数组', () => {
    expect(computeTopics([])).toEqual([])
  })
})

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

describe('loadShowcaseData', () => {
  beforeEach(() => {
    vi.mocked(fetchRoutePage).mockReset()
  })

  it('用现有 GET /routes 聚合出与 /home 同构的结构，并限制数组上限', async () => {
    const officials = Array.from({ length: 7 }, (_, index) =>
      makeRoute(
        `o${index + 1}`,
        'official',
        (index + 1) * 10,
        index === 0
          ? ['教育', '历史']
          : index === 1
            ? ['民俗', '美食']
            : index === 2
              ? ['自然']
              : index === 3
                ? ['近代史', '历史']
                : index === 4
                  ? ['红色']
                  : [],
      ),
    )
    const users = Array.from({ length: 7 }, (_, index) =>
      makeRoute(
        `u${index + 1}`,
        'user',
        (7 - index) * 10,
        index === 6
          ? ['教育', ...Array.from({ length: 13 }, (_, tagIndex) => `主题${tagIndex + 1}`)]
          : [],
      ),
    )
    const items = [...officials, ...users, makeRoute('o1', 'official', 999, [])]
    vi.mocked(fetchRoutePage).mockResolvedValue({ items, nextCursor: null })

    const data = await loadShowcaseData({ city: '长沙' })

    const query = new URLSearchParams(vi.mocked(fetchRoutePage).mock.calls[0]?.[0] ?? '')
    expect(query.get('limit')).toBe('50')
    expect(query.get('city')).toBe('长沙')

    expect(data.featured_official).toHaveLength(6)
    expect(data.featured_official.every((route) => route.channel === 'official')).toBe(true)
    expect(data.featured_official.map((route) => route.id)).toEqual([
      'o7',
      'o6',
      'o5',
      'o4',
      'o3',
      'o2',
    ])
    expect(data.featured_official.filter((route) => route.id === 'o1')).toHaveLength(0)

    expect(data.trending_community).toHaveLength(6)
    expect(data.trending_community.every((route) => route.channel === 'user')).toBe(true)
    expect(data.trending_community[0]?.id).toBe('u1')

    expect(data.themes).toHaveLength(12)
    expect(data.themes[0]).toEqual({ tag: '教育', route_count: 2 })
    expect(data.themes.every((theme) => theme.route_count >= 1)).toBe(true)

    expect(data.topics).toHaveLength(5)
    expect(
      data.topics.find((topic) => topic.id === 'academies')?.route_count,
    ).toBe(2)
    expect(data.topics.every((topic) => topic.route_count >= 1)).toBe(true)
  })

  it('同一路线重复 theme_tags 只计一次，空标签忽略', async () => {
    vi.mocked(fetchRoutePage).mockResolvedValue({
      items: [makeRoute('o1', 'official', 1, ['历史', '历史', '建筑', ''])],
      nextCursor: null,
    })
    const data = await loadShowcaseData()
    expect(data.themes).toEqual([
      { tag: '历史', route_count: 1 },
      { tag: '建筑', route_count: 1 },
    ])
  })

  it('没有命中专题时 topics 为空数组', async () => {
    vi.mocked(fetchRoutePage).mockResolvedValue({
      items: [makeRoute('o1', 'official', 1, ['历史'])],
      nextCursor: null,
    })
    const data = await loadShowcaseData()
    expect(data.topics).toEqual([])
  })
})

describe('browse UI 结构', () => {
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
})
