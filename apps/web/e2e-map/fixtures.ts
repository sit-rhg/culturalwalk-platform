import type { Page } from '@playwright/test'

import type { PlanDetail, RouteDetail } from '../src/api/types'

const places = {
  yuelu: {
    id: 'place-yuelu',
    name: '岳麓书院',
    district: '岳麓区',
    lat: 28.1855,
    lon: 112.9513,
    crs: 'OGC:CRS84' as const,
  },
  aiwan: {
    id: 'place-aiwan',
    name: '爱晚亭',
    district: '岳麓区',
    lat: 28.1834,
    lon: 112.9442,
    crs: 'WGS84' as const,
  },
  juzi: {
    id: 'place-juzi',
    name: '橘子洲头',
    district: '岳麓区',
    lat: 28.1755,
    lon: 112.9616,
    crs: 'GCJ-02' as const,
  },
  museum: {
    id: 'place-museum',
    name: '湖南省博物馆',
    district: '开福区',
    lat: 28.2012,
    lon: 112.9718,
    crs: 'OGC:CRS84' as const,
  },
  tianxin: {
    id: 'place-tianxin',
    name: '天心阁',
    district: '天心区',
    lat: 28.2043,
    lon: 112.9791,
    crs: 'OGC:CRS84' as const,
  },
}

type PlanItem = NonNullable<NonNullable<PlanDetail['days_plan']>[number]['items']>[number]
type PlanLeg = NonNullable<PlanItem['leg_from_prev']>

function leg(
  fromName: string,
  toName: string,
  mode: PlanLeg['mode'],
  polyline: number[][],
): PlanLeg {
  return {
    from_name: fromName,
    to_name: toName,
    mode,
    distance_m: 800,
    duration_minutes: 12,
    instruction: '沿导航路线行进',
    polyline,
    degraded: false,
  }
}

export const routeDetail: RouteDetail = {
  id: 'r-e2e',
  title: '岳麓山下的双模地图测试线',
  channel: 'official',
  summary: 'E2E 夹具路线：覆盖 OGC:CRS84 / WGS84 / GCJ-02 三种坐标来源。',
  days: [
    {
      day_index: 1,
      items: [
        { position: 1, place_missing: false, place: places.yuelu },
        { position: 2, place_missing: false, place: places.aiwan },
        { position: 3, place_missing: false, place: places.juzi },
      ],
    },
  ],
}

export const planDetail: PlanDetail = {
  id: 'plan-e2e-1',
  state: 'READY',
  city: 'changsha',
  days: 2,
  people: 2,
  budget_total: 100000,
  days_plan: [
    {
      day_index: 1,
      intro: '第一天：岳麓山人文线',
      items: [
        { order: 1, place_missing: false, place: places.yuelu },
        {
          order: 2,
          place_missing: false,
          place: places.aiwan,
          leg_from_prev: leg(
            '岳麓书院',
            '爱晚亭',
            'walk',
            [
              [28.1855, 112.9513],
              [28.1845, 112.9478],
              [28.1834, 112.9442],
            ],
          ),
        },
        {
          order: 3,
          place_missing: false,
          place: places.juzi,
          leg_from_prev: leg(
            '爱晚亭',
            '橘子洲头',
            'metro',
            [
              [28.1834, 112.9442],
              [28.1795, 112.953],
              [28.1755, 112.9616],
            ],
          ),
        },
      ],
    },
    {
      day_index: 2,
      intro: '第二天：城中博物馆线',
      items: [
        { order: 1, place_missing: false, place: places.museum },
        {
          order: 2,
          place_missing: false,
          place: places.tianxin,
          leg_from_prev: leg(
            '湖南省博物馆',
            '天心阁',
            'taxi',
            [
              [28.2012, 112.9718],
              [28.2028, 112.9755],
              [28.2043, 112.9791],
            ],
          ),
        },
      ],
    },
  ],
}

/** 拦截所有 /api/v1 请求；未登记的请求记录并返回 404，避免静默漏断言。 */
export async function stubApi(page: Page, unexpected: string[] = []): Promise<void> {
  const responses: Record<string, unknown> = {
    '/api/v1/routes/r-e2e': routeDetail,
    '/api/v1/routes/r-e2e/comments': { items: [], next_cursor: null },
    '/api/v1/plans': { items: [], next_cursor: null },
    '/api/v1/plans/plan-e2e-1': planDetail,
  }
  await page.route('**/api/v1/**', async (route) => {
    const request = route.request()
    const pathname = new URL(request.url()).pathname
    const response = request.method() === 'GET' ? responses[pathname] : undefined
    if (response === undefined) {
      unexpected.push(request.method() + ' ' + pathname)
      await route.fulfill({
        status: 404,
        contentType: 'application/json',
        body: JSON.stringify({
          error: { code: 'NOT_FOUND', message: 'unexpected request: ' + pathname },
        }),
      })
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(response),
    })
  })
}

/** /planner 需要登录态；在应用模块读取 localStorage 前写入会话。 */
export async function seedSession(page: Page): Promise<void> {
  await page.addInitScript(() => {
    try {
      localStorage.setItem('cw_token', 'e2e-token')
      localStorage.setItem('cw_refresh_token', 'e2e-refresh-token')
      localStorage.setItem(
        'cw_user',
        JSON.stringify({ id: 'u-e2e', username: 'E2E', role: 'user' }),
      )
    } catch {
      /* about:blank 等无存储权限的初始文档忽略，真正导航时会再次执行 */
    }
  })
}
