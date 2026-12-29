import { expect, test } from '@playwright/test'

import { installFakeAmap, readAmapLog } from './fake-amap'
import { stubApi } from './fixtures'

const GCJ = {
  yuelu: [112.956777, 28.182017],
  aiwan: [112.949659, 28.179903],
  juzi: [112.9616, 28.1755],
} as const

test('注入假 AMap：初始化、点位/折线、激活 panTo、marker 点击、fitView 与销毁', async ({
  page,
}) => {
  const unexpected: string[] = []
  await installFakeAmap(page)
  await stubApi(page, unexpected)

  await page.goto('/routes/r-e2e')
  await expect(page.locator('.map-stage')).toBeVisible()
  await page.locator('.map-stage').scrollIntoViewIfNeeded()

  await expect(page.locator('.amap-map')).toBeVisible()
  await expect(page.locator('.mode-note')).toHaveText('高德地图')

  await expect
    .poll(async () => (await readAmapLog(page)).markerCreates.length)
    .toBe(3)
  await expect
    .poll(async () => (await readAmapLog(page)).fitViews.length)
    .toBe(1)

  const log = await readAmapLog(page)
  expect(log.mapInits).toHaveLength(1)
  expect(log.mapInits[0]).toMatchObject({
    center: GCJ.yuelu,
    zoom: 13,
    scrollWheel: false,
    viewMode: '2D',
    containerClass: 'amap-map',
  })
  expect(
    log.markerCreates.map((marker) => ({
      title: marker.title,
      lon: marker.lon,
      lat: marker.lat,
    })),
  ).toEqual([
    { title: '1. 岳麓书院', lon: GCJ.yuelu[0], lat: GCJ.yuelu[1] },
    { title: '2. 爱晚亭', lon: GCJ.aiwan[0], lat: GCJ.aiwan[1] },
    { title: '3. 橘子洲头', lon: GCJ.juzi[0], lat: GCJ.juzi[1] },
  ])
  expect(
    log.polylineCreates.map((line) => ({
      path: line.path,
      strokeColor: line.strokeColor,
    })),
  ).toEqual([
    {
      path: [GCJ.yuelu, GCJ.aiwan, GCJ.juzi],
      strokeColor: '#2563eb',
    },
  ])
  expect(log.fitViews[0]).toEqual({ markerCount: 3, lineCount: 1, total: 4 })
  await expect(page.locator('.amap-map .route-pin')).toHaveCount(3)

  // 点击路线详情点位列表：activePin 变化触发 panTo，marker 内容重建为高亮态
  await page.locator('.stop-index-list .stop-btn').nth(1).click()
  await expect
    .poll(async () => (await readAmapLog(page)).panTos.at(-1))
    .toEqual(GCJ.aiwan)
  await expect(page.locator('.amap-map .route-pin.is-active')).toHaveText('2')

  // 直接点击地图上的 marker：DOM 点击回调 emit('select')，同样触发 panTo
  await page.locator('.amap-map .route-pin').filter({ hasText: /^3$/ }).click()
  await expect
    .poll(async () => (await readAmapLog(page)).markerClicks)
    .toContain('3. 橘子洲头')
  await expect
    .poll(async () => (await readAmapLog(page)).panTos.at(-1))
    .toEqual(GCJ.juzi)
  await expect(page.locator('.amap-map .route-pin.is-active')).toHaveText('3')

  // 触控板双指滑动（无 ctrlKey）平移地图而非缩放；双指捏合（ctrlKey=true）缩放地图
  await page.locator('.amap-map').evaluate((el) => {
    el.dispatchEvent(
      new WheelEvent('wheel', { deltaX: 18, deltaY: -24, ctrlKey: false, cancelable: true }),
    )
    el.dispatchEvent(
      new WheelEvent('wheel', { deltaX: 0, deltaY: -50, ctrlKey: true, cancelable: true }),
    )
  })
  const afterWheel = await readAmapLog(page)
  expect(afterWheel.panBys).toEqual([[-18, 24, 0]])
  expect(afterWheel.zooms).toEqual([13.5])

  // 站内跳到登录页使 RouteMap 卸载，验证 clearOverlays + map.destroy
  await page.locator('a.login-pill').click()
  await page.waitForURL((url) => url.pathname === '/login')
  await expect
    .poll(async () => (await readAmapLog(page)).destroyCount)
    .toBe(1)
  const afterDestroy = await readAmapLog(page)
  expect(afterDestroy.liveMarkers).toEqual([])
  expect(afterDestroy.livePolylines).toEqual([])
  await expect(page.locator('.amap-map')).toHaveCount(0)
  expect(unexpected).toEqual([])
})
