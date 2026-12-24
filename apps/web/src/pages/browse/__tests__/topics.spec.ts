import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fetchRoutePage } from '@/api/endpoints'
import type { Schemas } from '@/api/types'
import { BASE_BROWSE_THEMES } from '../filters'
import { loadShowcaseData } from '../featured'
import { TOPIC_SEEDS, computeTopics } from '../topics'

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

  it('没有命中专题时 topics 为空数组', async () => {
    vi.mocked(fetchRoutePage).mockResolvedValue({
      items: [makeRoute('o1', 'official', 1, ['历史'])],
      nextCursor: null,
    })
    const data = await loadShowcaseData()
    expect(data.topics).toEqual([])
  })
})
