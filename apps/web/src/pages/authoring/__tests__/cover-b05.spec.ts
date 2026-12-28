import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import type { Schemas } from '@/api/types'
import type { CoverStorage } from '../cover'

const mocks = vi.hoisted(() => ({
  patchDraft: vi.fn(),
  fetchDraftDetail: vi.fn(),
}))

vi.mock('@/api/endpoints', () => ({
  patchDraft: mocks.patchDraft,
  fetchDraftDetail: mocks.fetchDraftDetail,
}))

type CoverModule = typeof import('../cover')

function memoryStorage(): CoverStorage {
  const data = new Map<string, string>()
  return {
    read: (key) => data.get(key) ?? null,
    write: (key, value) => void data.set(key, value),
    remove: (key) => void data.delete(key),
  }
}

function draftDetail(overrides: Record<string, unknown> = {}): Schemas['RouteDraftDetail'] {
  return { id: 'd-1', lock_version: 1, nodes: [], ...overrides } as unknown as Schemas['RouteDraftDetail']
}

function draftEcho(overrides: Record<string, unknown> = {}): Schemas['RouteDraft'] {
  return { id: 'd-1', lock_version: 2, ...overrides } as unknown as Schemas['RouteDraft']
}

async function loadCover(): Promise<CoverModule> {
  vi.stubEnv('VITE_USE_MOCK', 'false')
  vi.resetModules()
  return import('../cover')
}

beforeEach(() => {
  mocks.patchDraft.mockReset()
  mocks.fetchDraftDetail.mockReset()
})

afterEach(() => {
  vi.unstubAllEnvs()
})

describe('B-05 封面云端同步默认路径', () => {
  it('真实模式默认开启云端同步', async () => {
    const cover = await loadCover()
    expect(cover.COVER_B05_READY).toBe(true)
    expect(cover.isCoverCloudEnabled()).toBe(true)
  })

  it('changeCover 默认调用真实 patchDraft，写入 cover_asset_id（含 null）并清掉暂存', async () => {
    const cover = await loadCover()
    const storage = memoryStorage()
    const detail = ref(draftDetail())
    const hook = cover.useAuthoringCover({
      detail,
      editable: ref(true),
      coverDeps: { storage },
    })
    hook.syncFromDetail(detail.value)

    mocks.patchDraft.mockResolvedValueOnce(
      draftEcho({ cover_asset_id: 'a-1', cover_url: 'https://cdn.test/1.jpg' }),
    )
    await hook.changeCover({ assetId: 'a-1', url: 'https://cdn.test/1.jpg' })
    expect(mocks.patchDraft).toHaveBeenNthCalledWith(
      1,
      'd-1',
      { cover_asset_id: 'a-1' },
      1,
    )
    expect(cover.readStashedCoverEntry('d-1', storage)).toBeNull()

    mocks.patchDraft.mockResolvedValueOnce(
      draftEcho({ lock_version: 3, cover_asset_id: null, cover_url: null }),
    )
    await hook.changeCover(null)
    expect(mocks.patchDraft).toHaveBeenNthCalledWith(
      2,
      'd-1',
      { cover_asset_id: null },
      2,
    )
    expect(cover.readStashedCoverEntry('d-1', storage)).toBeNull()
  })

  it('flushPending 默认走真实 patchDraft 同步 legacy 暂存，成功后删除暂存', async () => {
    const cover = await loadCover()
    const storage = memoryStorage()
    const stashed = { assetId: 'a-old', url: 'https://cdn.test/old.jpg' }
    cover.writeStashedCover('d-1', stashed, storage)
    const detail = ref(draftDetail())
    const hook = cover.useAuthoringCover({
      detail,
      editable: ref(true),
      coverDeps: { storage },
    })
    hook.syncFromDetail(detail.value)
    expect(hook.coverStaged.value).toBe(true)

    mocks.patchDraft.mockResolvedValueOnce(
      draftEcho({ cover_asset_id: 'a-old', cover_url: stashed.url }),
    )
    await hook.flushPending()

    expect(mocks.patchDraft).toHaveBeenCalledTimes(1)
    expect(mocks.patchDraft).toHaveBeenCalledWith(
      'd-1',
      { cover_asset_id: 'a-old' },
      1,
    )
    expect(cover.readStashedCoverEntry('d-1', storage)).toBeNull()
    expect(hook.coverStaged.value).toBe(false)
  })

  it('flushPending 失败后保留旧暂存并降级 manual，不自动重放', async () => {
    const cover = await loadCover()
    const storage = memoryStorage()
    const stashed = { assetId: 'a-old', url: 'https://cdn.test/old.jpg' }
    cover.writeStashedCover('d-1', stashed, storage)
    const detail = ref(draftDetail())
    const hook = cover.useAuthoringCover({
      detail,
      editable: ref(true),
      coverDeps: { storage },
    })
    hook.syncFromDetail(detail.value)

    mocks.patchDraft.mockRejectedValueOnce(new Error('网络失败'))
    await hook.flushPending()

    expect(mocks.patchDraft).toHaveBeenCalledTimes(1)
    expect(cover.readStashedCover('d-1', storage)).toEqual(stashed)
    expect(cover.readStashedCoverEntry('d-1', storage)?.source).toBe('manual')
    expect(hook.coverStaged.value).toBe(true)
    expect(hook.coverManualSync.value).toBe(true)

    await hook.flushPending()
    expect(mocks.patchDraft).toHaveBeenCalledTimes(1)
  })

  it('changeCover 失败时恢复旧 manual 暂存，flushPending 不自动重放', async () => {
    const cover = await loadCover()
    const storage = memoryStorage()
    const previous = { assetId: 'a-old', url: 'https://cdn.test/old.jpg' }
    cover.writeStashedCover('d-1', previous, storage, 'manual')
    const detail = ref(draftDetail())
    const hook = cover.useAuthoringCover({
      detail,
      editable: ref(true),
      coverDeps: { storage },
    })
    hook.syncFromDetail(detail.value)

    mocks.patchDraft.mockRejectedValueOnce(new Error('网络失败'))
    await hook.changeCover({ assetId: 'a-new', url: 'https://cdn.test/new.jpg' })

    expect(cover.readStashedCover('d-1', storage)).toEqual(previous)
    expect(cover.readStashedCoverEntry('d-1', storage)?.source).toBe('manual')
    expect(hook.coverManualSync.value).toBe(true)
    await hook.flushPending()
    expect(mocks.patchDraft).toHaveBeenCalledTimes(1)
  })

  it('不可编辑草稿显示暂存说明而不是同步中承诺，也不触发自动同步', async () => {
    const cover = await loadCover()
    const storage = memoryStorage()
    cover.writeStashedCover(
      'd-1',
      { assetId: 'a-old', url: 'https://cdn.test/old.jpg' },
      storage,
    )
    const detail = ref(draftDetail({ state: 'PENDING_REVIEW' }))
    const hook = cover.useAuthoringCover({
      detail,
      editable: ref(false),
      coverDeps: { storage },
    })
    hook.syncFromDetail(detail.value)

    expect(hook.coverStaged.value).toBe(true)
    expect(hook.coverNotice.value).toBe(cover.COVER_LOCKED_STAGED_NOTICE)
    expect(hook.coverNotice.value).not.toBe(cover.COVER_PENDING_SYNC_NOTICE)
    await hook.flushPending()
    expect(mocks.patchDraft).not.toHaveBeenCalled()
  })
})
