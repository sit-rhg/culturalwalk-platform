/**
 * 创作页封面绑定：Mock 模式（以及 B-05 合入后的真实模式）走云端 patchDraft；
 * 当前 main 2.1.6 的 RouteDraftPatch 还没有 cover_asset_id，真实模式只能先暂存到本地。
 * 暂存键固定为 cw_draft_cover:<draftId>，不得直接读写 localStorage（一律走 shared/storage）。
 */
import { patchDraft } from '@/api/endpoints'
import type { Schemas } from '@/api/types'
import { USE_MOCK } from '@/shared/api'
import { readItem, removeItem, writeItem } from '@/shared/storage'
import type { UploadedMedia } from '@/modules/media-upload/media-client'

export type CoverRef = UploadedMedia

export const COVER_STORAGE_PREFIX = 'cw_draft_cover:'
export const COVER_STAGED_NOTICE =
  '封面已安全上传并暂存本地，待后端封面字段合入后随草稿云端同步'
export const COVER_CONFLICT_NOTICE =
  '草稿已在别处更新，已自动刷新为最新版本，请核对后重试'

/**
 * B-05 单点开关（PR #277）：契约里的 RouteDraftPatch 目前不含 cover_asset_id，
 * 真实 PATCH 带它会 422。B-05 合入后把这里改为 true（并删掉 persistDraftCover 里的类型断言），
 * 真实模式就会一处切换为 patchDraft({ cover_asset_id })。
 */
export const COVER_B05_READY = false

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

export function coverStorageKey(draftId: string): string {
  return `${COVER_STORAGE_PREFIX}${draftId}`
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

export function readStashedCover(
  draftId: string,
  storage: CoverStorage = defaultStorage,
): CoverRef | null {
  const raw = storage.read(coverStorageKey(draftId))
  if (!raw) return null
  try {
    const parsed: unknown = JSON.parse(raw)
    if (!isRecord(parsed)) return null
    const assetId = typeof parsed.asset_id === 'string' ? parsed.asset_id : ''
    const url = typeof parsed.url === 'string' ? parsed.url : ''
    return assetId && url ? { assetId, url } : null
  } catch {
    return null
  }
}

export function writeStashedCover(
  draftId: string,
  cover: CoverRef | null,
  storage: CoverStorage = defaultStorage,
): void {
  const key = coverStorageKey(draftId)
  if (!cover) {
    storage.remove(key)
    return
  }
  storage.write(key, JSON.stringify({ asset_id: cover.assetId, url: cover.url }))
}

/** 运行时草稿（mock 或未来 B-05 后端）里的封面字段；类型尚未生成，按 unknown 窄化。 */
function coverFromDraft(draft: unknown): CoverRef | null {
  if (!isRecord(draft)) return null
  const assetId = typeof draft.cover_asset_id === 'string' ? draft.cover_asset_id : ''
  const url = typeof draft.cover_url === 'string' ? draft.cover_url : ''
  return assetId && url ? { assetId, url } : null
}

export interface DraftCoverState {
  cover: CoverRef | null
  /** 是否处于真实模式的本地暂存态（需要展示提示条）。 */
  staged: boolean
}

export function readDraftCover(
  draft: unknown,
  draftId: string,
  deps: CoverDeps = {},
): DraftCoverState {
  const cloudEnabled = deps.cloudEnabled ?? isCoverCloudEnabled()
  if (cloudEnabled) {
    return { cover: coverFromDraft(draft), staged: false }
  }
  const cover = readStashedCover(draftId, deps.storage ?? defaultStorage)
  return { cover, staged: cover !== null }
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
  if (!cloudEnabled) {
    // 移除封面只是解除绑定，不调用 DELETE /media/{id}。
    writeStashedCover(draftId, cover, deps.storage ?? defaultStorage)
    return { cover, staged: cover !== null }
  }

  const patch = deps.patch ?? patchDraft
  // 单点切换：cover_asset_id 不在当前生成的 RouteDraftPatch 里，故此处断言；
  // B-05 合入、生成物更新后应直接写 { cover_asset_id: cover?.assetId ?? null }。
  const payload = {
    cover_asset_id: cover?.assetId ?? null,
  } as unknown as Schemas['RouteDraftPatch']
  const draft = await patch(draftId, payload, lockVersion)
  const echoed = coverFromDraft(draft)
  if (echoed) return { cover: echoed, staged: false, draft }
  // 后端只回 cover_asset_id 或尚未回显 cover_url 时，继续用刚上传的预览地址。
  return { cover, staged: false, draft }
}
