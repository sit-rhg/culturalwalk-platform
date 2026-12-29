import { expect, test, type Locator } from '@playwright/test'

import {
  cleanMedia,
  createFakeAuthoringApi,
  detailFixture,
  expectCoverStashCleared,
  expectDraftWriteCalls,
  expectNoMediaMutations,
  initialMediaId,
  invalidMimeFile,
  mediaCalls,
  nodeFixture,
  nodeMediaAlt,
  openAuthoringDraft,
  oversizedPng,
  pickFile,
  TEST_IMAGE_URL,
  uploadedMediaId,
  validPng,
  waitForHeldScan,
} from './support'

async function columnCount(grid: Locator): Promise<number> {
  return grid.evaluate((element) => {
    const columns = window.getComputedStyle(element).gridTemplateColumns
    return columns.split(/\s+/).filter(Boolean).length
  })
}

function draftPatches(api: ReturnType<typeof createFakeAuthoringApi>) {
  return api.calls.filter(
    (call) => call.method === 'PATCH' && call.path === `/route-drafts/${api.draftId}`,
  )
}

function expectIdempotencyKey(value: string | null): void {
  expect(value).not.toBeNull()
  expect(value?.length ?? 0).toBeGreaterThanOrEqual(8)
  expect(value?.length ?? 0).toBeLessThanOrEqual(64)
}

test('封面：拒绝超限与非法格式，上传扫描后可预览、设为封面，移除后可重新上传', async ({
  page,
}) => {
  const api = createFakeAuthoringApi({ detail: detailFixture() })
  await openAuthoringDraft(page, api)

  const coverStatus = page.locator('.cover-status')
  const saveButton = page.locator('.save-row button')
  const firstCoverId = uploadedMediaId(1)
  const secondCoverId = uploadedMediaId(2)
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
  await expect(coverStatus).toHaveText(/^上传中 \d+%$/)
  await expect(saveButton).toBeDisabled()
  api.releaseUpload(firstCoverId)
  await expect(coverStatus).toHaveText('安全扫描中，请稍候…')
  await expect(saveButton).toBeDisabled()
  await waitForHeldScan(api, firstCoverId)
  api.releaseScan(firstCoverId)
  await expect(coverStatus).toHaveText('图片已通过安全检查，请设为封面')
  await expect(page.getByAltText('待设为封面的预览')).toBeVisible()

  await page.getByRole('button', { name: '设为封面', exact: true }).click()
  await expect(page.getByRole('button', { name: '移除封面', exact: true })).toBeVisible()
  await expect(coverStatus).toHaveText('已设置路线封面')
  await expect(page.getByAltText('路线封面')).toBeVisible()
  await expect(page.locator('.cover-sync-row')).toHaveCount(0)
  await expectCoverStashCleared(page, api.draftId)
  await expect.poll(() => draftPatches(api).length).toBe(1)
  const firstPatch = draftPatches(api)[0]
  expect(firstPatch.ifMatch).toBe('1')
  expectIdempotencyKey(firstPatch.idempotencyKey)
  expect(firstPatch.body).toEqual({ cover_asset_id: firstCoverId })
  expect(api.draftSnapshot().cover_asset_id).toBe(firstCoverId)
  expect(api.draftSnapshot().cover_url).toBe(TEST_IMAGE_URL)
  expect(api.draftSnapshot().lock_version).toBe(2)
  expectNoMediaMutations(api)

  await page.getByRole('button', { name: '移除封面', exact: true }).click()
  await expect(page.getByRole('button', { name: '上传封面', exact: true })).toBeVisible()
  await expect(coverStatus).toHaveText('未设置路线封面')
  await expect(page.getByAltText('路线封面')).toHaveCount(0)
  await expect(page.locator('.cover-sync-row')).toHaveCount(0)
  await expectCoverStashCleared(page, api.draftId)
  await expect.poll(() => draftPatches(api).length).toBe(2)
  const removePatch = draftPatches(api)[1]
  expect(removePatch.ifMatch).toBe('2')
  expectIdempotencyKey(removePatch.idempotencyKey)
  expect(removePatch.body).toEqual({ cover_asset_id: null })
  expect(api.draftSnapshot().cover_asset_id).toBeNull()
  expect(api.draftSnapshot().cover_url).toBeNull()
  expect(api.draftSnapshot().lock_version).toBe(3)
  expectNoMediaMutations(api)

  await pickFile(
    page,
    page.getByRole('button', { name: '上传封面', exact: true }),
    validPng('cover-b.png'),
  )
  await expect(coverStatus).toHaveText(/^上传中 \d+%$/)
  api.releaseUpload(secondCoverId)
  await expect(coverStatus).toHaveText('安全扫描中，请稍候…')
  await waitForHeldScan(api, secondCoverId)
  api.releaseScan(secondCoverId)
  await expect(coverStatus).toHaveText('图片已通过安全检查，请设为封面')
  await page.getByRole('button', { name: '设为封面', exact: true }).click()
  await expect(page.getByRole('button', { name: '移除封面', exact: true })).toBeVisible()
  await expect(coverStatus).toHaveText('已设置路线封面')
  await expect(page.getByAltText('路线封面')).toBeVisible()
  await expect(page.locator('.cover-sync-row')).toHaveCount(0)
  await expectCoverStashCleared(page, api.draftId)
  await expect.poll(() => draftPatches(api).length).toBe(3)
  const secondPatch = draftPatches(api)[2]
  expect(secondPatch.ifMatch).toBe('3')
  expectIdempotencyKey(secondPatch.idempotencyKey)
  expect(secondPatch.body).toEqual({ cover_asset_id: secondCoverId })
  expect(api.draftSnapshot().cover_asset_id).toBe(secondCoverId)
  expect(api.draftSnapshot().cover_url).toBe(TEST_IMAGE_URL)
  expect(api.draftSnapshot().lock_version).toBe(4)
  expectDraftWriteCalls(api, 3)
  expectNoMediaMutations(api)
})

