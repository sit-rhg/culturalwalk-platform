import { expect, test, type Page } from '@playwright/test'

/**
 * v1.0.2 核心端到端闭环验收（REQ-01 ～ REQ-12）：
 * 1. 普通用户访问 /admin 被路由守卫拦回发现页；
 * 2. /me 编辑个人简介并同步展示在公开作者主页 /users/:id；
 * 3. /planner 回访已存行程 → 复制分享链接 → 匿名访问公开只读分享页 + 无效 token 404；
 * 4. /authoring 补新来源并绑定节点、编辑元数据保存 → 投稿 → 审核退回 → 重投 → 通过 → 发布上线
 *    → 详情页核验备注/开放时间/作者链接/GCJ-02 地图链接 → 后台「已发布路线」下线 → 详情 404
 *    → 后台「审计日志」查到下线留痕。
 */

const DEMO_USER = 'demo@demo.local'
const REVIEWER = 'reviewer@demo.local'

const STAMP = new Date().toISOString().replace(/[^0-9]/g, '').slice(0, 14)
const BIO_TEXT = `长沙老城漫步记录 ${STAMP}`
const ROUTE_TITLE = `V102 闭环 ${STAMP}`
const NODE_NOTE = `V102 节点备注：上午九点前入馆人少 ${STAMP}`
const CONTRIB_CLAIM = `V102 补录：旧碑刻原件现藏于院内廊下 ${STAMP}`
const CONTRIB_TITLE = `V102 碑刻抄录 ${STAMP}`

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

function navLink(page: Page, label: string) {
  return page.getByRole('navigation', { name: '主导航' }).getByRole('link', { name: label, exact: true })
}

async function loginWithDemoAccount(page: Page, username: string): Promise<void> {
  await page.goto('/login')
  const demoButton = page.getByRole('button', { name: new RegExp(escapeRegExp(username)) })
  await expect(demoButton).toBeVisible()
  await demoButton.click()
  await expect(page.getByLabel('用户名')).toHaveValue(username)
  await page.locator('form').getByRole('button', { name: '登录', exact: true }).click()
  await expect(page.getByRole('heading', { name: '发现', exact: true })).toBeVisible()
}

async function logoutFromMe(page: Page): Promise<void> {
  await navLink(page, '我的').click()
  await expect(page.getByRole('heading', { name: '我的主页', exact: true })).toBeVisible()
  await page.getByRole('button', { name: '退出登录', exact: true }).click()
  await expect(page).toHaveURL(/\/login/)
}

