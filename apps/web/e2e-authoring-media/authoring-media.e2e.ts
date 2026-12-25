import { expect, test, type Locator } from '@playwright/test'

import {
  COVER_STAGED_NOTICE,
  cleanMedia,
  createFakeAuthoringApi,
  detailFixture,
  expectStashedCover,
  invalidMimeFile,
  mediaCalls,
  nodeFixture,
  openAuthoringDraft,
  oversizedPng,
  pickFile,
  validPng,
} from './support'

async function columnCount(grid: Locator): Promise<number> {
  return grid.evaluate((element) => {
    const columns = window.getComputedStyle(element).gridTemplateColumns
    return columns.split(/\s+/).filter(Boolean).length
  })
}

test('封面：拒绝超限与非法格式，上传扫描后可预览、设为封面，移除后可重新上传', async ({
  page,
}) => {
  const api = createFakeAuthoringApi({ detail: detailFixture() })
  await openAuthoringDraft(page, api)

  const coverStatus = page.locator('.cover-status')
  const saveButton = page.locator('.save-row button')
  await expect(coverStatus).toHaveText('未设置路线封面')

  await pickFile(page, page.getByRole('button', { name: '上传封面', exact: true }), oversizedPng())
  await expect(coverStatus).toHaveText('图片大小不能超过 10MB')
  expect(mediaCalls(api)).toHaveLength(0)

  await pickFile(
    page,
    page.getByRole('button', { name: '重新上传', exact: true }),
    invalidMimeFile(),
  )
  await expect(coverStatus).toHaveText('仅支持 JPEG、PNG、WebP 格式的图片')
  expect(mediaCalls(api)).toHaveLength(0)

  await pickFile(
    page,
    page.getByRole('button', { name: '重新上传', exact: true }),
    validPng('cover-a.png'),
  )
  await expect(coverStatus).toHaveText('安全扫描中，请稍候…')
  await expect(saveButton).toBeDisabled()
  await expect(coverStatus).toHaveText('图片已通过安全检查，请设为封面')
  await expect(page.getByAltText('待设为封面的预览')).toBeVisible()

  await page.getByRole('button', { name: '设为封面', exact: true }).click()
  await expect(coverStatus).toHaveText('已设置路线封面')
  await expect(page.getByAltText('路线封面')).toBeVisible()
  await expect(page.locator('.cover-sync-row .cover-hint')).toHaveText(COVER_STAGED_NOTICE)
  await expectStashedCover(page, api.draftId, 'u06m01')
  expect(api.calls.filter((call) => call.method === 'PATCH')).toHaveLength(0)
  expect(api.calls.filter((call) => call.method === 'DELETE')).toHaveLength(0)

  await page.getByRole('button', { name: '移除封面', exact: true }).click()
  await expect(coverStatus).toHaveText('未设置路线封面')
  await expect(page.getByAltText('路线封面')).toHaveCount(0)
  await expectStashedCover(page, api.draftId, null)
  expect(api.calls.filter((call) => call.method === 'DELETE')).toHaveLength(0)

  await pickFile(page, page.getByRole('button', { name: '上传封面', exact: true }), validPng('cover-b.png'))
  await expect(coverStatus).toHaveText('安全扫描中，请稍候…')
  await expect(coverStatus).toHaveText('图片已通过安全检查，请设为封面')
  await page.getByRole('button', { name: '设为封面', exact: true }).click()
  await expect(coverStatus).toHaveText('已设置路线封面')
  await expect(page.getByAltText('路线封面')).toBeVisible()
  await expectStashedCover(page, api.draftId, 'u06m02')
  expect(api.calls.filter((call) => call.method === 'DELETE')).toHaveLength(0)
})