test('节点实拍图：扫描中唯一保存禁用并提示，达到 6 张上限显示提示，移除只解绑', async ({
  page,
}) => {
  const initialIds = [1, 2, 3, 4, 5].map(initialMediaId)
  const uploadedId = uploadedMediaId(1)
  const api = createFakeAuthoringApi({
    detail: detailFixture({ nodes: [nodeFixture({ media_asset_ids: initialIds })] }),
    initialMedia: initialIds.map(cleanMedia),
  })
  await openAuthoringDraft(page, api)

  await expect(page.getByText('实拍图 (5/6)', { exact: true })).toBeVisible()
  for (const mediaId of initialIds) {
    await expect(page.getByAltText(nodeMediaAlt(mediaId))).toBeVisible()
  }
  const saveButton = page.locator('.save-row button')
  const addButton = page.getByRole('button', { name: '添加实拍图', exact: true })
  await expect(saveButton).toBeEnabled()
  await expect(saveButton).toHaveText('保存')

  await pickFile(page, addButton, validPng('site.png'))
  const pendingItem = page.locator('.node-media-item-pending')
  await expect(pendingItem).toHaveCount(1)
  await expect(pendingItem).toContainText(/上传中 \d+%/)
  await expect(page.getByText('实拍图 (6/6)', { exact: true })).toBeVisible()
  await expect(saveButton).toBeDisabled()
  await expect(saveButton).toHaveText('有 1 张图片正在处理，请稍候')

  api.releaseUpload(uploadedId)
  await expect(pendingItem).toContainText('安全扫描中，请稍候…')
  await expect(saveButton).toBeDisabled()
  await expect(saveButton).toHaveText('有 1 张图片正在处理，请稍候')

  await waitForHeldScan(api, uploadedId)
  api.releaseScan(uploadedId)
  await expect(pendingItem).toHaveCount(0)
  await expect(page.getByAltText(nodeMediaAlt(uploadedId))).toBeVisible()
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
  await expect(page.getByAltText(nodeMediaAlt(initialIds[0]))).toHaveCount(0)
  await expect(page.getByAltText(nodeMediaAlt(uploadedId))).toBeVisible()
  await expect(page.getByText('实拍图 (5/6)', { exact: true })).toBeVisible()
  await expect(page.getByText('每个节点最多 6 张实拍图', { exact: true })).toHaveCount(0)
  await expect(addButton).toBeEnabled()
  expectNoMediaMutations(api)

  await saveButton.click()
  await expect(page.locator('.saved')).toHaveText('已保存')
  const puts = api.calls.filter((call) => call.method === 'PUT')
  expect(puts).toHaveLength(1)
  expect(puts[0].ifMatch).toBe('1')
  const payload = puts[0].body as { nodes?: { media_asset_ids?: string[] }[] }
  expect(payload.nodes?.[0]?.media_asset_ids).toEqual([...initialIds.slice(1), uploadedId])
  expectDraftWriteCalls(api, 0)
  expectNoMediaMutations(api)
})