test('v1.0.2 全链路：权限守卫 / 简介与公开主页 / 行程分享 / 补来源退回重提与下线审计', async ({
  page,
}) => {
  let sharePath = ''
  let publicProfileHref = ''
  let publishedRouteHref = ''

  await test.step('普通用户直访 /admin 被前端角色守卫送回首页', async () => {
    await loginWithDemoAccount(page, DEMO_USER)
    await page.goto('/admin')
    await expect(page).toHaveURL(/\/$/)
    await expect(page.getByRole('heading', { name: '发现', exact: true })).toBeVisible()
  })

  await test.step('在 /me 编辑个人简介并校验公开作者主页 /users/:id', async () => {
    await navLink(page, '我的').click()
    await expect(page.getByRole('heading', { name: '我的主页', exact: true })).toBeVisible()

    await page.getByRole('button', { name: '编辑简介', exact: true }).click()
    await page.locator('textarea.bio-input').fill(BIO_TEXT)
    await page.getByRole('button', { name: '保存', exact: true }).click()
    await expect(page.getByText('简介已更新', { exact: true })).toBeVisible()
    await expect(page.getByText(BIO_TEXT, { exact: true })).toBeVisible()

    const profileLink = page.getByRole('link', { name: /查看我的公开主页/ })
    await expect(profileLink).toBeVisible()
    publicProfileHref = (await profileLink.getAttribute('href')) ?? ''
    expect(publicProfileHref).toMatch(/^\/users\//)
  })

  await test.step('规划页查看已存行程并生成公开分享链接', async () => {
    await navLink(page, '规划').click()
    await expect(page.getByRole('heading', { name: '规划行程', exact: true })).toBeVisible()

    const savedSection = page.locator('section.saved-box')
    await expect(savedSection).toBeVisible()
    const firstViewBtn = savedSection.getByRole('button', { name: '查看', exact: true }).first()
    await expect(firstViewBtn).toBeVisible()
    await firstViewBtn.click()

    const shareBtn = page.getByRole('button', { name: '复制分享链接', exact: true })
    await expect(shareBtn).toBeVisible()
    await shareBtn.click()

    const shareLink = page.locator('a[href^="/plans/shared/"]').first()
    await expect(shareLink).toBeVisible()
    sharePath = (await shareLink.getAttribute('href')) ?? ''
    expect(sharePath).toMatch(/^\/plans\/shared\//)
  })

  await test.step('退出登录后匿名访问公开分享页、无效分享页及公开作者主页', async () => {
    await logoutFromMe(page)

    await page.goto(sharePath)
    await expect(page.getByRole('heading', { name: '分享行程', exact: true })).toBeVisible()
    await expect(page.getByText(/日文化行程/)).toBeVisible()

    await page.goto('/plans/shared/invalid-token-e2e-check')
    await expect(page.getByText('分享链接无效或已失效', { exact: true })).toBeVisible()

    await page.goto(publicProfileHref)
    await expect(page.getByRole('heading', { name: '作者主页', exact: true })).toBeVisible()
    await expect(page.getByText(BIO_TEXT, { exact: true })).toBeVisible()
  })

  await test.step('创作页新建草稿、补新来源并绑定节点、改元数据后提交审核', async () => {
    await loginWithDemoAccount(page, DEMO_USER)
    await navLink(page, '创作').click()
    await expect(page.getByRole('heading', { name: '创作路线', exact: true })).toBeVisible()

    await page.getByRole('button', { name: '新建草稿', exact: true }).click()
    await page.getByPlaceholder('例如：城南旧事：第一师范与白沙井').fill(ROUTE_TITLE)
    await page.getByRole('button', { name: '创建', exact: true }).click()
    await expect(page.getByText(ROUTE_TITLE, { exact: true }).first()).toBeVisible()

    // 添加 2 个节点（第 1 个与第 2 个不同点位）
    for (const idx of [1, 2]) {
      await page.getByRole('button', { name: '添加节点', exact: true }).click()
      const addCard = page.locator('.add-card')
      await expect(addCard).toBeVisible()
      await addCard.getByLabel('地点').selectOption({ index: idx })
      await addCard.getByRole('button', { name: '加入末尾', exact: true }).click()
      await expect(addCard).toBeHidden()
    }

    // 编辑节点 1 备注与补充新来源并自动勾选
    const firstNode = page.locator('ol.nodes > li.node').first()
    await firstNode.getByPlaceholder('开放时间、排队情况…').fill(NODE_NOTE)
    await firstNode.getByRole('button', { name: /文化来源/ }).click()
    await firstNode.getByRole('button', { name: '+ 补充新来源', exact: true }).click()
    await firstNode.getByLabel('文化说明（必填）').fill(CONTRIB_CLAIM)
    await firstNode.getByLabel('来源出处标题（必填）').fill(CONTRIB_TITLE)
    await firstNode.getByRole('button', { name: '提交待核实来源并勾选', exact: true }).click()
    await expect(firstNode.getByRole('button', { name: /文化来源（已选 1 条）/ })).toBeVisible()

    // 保存节点
    await page.getByRole('button', { name: '保存', exact: true }).click()
    await expect(page.getByText('已保存', { exact: true })).toBeVisible()

    // 去投稿页提交
    await navLink(page, '投稿').click()
    const draftCard = page.locator('article.draft-card').filter({ hasText: ROUTE_TITLE })
    await expect(draftCard).toBeVisible()
    await draftCard.getByRole('button', { name: '提交审核', exact: true }).click()
    const dialog = page.getByRole('dialog')
    await dialog.getByRole('button', { name: '确认提交', exact: true }).click()
    await expect(draftCard.locator('.badge')).toHaveText('审核中')
  })

  await test.step('审核员退回修改 → 作者重投 → 审核通过并发布上线', async () => {
    await logoutFromMe(page)
    await loginWithDemoAccount(page, REVIEWER)
    await page.goto('/admin')
    await expect(page.getByRole('heading', { name: '审核后台', exact: true })).toBeVisible()

    // 第 1 次：领取并退回修改
    const taskRow1 = page.getByRole('button', { name: new RegExp(escapeRegExp(ROUTE_TITLE)) }).first()
    await expect(taskRow1).toBeVisible()
    await taskRow1.getByRole('button', { name: '领取', exact: true }).click()
    await expect(taskRow1.getByText('审核中', { exact: true })).toBeVisible()
    await taskRow1.press('Enter')
    await expect(page.getByText(`版本对照 · ${ROUTE_TITLE}`, { exact: true })).toBeVisible()
    await expect(page.getByText(/来源 1 条/)).toBeVisible()

    await page.getByRole('button', { name: '退回修改', exact: true }).click()
    const rejectDialog = page.getByRole('dialog')
    await rejectDialog.locator('textarea').fill('端到端验收退回：请核对第二站的停留时长与补充备注。')
    await rejectDialog.getByRole('button', { name: '确认退回', exact: true }).click()
    await expect(page.getByText(/已退回修改/)).toBeVisible()

    // 切回作者重新提交
    await logoutFromMe(page)
    await loginWithDemoAccount(page, DEMO_USER)
    await navLink(page, '投稿').click()
    const draftCard = page.locator('article.draft-card').filter({ hasText: ROUTE_TITLE })
    await expect(draftCard.locator('.badge')).toHaveText('编辑中')
    await draftCard.getByRole('button', { name: '提交审核', exact: true }).click()
    await page.getByRole('dialog').getByRole('button', { name: '确认提交', exact: true }).click()
    await expect(draftCard.locator('.badge')).toHaveText('审核中')

    // 审核员通过并发布
    await logoutFromMe(page)
    await loginWithDemoAccount(page, REVIEWER)
    await page.goto('/admin')
    const openRow = page
      .locator('li[role="button"]')
      .filter({ hasText: ROUTE_TITLE })
      .filter({ hasText: '待领取' })
      .first()
    await expect(openRow).toBeVisible()
    await openRow.getByRole('button', { name: '领取', exact: true }).click()

    const claimedRow = page
      .locator('li[role="button"]')
      .filter({ hasText: ROUTE_TITLE })
      .filter({ hasText: '审核中' })
      .first()
    await expect(claimedRow).toBeVisible()
    await claimedRow.press('Enter')

    await page.getByRole('button', { name: '通过', exact: true }).click()
    await page.getByRole('dialog').getByRole('button', { name: '确认通过', exact: true }).click()
    await expect(page.getByText(/已通过，任务/)).toBeVisible()

    const doneRow = page
      .locator('li[role="button"]')
      .filter({ hasText: ROUTE_TITLE })
      .filter({ hasText: '发布上线' })
      .first()
    await doneRow.getByRole('button', { name: '发布上线', exact: true }).click()
    await expect(page.getByText('已发布上线，发现页现在能看到它', { exact: true })).toBeVisible()
  })

  await test.step('详情页验证备注、作者主页跳转、GCJ-02 地图外链', async () => {
    await navLink(page, '发现').click()
    const routeCard = page
      .locator('main a[href^="/routes/"]')
      .filter({ hasText: ROUTE_TITLE })
      .first()
    await expect(routeCard).toBeVisible()
    publishedRouteHref = (await routeCard.getAttribute('href')) ?? ''
    await routeCard.click()

    await expect(page.getByRole('heading', { name: ROUTE_TITLE, exact: true })).toBeVisible()
    await expect(page.getByText(`作者备注：${NODE_NOTE}`, { exact: true })).toBeVisible()
    await expect(page.locator('a.author-link[href^="/users/"]')).toBeVisible()
    const amapHref = await page.getByRole('link', { name: '在地图里打开', exact: true }).first().getAttribute('href')
    expect(amapHref).toContain('https://uri.amap.com/marker?position=')
  })

  await test.step('审核后台「已发布路线」下线 → 前台详情立即 404 → 「审计日志」留痕', async () => {
    await page.goto('/admin')
    await page.getByRole('tab', { name: '已发布路线', exact: true }).click()
    const pubItem = page.locator('li.pub-card').filter({ hasText: ROUTE_TITLE }).first()
    await expect(pubItem).toBeVisible()
    await pubItem.getByRole('button', { name: '下线', exact: true }).click()

    const unpubDialog = page.getByRole('dialog')
    await expect(unpubDialog).toBeVisible()
    await unpubDialog.locator('textarea').fill('端到端验收下线：临时闭馆维护，暂不对公开发现页展示。')
    await unpubDialog.getByRole('button', { name: '确认下线', exact: true }).click()
    await expect(page.getByText(/已下线路线/)).toBeVisible()

    // 验证「审计日志」Tab 能查到下线记录
    await page.getByRole('tab', { name: '审计日志', exact: true }).click()
    await expect(page.getByText('publication.unpublish', { exact: true }).first()).toBeVisible()

    // 验证前台直接访问已下线路线详情立即提示不存在/已下架
    await page.goto(publishedRouteHref)
    await expect(page.getByText('这条路线不存在或已下架', { exact: true })).toBeVisible()
  })
})