test('节点实拍图：扫描中唯一保存禁用并提示，达到 6 张上限显示提示，移除只解绑', async ({
  page,
}) => {
  const initialIds = ['u06i01', 'u06i02', 'u06i03', 'u06i04', 'u06i05']
  const api = createFakeAuthoringApi({
    detail: detailFixture({ nodes: [nodeFixture({ media_asset_ids: initialIds })] }),
    initialMedia: initialIds.map(cleanMedia),
  })
  await openAuthoringDraft(page, api)

  await expect(page.getByText('实拍图 (5/6)', { exact: true })).toBeVisible()
  for (const mediaId of initialIds) {
    await expect(page.getByAltText(`节点实拍图 #${mediaId}`)).toBeVisible()
  }
  const saveButton = page.locator('.save-row button')
  const addButton = page.getByRole('button', { name: '添加实拍图', exact: true })
  await expect(saveButton).toBeEnabled()
  await expect(saveButton).toHaveText('保存')

  await pickFile(page, addButton, validPng('site.png'))
  const pendingItem = page.locator('.node-media-item-pending')
  await expect(pendingItem).toHaveCount(1)
  await expect(pendingItem).toContainText('安全扫描中，请稍候…')
  await expect(page.getByText('实拍图 (6/6)', { exact: true })).toBeVisible()
  await expect(saveButton).toBeDisabled()
  await expect(saveButton).toHaveText('有 1 张图片正在处理，请稍候')

  await expect(pendingItem).toHaveCount(0)
  await expect(page.getByAltText('节点实拍图 #u06m01')).toBeVisible()
  await expect(page.getByText('实拍图 (6/6)', { exact: true })).toBeVisible()
  await expect(page.getByText('每个节点最多 6 张实拍图', { exact: true })).toBeVisible()
  await expect(addButton).toBeDisabled()
  await expect(saveButton).toBeEnabled()
  await expect(saveButton).toHaveText('保存')
  await expect(
    page.locator('.node-media-grid .node-media-item:not(.node-media-item-pending)'),
  ).toHaveCount(6)

  const firstBound = page.locator('.node-media-grid .node-media-item').first()
  await firstBound.locator('.node-media-remove').click()
  await expect(page.getByAltText('节点实拍图 #u06i01')).toHaveCount(0)
  await expect(page.getByAltText('节点实拍图 #u06m01')).toBeVisible()
  await expect(page.getByText('实拍图 (5/6)', { exact: true })).toBeVisible()
  await expect(page.getByText('每个节点最多 6 张实拍图', { exact: true })).toHaveCount(0)
  await expect(addButton).toBeEnabled()
  expect(api.calls.filter((call) => call.method === 'DELETE')).toHaveLength(0)

  await saveButton.click()
  await expect(page.locator('.saved')).toHaveText('已保存')
  const puts = api.calls.filter((call) => call.method === 'PUT')
  expect(puts).toHaveLength(1)
  expect(puts[0].ifMatch).toBe('1')
  const payload = puts[0].body as { nodes?: { media_asset_ids?: string[] }[] }
  expect(payload.nodes?.[0]?.media_asset_ids).toEqual([
    'u06i02',
    'u06i03',
    'u06i04',
    'u06i05',
    'u06m01',
  ])
  expect(api.calls.filter((call) => call.method === 'DELETE')).toHaveLength(0)
})