test('节点实拍图：安全扫描拒绝时展示错误、不绑定媒体并恢复保存', async ({ page }) => {
  const uploadedId = uploadedMediaId(1)
  const api = createFakeAuthoringApi({
    detail: detailFixture(),
    scanOutcomeByFilename: { 'rejected.png': 'rejected' },
  })
  await openAuthoringDraft(page, api)

  await expect(page.getByText('实拍图 (0/6)', { exact: true })).toBeVisible()
  await pickFile(
    page,
    page.getByRole('button', { name: '添加实拍图', exact: true }),
    validPng('rejected.png'),
  )
  const pendingItem = page.locator('.node-media-item-pending')
  await expect(pendingItem).toContainText(/上传中 \d+%/)
  await expect(page.locator('.save-row button')).toBeDisabled()
  api.releaseUpload(uploadedId)
  await expect(pendingItem).toContainText('安全扫描中，请稍候…')
  await expect(page.locator('.save-row button')).toBeDisabled()
  await waitForHeldScan(api, uploadedId)
  api.releaseScan(uploadedId)

  await expect(page.getByRole('alert')).toHaveText('图片未通过安全检查，请更换正常实拍照片重试')
  await expect(pendingItem).toHaveCount(0)
  await expect(page.getByText('实拍图 (0/6)', { exact: true })).toBeVisible()
  await expect(page.getByAltText(/^节点实拍图 #/)).toHaveCount(0)
  const saveButton = page.locator('.save-row button')
  await expect(saveButton).toBeEnabled()
  await expect(saveButton).toHaveText('保存')

  await saveButton.click()
  await expect(page.locator('.saved')).toHaveText('已保存')
  const puts = api.calls.filter((call) => call.method === 'PUT')
  expect(puts).toHaveLength(1)
  const payload = puts[0].body as { nodes?: { media_asset_ids?: string[] }[] }
  expect(payload.nodes?.[0]?.media_asset_ids).toEqual([])
  expectDraftWriteCalls(api, 0)
  expectNoMediaMutations(api)
})

test('非 EDITING 草稿只读：已有封面无移除入口，无上传、移除与保存入口', async ({ page }) => {
  const coverId = initialMediaId(1)
  const api = createFakeAuthoringApi({
    detail: detailFixture({
      state: 'SUBMITTED_LOCKED',
      cover_asset_id: coverId,
      cover_url: TEST_IMAGE_URL,
      nodes: [nodeFixture({ media_asset_ids: [coverId] })],
    }),
    initialMedia: [cleanMedia(coverId)],
  })
  await openAuthoringDraft(page, api)

  await expect(page.locator('.locked')).toHaveText('审核中：已提交审核，不能再改')
  await expect(page.getByAltText('路线封面')).toBeVisible()
  await expect(page.getByRole('button', { name: '移除封面', exact: true })).toHaveCount(0)
  await expect(page.getByAltText(nodeMediaAlt(coverId))).toBeVisible()
  await expect(page.getByLabel('选择封面图片')).toBeDisabled()
  await expect(page.getByRole('button', { name: '上传封面', exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '更换封面', exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '添加实拍图', exact: true })).toHaveCount(0)
  await expect(page.locator('.node-media-remove')).toHaveCount(0)
  await expect(page.locator('.node-media-input')).toHaveCount(0)
  await expect(page.locator('.save-row')).toHaveCount(0)
  await expect(page.getByRole('button', { name: '保存基本信息', exact: true })).toHaveCount(0)
  await expect(page.locator('#meta-title')).toBeDisabled()
  expect(api.calls.filter((call) => call.method === 'PATCH')).toHaveLength(0)
  expectDraftWriteCalls(api, 0)
  expectNoMediaMutations(api)
})

test('实拍图网格：375px 两列，桌面四列', async ({ page }) => {
  const ids = [1, 2, 3, 4].map(initialMediaId)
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
  expectDraftWriteCalls(api, 0)
  expectNoMediaMutations(api)
})

test('412 冲突后保留本地新上传媒体 ID 并提示合并，再次保存使用新锁版本', async ({ page }) => {
  const uploadedId = uploadedMediaId(1)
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
  await expect(page.locator('.node-media-item-pending')).toContainText(/上传中 \d+%/)
  api.releaseUpload(uploadedId)
  await expect(page.locator('.node-media-item-pending')).toContainText('安全扫描中，请稍候…')
  await waitForHeldScan(api, uploadedId)
  api.releaseScan(uploadedId)
  await expect(page.getByAltText(nodeMediaAlt(uploadedId))).toBeVisible()
  await expect(page.getByText('实拍图 (1/6)', { exact: true })).toBeVisible()
  await expect(saveButton).toBeEnabled()

  const mergeNotice =
    '草稿已在别处更新，已刷新草稿版本；本地刚上传的 1 张实拍图已保留，核对后再次保存即可合并'
  await saveButton.click()
  await expect(page.getByText(mergeNotice, { exact: true })).toBeVisible()
  await expect(page.getByAltText(nodeMediaAlt(uploadedId))).toBeVisible()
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
  expect(payload.nodes?.[0]?.media_asset_ids).toEqual([uploadedId])
  expect(api.draftSnapshot().lock_version).toBe(7)
  expect(api.draftSnapshot().nodes?.[0]?.media_asset_ids).toEqual([uploadedId])
  await expect(page.getByAltText(nodeMediaAlt(uploadedId))).toBeVisible()
  expectDraftWriteCalls(api, 0)
  expectNoMediaMutations(api)
})
