import { expect, test, type Page } from '@playwright/test'

/**
 * REQ-12 移动视口（375×812）适配与性能基线验收：
 * 1. 首页本地首屏加载耗时 ≤ 2000ms；
 * 2. 所有核心页面在 375×812 视口下零横向滚动（documentElement.scrollWidth <= innerWidth）。
 */

const REVIEWER = 'reviewer@demo.local'

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

async function assertNoHorizontalOverflow(page: Page, label: string): Promise<void> {
  const metrics = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  }))
  expect(
    metrics.scrollWidth,
    `页面「${label}」在 375px 视口下发生横向溢出：scrollWidth=${metrics.scrollWidth}, innerWidth=${metrics.innerWidth}`,
  ).toBeLessThanOrEqual(metrics.innerWidth)
}

test('375×812 移动视口全页面零横向滚动 & 首页首屏 ≤ 2000ms', async ({ page }) => {
  await test.step('首页首屏加载耗时 ≤ 2000ms 且无横向滚动', async () => {
    // 先预热一次开发服务器依赖编译，避免 CI 冷启动抖动影响首屏实测口径
    await page.goto('/', { waitUntil: 'domcontentloaded' })
    await expect(page.locator('main a[href^="/routes/"]').first()).toBeVisible()

    const start = Date.now()
    await page.goto('/', { waitUntil: 'domcontentloaded' })
    await expect(page.locator('main a[href^="/routes/"]').first()).toBeVisible()
    const elapsedMs = Date.now() - start
    expect(elapsedMs, `首页本地首屏耗时 ${elapsedMs}ms 超过 2000ms 上限`).toBeLessThanOrEqual(2000)
    await assertNoHorizontalOverflow(page, '发现页 /')
  })

  await test.step('路线详情页与公开作者主页无横向滚动', async () => {
    await page.locator('main a[href^="/routes/"]').first().click()
    await expect(page.locator('.route-detail h1.title')).toBeVisible()
    await assertNoHorizontalOverflow(page, '路线详情 /routes/:id')

    const authorLink = page.locator('a.author-link[href^="/users/"]')
    if (await authorLink.count()) {
      await authorLink.first().click()
      await expect(page.getByRole('heading', { name: '作者主页', exact: true })).toBeVisible()
      await assertNoHorizontalOverflow(page, '作者主页 /users/:id')
    }
  })

  await test.step('规划页与登录页无横向滚动', async () => {
    await page.goto('/planner')
    await expect(page.getByRole('heading', { name: '规划行程', exact: true })).toBeVisible()
    await assertNoHorizontalOverflow(page, '规划页 /planner')

    await page.goto('/login')
    await expect(page.locator('form button[type="submit"]')).toBeVisible()
    await assertNoHorizontalOverflow(page, '登录页 /login')
  })

  await test.step('登录后创作页、投稿页、我的页、管理端三 Tab 均无横向滚动', async () => {
    const demoButton = page.getByRole('button', { name: new RegExp(escapeRegExp(REVIEWER)) })
    await demoButton.click()
    await page.locator('form').getByRole('button', { name: '登录', exact: true }).click()
    await expect(page.getByRole('heading', { name: '发现', exact: true })).toBeVisible()

    await page.goto('/authoring')
    await expect(page.getByRole('heading', { name: '创作路线', exact: true })).toBeVisible()
    await assertNoHorizontalOverflow(page, '创作页 /authoring')

    await page.goto('/submit')
    await expect(page.getByRole('heading', { name: '我的路线', exact: true })).toBeVisible()
    await assertNoHorizontalOverflow(page, '投稿页 /submit')

    await page.goto('/me')
    await expect(page.getByRole('heading', { name: '我的主页', exact: true })).toBeVisible()
    await assertNoHorizontalOverflow(page, '我的页 /me')

    await page.goto('/admin')
    await expect(page.getByRole('heading', { name: '审核后台', exact: true })).toBeVisible()
    await assertNoHorizontalOverflow(page, '管理端-审核队列')

    await page.getByRole('tab', { name: '已发布路线', exact: true }).click()
    await expect(page.locator('ul.pub-list, .empty').first()).toBeVisible()
    await assertNoHorizontalOverflow(page, '管理端-已发布路线')

    await page.getByRole('tab', { name: '审计日志', exact: true }).click()
    await expect(page.locator('ul.audit-list, .empty').first()).toBeVisible()
    await assertNoHorizontalOverflow(page, '管理端-审计日志')
  })
})