test('节点实拍图：安全扫描拒绝时展示错误、不绑定媒体并恢复保存', async ({ page }) => {
  const api = createFakeAuthoringApi({
    detail: detailFixture(),
    scanPlanByFilename: { 'rejected.png': ['scanning', 'rejected'] },
  })
  await openAuthoringDraft(page, api)

  await expect(page.getByText('实拍图 (0/6)', { exact: true })).toBeVisible()
  await pickFile(
    page,
    page.getByRole('button', { name: '添加实拍图', exact: true }),
    validPng('rejected.png'),
  )
  await expect(page.locator('.node-media-item-pending')).toContainText('安全扫描中，请稍候…')
  await expect(page.locator('.save-row button')).toBeDisabled()

  await expect(page.getByRole('alert')).toHaveText('图片未通过安全检查，请更换正常实拍照片重试')
  await expect(page.locator('.node-media-item-pending')).toHaveCount(0)
  await expect(page.getByText('实拍图 (0/6)', { exact: true })).toBeVisible()
  await expect(page.getByAltText(/^节点实拍图 #/)).toHaveCount(0)
  await expect(page.locator('.save-row button')).toBeEnabled()
  await expect(page.locator('.save-row button')).toHaveText('保存')
  expect(api.calls.filter((call) => call.method === 'DELETE')).toHaveLength(0)
})

test('非 EDITING 草稿只读：无上传、移除与保存入口，封面输入禁用', async ({ page }) => {
  const api = createFakeAuthoringApi({
    detail: detailFixture({
      state: 'SUBMITTED_LOCKED',
      nodes: [nodeFixture({ media_asset_ids: ['u06i01'] })],
    }),
    initialMedia: [cleanMedia('u06i01')],
  })
  await openAuthoringDraft(page, api)

  await expect(page.locator('.locked')).toHaveText('审核中：已提交审核，不能再改')
  await expect(page.getByAltText('节点实拍图 #u06i01')).toBeVisible()
  await expect(page.getByLabel('选择封面图片')).toBeDisabled()
  await expect(page.getByRole('button', { name: '上传封面', exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '添加实拍图', exact: true })).toHaveCount(0)
  await expect(page.locator('.node-media-remove')).toHaveCount(0)
  await expect(page.locator('.node-media-input')).toHaveCount(0)
  await expect(page.locator('.save-row')).toHaveCount(0)
  await expect(page.getByRole('button', { name: '保存基本信息', exact: true })).toHaveCount(0)
  await expect(page.locator('#meta-title')).toBeDisabled()
})

test('实拍图网格：375px 两列，桌面四列', async ({ page }) => {
  const ids = ['u06i01', 'u06i02', 'u06i03', 'u06i04']
  const api = createFakeAuthoringApi({
    detail: detailFixture({ nodes: [nodeFixture({ media_asset_ids: ids })] }),
    initialMedia: ids.map(cleanMedia),
  })
  await openAuthoringDraft(page, api)

  const grid = page.locator('.node-media-grid')
  await expect(grid.locator('.node-media-item')).toHaveCount(4)
  await expect.poll(() => columnCount(grid)).toBe(4)

  await page.setViewportSize({ width: 375, height: 812 })
  await expect.poll(() => columnCount(grid)).toBe(2)
  await expect(grid.locator('.node-media-item')).toHaveCount(4)
})

test('412 冲突后保留本地新上传媒体 ID 并提示合并，再次保存使用新锁版本', async ({ page }) => {
  const api = createFakeAuthoringApi({
    detail: detailFixture({ lock_version: 5 }),
    conflictOnFirstSave: true,
  })
  await openAuthoringDraft(page, api)

  const saveButton = page.locator('.save-row button')
  await expect(saveButton).toBeEnabled()
  await pickFile(
    page,
    page.getByRole('button', { name: '添加实拍图', exact: true }),
    validPng('conflict.png'),
  )
  await expect(page.getByAltText('节点实拍图 #u06m01')).toBeVisible()
  await expect(page.getByText('实拍图 (1/6)', { exact: true })).toBeVisible()
  await expect(saveButton).toBeEnabled()

  const mergeNotice =
    '草稿已在别处更新，已刷新草稿版本；本地刚上传的 1 张实拍图已保留，核对后再次保存即可合并'
  await saveButton.click()
  await expect(page.getByText(mergeNotice, { exact: true })).toBeVisible()
  await expect(page.getByAltText('节点实拍图 #u06m01')).toBeVisible()
  await expect(page.getByText('实拍图 (1/6)', { exact: true })).toBeVisible()
  await expect.poll(() => api.calls.filter((call) => call.method === 'PUT').length).toBe(1)
  let puts = api.calls.filter((call) => call.method === 'PUT')
  expect(puts[0].ifMatch).toBe('5')
  expect(api.draftSnapshot().lock_version).toBe(6)
  await expect(saveButton).toBeEnabled()
  await expect(saveButton).toHaveText('保存')

  await saveButton.click()
  await expect(page.locator('.saved')).toHaveText('已保存')
  await expect(page.getByText(mergeNotice, { exact: true })).toHaveCount(0)
  await expect.poll(() => api.calls.filter((call) => call.method === 'PUT').length).toBe(2)
  puts = api.calls.filter((call) => call.method === 'PUT')
  expect(puts[1].ifMatch).toBe('6')
  const payload = puts[1].body as { nodes?: { media_asset_ids?: string[] }[] }
  expect(payload.nodes?.[0]?.media_asset_ids).toEqual(['u06m01'])
  expect(api.draftSnapshot().lock_version).toBe(7)
  expect(api.draftSnapshot().nodes?.[0]?.media_asset_ids).toEqual(['u06m01'])
  await expect(page.getByAltText('节点实拍图 #u06m01')).toBeVisible()
})
