/**
 * Mock 媒体上传链路：/media/intent → 客户端模拟 /media/upload → /media/{id}/complete → 轮询扫描。
 *
 * 扫描状态在内存里，草稿封面绑定落在 shared/storage：刷新页面后内存态会重置，
 * 但 mock 草稿仍要能回显 cover_asset_id / cover_url，演示与回显才连得上。
 */
import type { Schemas } from '@/api/types'
import { readItem, removeItem, writeItem } from '@/shared/storage'
import { safeUuid } from '@/shared/uuid'

export const MOCK_MEDIA_MAX_BYTES = 10 * 1024 * 1024
export const MOCK_MEDIA_POLLS_TO_CLEAN = 2

const MOCK_MEDIA_TTL_MS = 15 * 60 * 1000
export const MOCK_COVERS_KEY = 'cw_mock_draft_covers'

export const MOCK_MEDIA_MIME_TYPES = ['image/jpeg', 'image/png', 'image/webp'] as const
export type MockMediaMime = (typeof MOCK_MEDIA_MIME_TYPES)[number]

export interface MockMediaIntentInput {
  filename: string
  mime: string
  size: number
}

export interface MockDraftCover {
  cover_asset_id: string
  cover_url: string
}

interface MockMediaRecord {
  id: string
  ownerId: string | null
  filename: string
  mime: MockMediaMime
  size: number
  zone: 'quarantine' | 'clean'
  scanState: 'pending' | 'scanning' | 'clean' | 'rejected'
  polls: number
  url: string | null
  width: number | null
  height: number | null
  createdAt: number
}

export class MockMediaError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message)
    this.name = 'MockMediaError'
  }
}

const assets = new Map<string, MockMediaRecord>()

function snapshot(asset: MockMediaRecord): Schemas['MediaAsset'] {
  return {
    id: asset.id,
    zone: asset.zone,
    scan_state: asset.scanState,
    url: asset.url,
    width: asset.width,
    height: asset.height,
  }
}

function resolveMime(value: string): MockMediaMime | null {
  return (MOCK_MEDIA_MIME_TYPES as readonly string[]).includes(value)
    ? (value as MockMediaMime)
    : null
}

function builtMockCoverUrl(): string {
  const svg =
    '<svg xmlns="http://www.w3.org/2000/svg" width="1600" height="900" viewBox="0 0 1600 900">' +
    '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">' +
    '<stop offset="0" stop-color="#2f5fd0"/><stop offset="0.55" stop-color="#7aa0e8"/>' +
    '<stop offset="1" stop-color="#f3c98b"/></linearGradient></defs>' +
    '<rect width="1600" height="900" fill="url(#g)"/>' +
    '<circle cx="1240" cy="220" r="90" fill="#fff" fill-opacity="0.55"/>' +
    '<path d="M0 720 L360 520 L640 690 L920 480 L1280 700 L1600 560 L1600 900 L0 900 Z" fill="#1f3f8f" fill-opacity="0.45"/>' +
    '<g fill="#fff" font-family="sans-serif">' +
    '<text x="80" y="190" font-size="64" font-weight="700">文化漫步 · 路线封面</text>' +
    '<text x="80" y="270" font-size="32" opacity="0.85">Mock 安全扫描已通过 · 16:9</text>' +
    '</g></svg>'
  return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg)
}

export function createMockMediaIntent(
  input: MockMediaIntentInput,
  ownerId: string | null = null,
): Schemas['MediaIntent'] {
  const filename = input.filename.trim()
  if (!filename || filename.length > 255) {
    throw new MockMediaError(422, 'VALIDATION_FAILED', '文件名不合法')
  }
  const mime = resolveMime(input.mime)
  if (!mime) {
    throw new MockMediaError(422, 'VALIDATION_FAILED', '仅支持 JPEG、PNG、WebP 图片')
  }
  if (!Number.isFinite(input.size) || input.size <= 0) {
    throw new MockMediaError(422, 'VALIDATION_FAILED', '图片文件为空')
  }
  if (input.size > MOCK_MEDIA_MAX_BYTES) {
    throw new MockMediaError(422, 'VALIDATION_FAILED', '图片大小不能超过 10MB')
  }
  const asset: MockMediaRecord = {
    id: safeUuid(),
    ownerId,
    filename,
    mime,
    size: input.size,
    zone: 'quarantine',
    scanState: 'pending',
    polls: 0,
    url: null,
    width: null,
    height: null,
    createdAt: Date.now(),
  }
  assets.set(asset.id, asset)
  return {
    asset_id: asset.id,
    upload_url: `mock://media/upload/${asset.id}`,
    fields: {
      key: `mock/${asset.id}`,
      'Content-Type': asset.mime,
      size: String(asset.size),
    },
    expires_at: new Date(asset.createdAt + MOCK_MEDIA_TTL_MS).toISOString(),
  }
}

