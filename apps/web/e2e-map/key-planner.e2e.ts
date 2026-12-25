import { expect, test } from '@playwright/test'

import { installFakeAmap, readAmapLog } from './fake-amap'
import { seedSession, stubApi } from './fixtures'

const DAY1_LINE_1 = [
  [112.956777, 28.182017],
  [112.953268, 28.18101],
  [112.949659, 28.179903],
]
const DAY1_LINE_2 = [
  [112.949659, 28.179903],
  [112.958481, 28.176021],
  // leg_from_prev.polyline 没有 crs 字段，RouteMap 统一按默认 WGS84 转 GCJ-02
  [112.967106, 28.172041],
]
const DAY2_LINE = [
  [112.977341, 28.197766],
  [112.981053, 28.199376],
  [112.984666, 28.200886],
]

test('规划页按天切换：地图点位与 leg_from_prev 折线同步更新', async ({ page }) => {
  const unexpected: string[] = []
  await seedSession(page)
  await installFakeAmap(page)
  await stubApi(page, unexpected)

  await page.goto('/planner?planId=plan-e2e-1')
  await expect(page.locator('.plan-map-card')).toBeVisible()
  await expect(page.locator('.day-tab')).toHaveCount(2)
  await expect(page.locator('.day-tab').nth(0)).toHaveText('第 1 天')
  await expect(page.locator('.day-tab').nth(0)).toHaveAttribute('aria-pressed', 'true')

  await page.locator('.plan-map-card .map-stage').scrollIntoViewIfNeeded()
  await expect(page.locator('.plan-map-card .amap-map')).toBeVisible()
  await expect(page.locator('.plan-map-card .mode-note')).toHaveText('高德地图')
  await expect
    .poll(async () => (await readAmapLog(page)).mapInits.length)
    .toBe(1)

  await expect
    .poll(async () => (await readAmapLog(page)).liveMarkers.map((m) => m.title))
    .toEqual(['1. 岳麓书院', '2. 爱晚亭', '3. 橘子洲头'])
  await expect
    .poll(async () => (await readAmapLog(page)).livePolylines.map((l) => l.path))
    .toEqual([DAY1_LINE_1, DAY1_LINE_2])
  await expect
    .poll(async () => (await readAmapLog(page)).fitViews.at(-1))
    .toEqual({ markerCount: 3, lineCount: 2, total: 5 })
  await expect(page.locator('.plan-map-card .amap-map .route-pin')).toHaveCount(3)

  await page.getByRole('button', { name: '第 2 天', exact: true }).click()
  await expect(page.locator('.day-tab').nth(1)).toHaveAttribute('aria-pressed', 'true')

  await expect
    .poll(async () => (await readAmapLog(page)).liveMarkers.map((m) => m.title))
    .toEqual(['1. 湖南省博物馆', '2. 天心阁'])
  await expect
    .poll(async () => (await readAmapLog(page)).livePolylines.map((l) => l.path))
    .toEqual([DAY2_LINE])
  await expect
    .poll(async () => (await readAmapLog(page)).fitViews.at(-1))
    .toEqual({ markerCount: 2, lineCount: 1, total: 3 })
  await expect(page.locator('.plan-map-card .amap-map .route-pin')).toHaveCount(2)
  expect(unexpected).toEqual([])
})
