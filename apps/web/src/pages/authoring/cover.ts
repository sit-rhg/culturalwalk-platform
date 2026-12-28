/**
 * 创作页封面绑定：Mock 与真实模式都通过 patchDraft 写入 RouteDraftPatch.cover_asset_id
 *（B-05 / PR #277 已合入）。暂存键固定为 cw_draft_cover:<draftId>，仅用于迁移旧数据
 * 与同步失败后的手动重试，不得直接读写 localStorage（一律走 shared/storage）。
 */
import { computed, ref, type Ref } from 'vue'

import { errorMessage, isStaleDraftVersion } from '@/api/adapters'
import type { RouteDraftDetail } from '@/api/adapters'
import { fetchDraftDetail, patchDraft } from '@/api/endpoints'
import type { Schemas } from '@/api/types'
import { USE_MOCK } from '@/shared/api'
import { readItem, removeItem, writeItem } from '@/shared/storage'
import type { UploadedMedia } from '@/modules/media-upload/media-client'

export type CoverRef = UploadedMedia

export const COVER_STORAGE_PREFIX = 'cw_draft_cover:'
export const COVER_STAGED_NOTICE = '封面已安全上传并暂存本地，尚未同步到云端'
export const COVER_PENDING_SYNC_NOTICE = '封面已安全上传并暂存本地，正在随草稿同步到云端'
export const COVER_MANUAL_SYNC_NOTICE = '本地封面尚未同步到云端，请重试同步或重新选择封面'
export const COVER_LOCKED_STAGED_NOTICE =
  '封面已安全上传并暂存本地，草稿可编辑时可同步到云端'
export const COVER_CONFLICT_NOTICE =
  '草稿已在别处更新，已自动刷新为最新版本，请核对后重试'

/**
 * B-05 单点开关（PR #277 已合入，OpenAPI 2.1.7+ 的 RouteDraftPatch 含 cover_asset_id）。
 * 默认打开：真实模式直接 patchDraft({ cover_asset_id })；保留常量供测试显式回退。
 */
export const COVER_B05_READY = true

export interface CoverStorage {
  read(key: string): string | null
  write(key: string, value: string): void
  remove(key: string): void
}

const defaultStorage: CoverStorage = {
  read: readItem,
  write: writeItem,
  remove: removeItem,
}

export type CoverPatch = (
  draftId: string,
  patch: Schemas['RouteDraftPatch'],
  lockVersion: number,
) => Promise<Schemas['RouteDraft']>

export interface CoverDeps {
  /** 是否走云端草稿字段；默认 Mock 模式或 B-05 开关打开时为 true。 */
  cloudEnabled?: boolean
  patch?: CoverPatch
  storage?: CoverStorage
}

export function isCoverCloudEnabled(): boolean {
  return USE_MOCK || COVER_B05_READY
}

export function coverStagedNotice(cloudEnabled = isCoverCloudEnabled()): string {
  return cloudEnabled ? COVER_PENDING_SYNC_NOTICE : COVER_STAGED_NOTICE
}