export function completeMockMedia(mediaId: string): Schemas['MediaAsset'] {
  const asset = assets.get(mediaId)
  if (!asset) throw new MockMediaError(404, 'MEDIA_NOT_FOUND', '媒体不存在')
  if (asset.scanState === 'pending' || asset.scanState === 'scanning') {
    asset.scanState = 'scanning'
    asset.polls = 0
  }
  return snapshot(asset)
}

export function getMockMediaAsset(mediaId: string): Schemas['MediaAsset'] {
  const asset = assets.get(mediaId)
  if (!asset) throw new MockMediaError(404, 'MEDIA_NOT_FOUND', '媒体不存在')
  if (asset.scanState === 'pending') {
    asset.scanState = 'scanning'
  } else if (asset.scanState === 'scanning') {
    asset.polls += 1
    if (asset.polls >= MOCK_MEDIA_POLLS_TO_CLEAN) {
      asset.scanState = 'clean'
      asset.zone = 'clean'
      asset.url = builtMockCoverUrl()
      asset.width = 1600
      asset.height = 900
    }
  }
  return snapshot(asset)
}

export function getMockMediaSnapshot(mediaId: string): Schemas['MediaAsset'] | null {
  const asset = assets.get(mediaId)
  return asset ? snapshot(asset) : null
}

export function deleteMockMedia(mediaId: string): void {
  if (!assets.has(mediaId)) throw new MockMediaError(404, 'MEDIA_NOT_FOUND', '媒体不存在')
  const referenced = Object.values(readCoverMap()).some(
    (cover) => cover.cover_asset_id === mediaId,
  )
  if (referenced) throw new MockMediaError(409, 'MEDIA_IN_USE', '媒体仍被草稿引用，不能删除')
  assets.delete(mediaId)
}

/* ---------------- mock 草稿封面绑定 ---------------- */

type MockCoverMap = Record<string, MockDraftCover>

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function readCoverMap(): MockCoverMap {
  const raw = readItem(MOCK_COVERS_KEY)
  if (!raw) return {}
  try {
    const parsed: unknown = JSON.parse(raw)
    if (!isRecord(parsed)) return {}
    const map: MockCoverMap = {}
    for (const [draftId, value] of Object.entries(parsed)) {
      if (!isRecord(value)) continue
      const assetId = typeof value.cover_asset_id === 'string' ? value.cover_asset_id : null
      const url = typeof value.cover_url === 'string' ? value.cover_url : null
      if (assetId && url) map[draftId] = { cover_asset_id: assetId, cover_url: url }
    }
    return map
  } catch {
    return {}
  }
}

function writeCoverMap(map: MockCoverMap): void {
  if (Object.keys(map).length === 0) removeItem(MOCK_COVERS_KEY)
  else writeItem(MOCK_COVERS_KEY, JSON.stringify(map))
}

export function readMockDraftCover(draftId: string): MockDraftCover | null {
  return readCoverMap()[draftId] ?? null
}

export function writeMockDraftCover(draftId: string, cover: MockDraftCover | null): void {
  const map = readCoverMap()
  if (cover) map[draftId] = cover
  else delete map[draftId]
  writeCoverMap(map)
}

export type MockDraftWithCover<T extends { id?: string }> = T & {
  cover_asset_id?: string | null
  cover_url?: string | null
}

export function applyMockDraftCover<T extends { id?: string }>(draft: T): MockDraftWithCover<T> {
  if (!draft.id) return draft
  const cover = readMockDraftCover(draft.id)
  if (!cover) return { ...draft, cover_asset_id: null, cover_url: null }
  return { ...draft, ...cover }
}

export function clearMockDraftCovers(): void {
  removeItem(MOCK_COVERS_KEY)
}

/** 仅清掉内存里的媒体扫描态；草稿封面绑定由 clearMockDraftCovers 单独清理。 */
export function resetMockMedia(): void {
  assets.clear()
}
