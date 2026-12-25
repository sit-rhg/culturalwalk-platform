import { expect, test } from '@playwright/test'

import { FALLBACK_NOTICE } from './fake-amap'
import { stubApi } from './fixtures'

test('高德脚本加载失败：清理 script 并回退 SVG，显示降级提示', async ({ page }) => {
  const unexpected: string[] = []
  const amapRequests: string[] = []
  await stubApi(page, unexpected)
  await page.route('https://webapi.amap.com/**', async (route) => {
    amapRequests.push(route.request().url())
    await route.abort('failed')
  })

  await page.goto('/routes/r-e2e')
  await expect(page.locator('.map-stage')).toBeVisible()
  await page.locator('.map-stage').scrollIntoViewIfNeeded()

  await expect(page.locator('.fallback-notice')).toHaveText(FALLBACK_NOTICE)
  await expect(page.locator('svg.map')).toBeVisible()
  await expect(page.locator('.mode-note')).toHaveText('点位示意图')
  await expect(page.locator('.amap-map')).toHaveCount(0)
  await expect
    .poll(() => page.locator('script[src*="webapi.amap.com"]').count())
    .toBe(0)

  expect(amapRequests).toEqual(['https://webapi.amap.com/maps?v=2.0&key=e2e-test-key'])
  const securityConfig = await page.evaluate(
    () => (window as unknown as { _AMapSecurityConfig?: unknown })._AMapSecurityConfig ?? null,
  )
  expect(securityConfig).toEqual({ securityJsCode: 'e2e-test-security' })
  expect(unexpected).toEqual([])
})

test('高德脚本 8 秒超时：未响应时回退 SVG 并显示降级提示', async ({ page }) => {
  test.setTimeout(30_000)
  const unexpected: string[] = []
  await stubApi(page, unexpected)
  let requestedAt = 0
  let releaseRoute!: () => void
  const holdRoute = new Promise<void>((resolve) => {
    releaseRoute = resolve
  })
  await page.route('https://webapi.amap.com/**', async (route) => {
    requestedAt = Date.now()
    await holdRoute
    // 超时后 loader 已移除 script，浏览器可能已取消请求，abort 失败是预期情况
    await route.abort('timedout').catch(() => {})
  })

  try {
    await page.goto('/routes/r-e2e', { waitUntil: 'domcontentloaded' })
    await expect(page.locator('.map-stage')).toBeVisible()
    await page.locator('.map-stage').scrollIntoViewIfNeeded()
    await expect.poll(() => requestedAt).toBeGreaterThan(0)

    await expect(page.locator('.fallback-notice')).toHaveText(FALLBACK_NOTICE, {
      timeout: 11_000,
    })
    const elapsed = Date.now() - requestedAt
    // 路由被 hold 住，只有 loader 自己的 8s 定时器会触发回退
    expect(elapsed).toBeGreaterThanOrEqual(7000)
    expect(elapsed).toBeLessThan(11000)

    await expect(page.locator('svg.map')).toBeVisible()
    await expect(page.locator('.mode-note')).toHaveText('点位示意图')
    await expect(page.locator('.amap-map')).toHaveCount(0)
    await expect
      .poll(() => page.locator('script[src*="webapi.amap.com"]').count())
      .toBe(0)
    expect(unexpected).toEqual([])
  } finally {
    releaseRoute()
  }
})
