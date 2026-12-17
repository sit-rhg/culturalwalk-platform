import { describe, expect, it } from 'vitest'
import type { Schemas } from '@/api/types'
import { MARQUEE_SPOTS, pickFeatured } from '../featured'

function makeRoute(
  id: string,
  channel: 'official' | 'user',
  fav: number,
): Schemas['RouteSummary'] {
  return {
    id,
    title: `路线 ${id}`,
    channel,
    favorite_count: fav,
  }
}

describe('pickFeatured', () => {
  it('优先官方路线并按收藏数倒序，不足时由其余路线补齐并去重', () => {
    const list = [
      makeRoute('u1', 'user', 50),
      makeRoute('o1', 'official', 10),
      makeRoute('o2', 'official', 30),
      makeRoute('o2', 'official', 99),
      makeRoute('u2', 'user', 80),
      makeRoute('u3', 'user', 5),
    ]
    const picked = pickFeatured(list, 4)
    expect(picked.map((r) => r.id)).toEqual(['o2', 'o1', 'u2', 'u1'])
  })

  it('空列表或 limit <= 0 返回空数组', () => {
    expect(pickFeatured([], 5)).toEqual([])
    expect(pickFeatured([makeRoute('o1', 'official', 1)], 0)).toEqual([])
  })

  it('MARQUEE_SPOTS 固定包含 6 个长沙地标词条', () => {
    expect(MARQUEE_SPOTS).toHaveLength(6)
    for (const spot of MARQUEE_SPOTS) {
      expect(spot.label).toBeTruthy()
      expect(spot.tagline).toBeTruthy()
      expect(spot.keyword).toBeTruthy()
    }
  })
})
