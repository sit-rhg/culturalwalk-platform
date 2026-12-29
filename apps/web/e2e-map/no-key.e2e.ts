import { expect, test } from '@playwright/test'

import { installFakeAmap, readAmapLog } from './fake-amap'
import { stubApi } from './fixtures'

test('无 Key 时不请求高德脚本，直接用 SVG 点位示意图', async ({ page }) => {
  const amapRequests: string[] = []
  page.on('request', (request) => {
    if (request.url().includes('webapi.amap.com')) amapRequests.push(request.url())
  })
  await installFakeAmap(page)
  await stubApi(page)

  await page.goto('/routes/r-e2e')

  await expect(page.locator('svg.map')).toBeVisible()
  await expect(page.locator('svg.map .pin-group')).toHaveCount(3)
  await expect(page.locator('.mode-note')).toHaveText('点位示意图')
  await expect(page.locator('.amap-map')).toHaveCount(0)
  await expect(page.locator('.fallback-notice')).toHaveCount(0)

  const log = await readAmapLog(page)
  expect(log.mapInits).toEqual([])
  expect(amapRequests).toEqual([])
  const securityConfig = await page.evaluate(
    () => (window as unknown as { _AMapSecurityConfig?: unknown })._AMapSecurityConfig ?? null,
  )
  expect(securityConfig).toBeNull()
})