export function coverStorageKey(draftId: string): string {
  return `${COVER_STORAGE_PREFIX}${draftId}`
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

/**
 * legacy：B-05 合入前由 fallback 写入的暂存，可自动迁移。
 * manual：迁移失败或被显式标记后的暂存，只能由用户主动重试同步，刷新不得自动重放。
 */
export type CoverStashSource = 'legacy' | 'manual'

export interface StashedCoverEntry {
  cover: CoverRef
  source: CoverStashSource
}

export function readStashedCoverEntry(
  draftId: string,
  storage: CoverStorage = defaultStorage,
): StashedCoverEntry | null {
  const raw = storage.read(coverStorageKey(draftId))
  if (!raw) return null
  try {
    const parsed: unknown = JSON.parse(raw)
    if (!isRecord(parsed)) return null
    const assetId = typeof parsed.asset_id === 'string' ? parsed.asset_id : ''
    const url = typeof parsed.url === 'string' ? parsed.url : ''
    if (!assetId || !url) return null
    // 旧记录没有 source，按 legacy 兼容；只有明确写 manual 的才禁止自动迁移。
    const source: CoverStashSource = parsed.source === 'manual' ? 'manual' : 'legacy'
    return { cover: { assetId, url }, source }
  } catch {
    return null
  }
}

export function writeStashedCoverEntry(
  draftId: string,
  entry: StashedCoverEntry | null,
  storage: CoverStorage = defaultStorage,
): void {
  const key = coverStorageKey(draftId)
  if (!entry) {
    storage.remove(key)
    return
  }
  storage.write(
    key,
    JSON.stringify({
      asset_id: entry.cover.assetId,
      url: entry.cover.url,
      source: entry.source,
    }),
  )
}

export function readStashedCover(
  draftId: string,
  storage: CoverStorage = defaultStorage,
): CoverRef | null {
  return readStashedCoverEntry(draftId, storage)?.cover ?? null
}

export function writeStashedCover(
  draftId: string,
  cover: CoverRef | null,
  storage: CoverStorage = defaultStorage,
  source: CoverStashSource = 'legacy',
): void {
  writeStashedCoverEntry(draftId, cover ? { cover, source } : null, storage)
}

/** 运行时草稿里的封面字段；按 unknown 窄化，兼容只回显部分字段的响应。 */
function coverFromDraft(draft: unknown): CoverRef | null {
  if (!isRecord(draft)) return null
  const assetId = typeof draft.cover_asset_id === 'string' ? draft.cover_asset_id : ''
  const url = typeof draft.cover_url === 'string' ? draft.cover_url : ''
  return assetId && url ? { assetId, url } : null
}

function draftCoverAssetId(draft: unknown): string {
  return isRecord(draft) && typeof draft.cover_asset_id === 'string' ? draft.cover_asset_id : ''
}

export interface DraftCoverState {
  cover: CoverRef | null
  /** 是否处于本地暂存/待同步态（需要展示提示条）。 */
  staged: boolean
}

export function readDraftCover(
  draft: unknown,
  draftId: string,
  deps: CoverDeps = {},
): DraftCoverState {
  const cloudEnabled = deps.cloudEnabled ?? isCoverCloudEnabled()
  const storage = deps.storage ?? defaultStorage
  if (!cloudEnabled) {
    const cover = readStashedCover(draftId, storage)
    return { cover, staged: cover !== null }
  }

  const runtime = coverFromDraft(draft)
  const stashed = readStashedCoverEntry(draftId, storage)?.cover ?? null
  if (!stashed) return { cover: runtime, staged: false }
  if (draftCoverAssetId(draft) === stashed.assetId) {
    // 云端已回显同一资产，遗留的本地副本只是待清理的旧账。
    writeStashedCoverEntry(draftId, null, storage)
    return { cover: runtime ?? stashed, staged: false }
  }
  // 开关打开前遗留的真实模式暂存视为待同步，优先展示待同步的新封面。
  return { cover: stashed, staged: true }
}

export interface PersistCoverResult extends DraftCoverState {
  draft?: Schemas['RouteDraft']
}

export async function persistDraftCover(
  draftId: string,
  lockVersion: number,
  cover: CoverRef | null,
  deps: CoverDeps = {},
): Promise<PersistCoverResult> {
  const cloudEnabled = deps.cloudEnabled ?? isCoverCloudEnabled()
  const storage = deps.storage ?? defaultStorage
  if (!cloudEnabled) {
    // 移除封面只是解除绑定，不调用 DELETE /media/{id}。
    writeStashedCover(draftId, cover, storage)
    return { cover, staged: cover !== null }
  }

  // 交互式 PATCH 不写新的自动迁移暂存：失败时 UI 会回滚到上一份封面，
  // 本地存储也必须回到同一状态，否则刷新会静默重放用户已经看到回滚的封面。
  const previousStash = readStashedCoverEntry(draftId, storage)
  try {
    const patch = deps.patch ?? patchDraft
    const payload: Schemas['RouteDraftPatch'] = {
      cover_asset_id: cover?.assetId ?? null,
    }
    const draft = await patch(draftId, payload, lockVersion)
    // 服务端已接受本次封面，之前遗留的待同步项随之失效。
    writeStashedCoverEntry(draftId, null, storage)
    const echoed = coverFromDraft(draft)
    if (echoed) return { cover: echoed, staged: false, draft }
    // 后端只回 cover_asset_id 或尚未回显 cover_url 时，继续用刚上传的预览地址。
    return { cover, staged: false, draft }
  } catch (error) {
    writeStashedCoverEntry(draftId, previousStash, storage)
    throw error
  }
}

export interface SyncCoverResult extends PersistCoverResult {
  hadPending: boolean
}

/** 把本地暂存（含 B-05 开关打开前遗留的）用当前 lock_version 一次性同步到云端。 */
export async function syncPendingCover(
  draft: unknown,
  draftId: string,
  lockVersion: number,
  deps: CoverDeps = {},
): Promise<SyncCoverResult> {
  const storage = deps.storage ?? defaultStorage
  const cloudEnabled = deps.cloudEnabled ?? isCoverCloudEnabled()
  if (!cloudEnabled) {
    const cover = readStashedCover(draftId, storage)
    return { cover, staged: cover !== null, hadPending: false }
  }
  const stashed = readStashedCoverEntry(draftId, storage)?.cover ?? null
  if (!stashed) {
    return { cover: coverFromDraft(draft), staged: false, hadPending: false }
  }
  if (draftCoverAssetId(draft) === stashed.assetId) {
    writeStashedCoverEntry(draftId, null, storage)
    return { cover: coverFromDraft(draft) ?? stashed, staged: false, hadPending: true }
  }
  try {
    const result = await persistDraftCover(draftId, lockVersion, stashed, deps)
    return { ...result, hadPending: true }
  } catch (error) {
    // 自动迁移失败（含 412）后保留封面，但降级为 manual：刷新不再自动覆盖服务端。
    writeStashedCoverEntry(draftId, { cover: stashed, source: 'manual' }, storage)
    throw error
  }
}

/** 412 基线刷新：只吸收服务器的最新锁版本和基线，保留当前未保存的节点。 */
export function mergeDraftBaseline<T extends { nodes?: unknown }>(current: T, latest: T): T {
  return { ...current, ...latest, nodes: current.nodes } as T
}

export interface AuthoringCoverOptions {
  detail: Ref<RouteDraftDetail | null>
  editable: { readonly value: boolean }
  isOtherSaving?: () => boolean
  coverDeps?: CoverDeps
  fetchLatest?: (draftId: string) => Promise<RouteDraftDetail>
  formatError?: (error: unknown) => string
  staleCheck?: (error: unknown) => boolean
}

/**
 * 页面级封面状态机：用自增序列而不是当前 detail.id 判定在途请求归属，
 * 这样切草稿/清空后旧请求既不能回写状态，也不会把封面保存锁永久留成 true。
 */
export function useAuthoringCover(options: AuthoringCoverOptions) {
  const cover = ref<CoverRef | null>(null)
  const coverStaged = ref(false)
  const coverSaving = ref(false)
  const coverBusy = ref(false)
  const coverError = ref('')
  const coverManualSync = ref(false)

  const deps = options.coverDeps ?? {}
  const storage = (): CoverStorage => deps.storage ?? defaultStorage
  const cloudEnabled = (): boolean => deps.cloudEnabled ?? isCoverCloudEnabled()
  const staleCheck = options.staleCheck ?? isStaleDraftVersion
  const formatError =
    options.formatError ?? ((error: unknown) => errorMessage(error, '网络异常，请稍后再试'))

  let seq = 0

  const coverNotice = computed(() => {
    if (!coverStaged.value) return ''
    // 不可编辑时 flushPending 不会运行，不能显示「正在同步」的承诺。
    if (!options.editable.value) {
      return cloudEnabled() ? COVER_LOCKED_STAGED_NOTICE : COVER_STAGED_NOTICE
    }
    if (coverManualSync.value) return COVER_MANUAL_SYNC_NOTICE
    return coverStagedNotice(cloudEnabled())
  })

  function isCurrent(mySeq: number, targetId: string): boolean {
    return mySeq === seq && options.detail.value?.id === targetId
  }

  function syncFromDetail(res: RouteDraftDetail): void {
    const state = readDraftCover(res, res.id, deps)
    cover.value = state.cover
    coverStaged.value = state.staged
    coverManualSync.value =
      state.staged && readStashedCoverEntry(res.id, storage())?.source === 'manual'
    coverError.value = ''
  }

  function clear(): void {
    seq += 1
    cover.value = null
    coverStaged.value = false
    coverSaving.value = false
    coverBusy.value = false
    coverError.value = ''
    coverManualSync.value = false
  }

  function setBusy(value: boolean): void {
    coverBusy.value = value
  }

  async function refreshBaseline(targetId: string): Promise<RouteDraftDetail | null> {
    const fetchLatest = options.fetchLatest ?? fetchDraftDetail
    try {
      const latest = await fetchLatest(targetId)
      const current = options.detail.value
      if (!current || current.id !== targetId) return null
      options.detail.value = mergeDraftBaseline(current, latest)
      return latest
    } catch {
      return null
    }
  }

  async function changeCover(next: CoverRef | null): Promise<void> {
    const current = options.detail.value
    if (!current || !options.editable.value || coverSaving.value) return
    if (options.isOtherSaving?.()) return

    const previous = cover.value
    const previousStaged = coverStaged.value
    const previousManualSync = coverManualSync.value
    const targetId = current.id
    const mySeq = ++seq
    coverSaving.value = true
    coverError.value = ''
    // 先乐观回显，让「设为封面 / 移除封面」立即有反馈；失败再回滚。
    cover.value = next
    coverStaged.value = false
    coverManualSync.value = false
    try {
      const result = await persistDraftCover(targetId, current.lock_version, next, deps)
      if (!isCurrent(mySeq, targetId)) return
      const currentDetail = options.detail.value
      if (!currentDetail) return
      cover.value = result.cover
      coverStaged.value = result.staged
      coverManualSync.value = false
      if (result.draft) {
        options.detail.value = {
          ...currentDetail,
          ...result.draft,
          nodes: currentDetail.nodes,
        }
      }
    } catch (error) {
      if (!isCurrent(mySeq, targetId)) return
      cover.value = previous
      coverStaged.value = previousStaged
      coverManualSync.value = previousManualSync
      if (staleCheck(error)) {
        await refreshBaseline(targetId)
        if (!isCurrent(mySeq, targetId)) return
        coverError.value = COVER_CONFLICT_NOTICE
      } else {
        coverError.value = formatError(error)
      }
    } finally {
      if (mySeq === seq) coverSaving.value = false
    }
  }

  async function flushPending(): Promise<void> {
    if (!cloudEnabled()) return
    const current = options.detail.value
    if (!current || !options.editable.value || coverSaving.value) return
    if (options.isOtherSaving?.()) return
    const entry = readStashedCoverEntry(current.id, storage())
    if (!entry) return
    if (entry.source !== 'legacy') {
      // 已标记 manual：只展示，不自动重放，等待用户显式重试。
      cover.value = entry.cover
      coverStaged.value = true
      coverManualSync.value = true
      return
    }
    const stashed = entry.cover

    const targetId = current.id
    const mySeq = ++seq
    coverSaving.value = true
    coverError.value = ''
    cover.value = stashed
    coverStaged.value = true
    coverManualSync.value = false
    try {
      const result = await syncPendingCover(
        current,
        targetId,
        current.lock_version,
        deps,
      )
      if (!isCurrent(mySeq, targetId)) return
      const currentDetail = options.detail.value
      if (!currentDetail) return
      cover.value = result.cover
      coverStaged.value = result.staged
      coverManualSync.value = false
      if (result.draft) {
        options.detail.value = {
          ...currentDetail,
          ...result.draft,
          nodes: currentDetail.nodes,
        }
      }
    } catch (error) {
      if (!isCurrent(mySeq, targetId)) return
      cover.value = stashed
      coverStaged.value = true
      // syncPendingCover 已把暂存降级为 manual；刷新不会再自动覆盖服务端。
      coverManualSync.value = true
      if (staleCheck(error)) {
        await refreshBaseline(targetId)
        if (!isCurrent(mySeq, targetId)) return
        coverError.value = COVER_CONFLICT_NOTICE
      } else {
        coverError.value = formatError(error)
      }
    } finally {
      if (mySeq === seq) coverSaving.value = false
    }
  }

  /** 用户显式点击「重试同步」时才重放 manual 暂存；失败继续保持 manual。 */
  async function retryPendingSync(): Promise<void> {
    if (!cloudEnabled()) return
    const current = options.detail.value
    if (!current || !options.editable.value || coverSaving.value) return
    if (options.isOtherSaving?.()) return
    const entry = readStashedCoverEntry(current.id, storage())
    if (!entry) return

    const targetId = current.id
    const mySeq = ++seq
    coverSaving.value = true
    coverError.value = ''
    cover.value = entry.cover
    coverStaged.value = true
    coverManualSync.value = true
    try {
      const result = await syncPendingCover(
        current,
        targetId,
        current.lock_version,
        deps,
      )
      if (!isCurrent(mySeq, targetId)) return
      const currentDetail = options.detail.value
      if (!currentDetail) return
      cover.value = result.cover
      coverStaged.value = result.staged
      coverManualSync.value = false
      if (result.draft) {
        options.detail.value = {
          ...currentDetail,
          ...result.draft,
          nodes: currentDetail.nodes,
        }
      }
    } catch (error) {
      if (!isCurrent(mySeq, targetId)) return
      cover.value = entry.cover
      coverStaged.value = true
      coverManualSync.value = true
      if (staleCheck(error)) {
        await refreshBaseline(targetId)
        if (!isCurrent(mySeq, targetId)) return
        coverError.value = COVER_CONFLICT_NOTICE
      } else {
        coverError.value = formatError(error)
      }
    } finally {
      if (mySeq === seq) coverSaving.value = false
    }
  }

  return {
    cover,
    coverStaged,
    coverSaving,
    coverBusy,
    coverError,
    coverManualSync,
    coverNotice,
    syncFromDetail,
    clear,
    changeCover,
    flushPending,
    retryPendingSync,
    setBusy,
  }
}
