import { expect, type Locator, type Page, type Request, type Route } from '@playwright/test'

import type { Schemas } from '../src/api/types'

export type DraftDetail = Schemas['RouteDraftDetail']
export type DraftNode = NonNullable<DraftDetail['nodes']>[number]
export type MediaAsset = Schemas['MediaAsset']
export type ScanState = NonNullable<MediaAsset['scan_state']>

type DraftNodes = NonNullable<DraftDetail['nodes']>

export interface ApiCall {
  method: string
  path: string
  ifMatch: string | null
  idempotencyKey: string | null
  body: unknown
}

export interface FakeAuthoringApiOptions {
  detail: DraftDetail
  initialMedia?: readonly MediaAsset[]
  conflictOnFirstSave?: boolean
  scanOutcomeByFilename?: Record<string, 'clean' | 'rejected'>
  onDeleteMedia?: () => void
}

export interface FakeAuthoringApi {
  readonly draftId: string
  readonly calls: ApiCall[]
  attach(page: Page): Promise<void>
  draftSnapshot(): DraftDetail
  mediaIndex(): readonly string[]
  releaseUpload(mediaId: string): void
  releaseScan(mediaId: string): void
  heldScanResponses(mediaId: string): number
}

export const TEST_DRAFT_ID = 'd0a00600-0000-4000-8000-000000000006'
const TEST_EXPIRES_AT = '2099-01-01T00:00:00Z'

function twoDigits(value: number): string {
  return String(value).padStart(2, '0')
}

export function initialMediaId(index: number): string {
  const suffix = twoDigits(index)
  return `a1b0${suffix}00-0000-4000-8000-0000000000${suffix}`
}

export function uploadedMediaId(index: number): string {
  const suffix = twoDigits(index)
  return `b1c0${suffix}00-0000-4000-8000-0000000000${suffix}`
}

export function nodeMediaAlt(mediaId: string): string {
  return `节点实拍图 #${mediaId.slice(0, 6)}`
}
const TEST_IMAGE_SVG =
  '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="9"><rect width="16" height="9" fill="#2563eb"/></svg>'
// 仅用于浏览器预览与断言的内联图，不是对象存储签名 URL 的模拟。
export const TEST_IMAGE_URL = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(TEST_IMAGE_SVG)}`

const PNG_BYTES = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9Z0eUAAAAASUVORK5CYII=',
  'base64',
)

export function validPng(name = 'photo.png') {
  return { name, mimeType: 'image/png', buffer: PNG_BYTES }
}

export function oversizedPng(name = 'too-large.png') {
  return { name, mimeType: 'image/png', buffer: Buffer.alloc(10 * 1024 * 1024 + 1) }
}

export function invalidMimeFile(name = 'anim.gif') {
  return { name, mimeType: 'image/gif', buffer: Buffer.from('GIF89a') }
}

export function cleanMedia(id: string): MediaAsset {
  return {
    id,
    zone: 'clean',
    scan_state: 'clean',
    url: TEST_IMAGE_URL,
    width: 16,
    height: 9,
  }
}

export function nodeFixture(overrides: Partial<DraftNode> = {}): DraftNode {
  return {
    position: 0,
    place: {
      id: '11111111-1111-4111-8111-111111111111',
      name: '骑楼老街',
      district: '龙华区',
      lat: 20.044,
      lon: 110.341,
      summary: 'U-06 测试地点',
      culture_tags: [],
      status: 'verified',
      crs: 'OGC:CRS84',
    },
    place_missing: false,
    stay_minutes: 90,
    transport: 'walk',
    note: '',
    price_min: 0,
    price_max: 0,
    media_asset_ids: [],
    source_ids: [],
    ...overrides,
  }
}

export function detailFixture(overrides: Partial<DraftDetail> = {}): DraftDetail {
  return {
    id: TEST_DRAFT_ID,
    title: 'U-06 媒体上传测试路线',
    summary: '',
    theme_tags: [],
    duration_minutes: 120,
    audience: [],
    state: 'EDITING',
    lock_version: 1,
    updated_at: '2026-01-01T00:00:00Z',
    cover_asset_id: null,
    cover_url: null,
    nodes: [nodeFixture()],
    cost: { min_total: 0, max_total: 0, currency: 'CNY', unknown_count: 0 },
    ...overrides,
  }
}

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

function parseRequestBody(request: Request): unknown {
  const raw = request.postData()
  if (!raw) return undefined
  try {
    return JSON.parse(raw) as unknown
  } catch {
    return raw
  }
}

function assetForState(id: string, state: ScanState, url: string): MediaAsset {
  if (state === 'clean') {
    return { id, zone: 'clean', scan_state: 'clean', url, width: 16, height: 9 }
  }
  return { id, zone: 'quarantine', scan_state: state, url: null, width: null, height: null }
}

function fulfillJson(route: Route, status: number, payload: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: 'application/json',
    body: JSON.stringify(payload),
  })
}

function errorEnvelope(code: string, message: string, details?: unknown[]) {
  return { error: { code, message, request_id: 'req-fake-authoring', details: details ?? [] } }
}

export function createFakeAuthoringApi(options: FakeAuthoringApiOptions): FakeAuthoringApi {
  const draft = clone(options.detail)
  const draftId = draft.id
  const calls: ApiCall[] = []
  const fixedMedia = new Map<string, MediaAsset>()
  for (const asset of options.initialMedia ?? []) {
    if (asset.id) fixedMedia.set(asset.id, clone(asset))
  }

  let nodes: DraftNodes = clone(draft.nodes ?? [])
  let lockVersion = draft.lock_version
  let conflictInjected = false
  let mediaSequence = 0
  const releasedUploads = new Set<string>()
  const heldScanResponseCounts = new Map<string, number>()

  interface CreatedMedia {
    id: string
    url: string
    outcome: 'clean' | 'rejected'
    uploadGate: Promise<void>
    releaseUploadGate: () => void
    uploaded: boolean
    scanReleased: boolean
    completed: boolean
  }

  const createdMedia = new Map<string, CreatedMedia>()

  function draftSnapshot(): DraftDetail {
    return { ...clone(draft), lock_version: lockVersion, nodes: clone(nodes) }
  }

  function draftOut(): Schemas['RouteDraft'] {
    const snapshot = draftSnapshot()
    return {
      id: snapshot.id,
      route_id: snapshot.route_id,
      title: snapshot.title,
      summary: snapshot.summary,
      cover_asset_id: snapshot.cover_asset_id,
      cover_url: snapshot.cover_url,
      theme_tags: snapshot.theme_tags,
      duration_minutes: snapshot.duration_minutes,
      audience: snapshot.audience,
      state: snapshot.state,
      lock_version: snapshot.lock_version,
      base_version_id: snapshot.base_version_id,
      updated_at: snapshot.updated_at,
    }
  }

  async function handleDraftPatch(
    route: Route,
    body: unknown,
    ifMatch: string | null,
  ): Promise<void> {
    if (draft.state !== 'EDITING') {
      await fulfillJson(
        route,
        409,
        errorEnvelope('DRAFT_NOT_EDITABLE', '草稿已提交或已归档，不能再修改；需要改请新建草稿'),
      )
      return
    }
    if (!ifMatch) {
      await fulfillJson(
        route,
        422,
        errorEnvelope('VALIDATION_FAILED', '参数校验未通过：If-Match（缺少必填字段）', [
          { field: 'If-Match', reason: '缺少必填字段' },
        ]),
      )
      return
    }
    if (!/^\d+$/.test(ifMatch)) {
      await fulfillJson(
        route,
        422,
        errorEnvelope('VALIDATION_FAILED', '参数校验未通过：If-Match（不是有效的整数）', [
          { field: 'If-Match', reason: '不是有效的整数' },
        ]),
      )
      return
    }
    if (Number(ifMatch) !== lockVersion) {
      await fulfillJson(
        route,
        412,
        errorEnvelope('STALE_DRAFT_VERSION', '草稿已被其他窗口修改，请刷新后再改', [
          { field: 'If-Match', reason: 'lock_version 已变化' },
        ]),
      )
      return
    }
    if (!isRecord(body)) {
      await fulfillJson(route, 422, errorEnvelope('VALIDATION_FAILED', 'PATCH 请求体格式错误'))
      return
    }
    const allowedKeys = new Set([
      'title',
      'summary',
      'cover_asset_id',
      'theme_tags',
      'duration_minutes',
      'audience',
    ])
    if (Object.keys(body).some((key) => !allowedKeys.has(key))) {
      await fulfillJson(
        route,
        422,
        errorEnvelope('VALIDATION_FAILED', 'PATCH 请求包含未知字段'),
      )
      return
    }

    const patch: {
      title?: string
      summary?: string | null
      theme_tags?: string[]
      duration_minutes?: number | null
      audience?: DraftDetail['audience']
    } = {}
    if ('title' in body) {
      if (typeof body.title !== 'string' || !body.title.trim()) {
        await fulfillJson(route, 422, errorEnvelope('VALIDATION_FAILED', '标题不能为空'))
        return
      }
      patch.title = body.title.trim()
    }
    if ('summary' in body) {
      if (body.summary !== null && typeof body.summary !== 'string') {
        await fulfillJson(route, 422, errorEnvelope('VALIDATION_FAILED', 'summary 格式错误'))
        return
      }
      patch.summary = body.summary as string | null
    }
    if ('theme_tags' in body) {
      if (
        !Array.isArray(body.theme_tags) ||
        !body.theme_tags.every((tag) => typeof tag === 'string')
      ) {
        await fulfillJson(route, 422, errorEnvelope('VALIDATION_FAILED', 'theme_tags 格式错误'))
        return
      }
      patch.theme_tags = body.theme_tags as string[]
    }
    if ('duration_minutes' in body) {
      const duration = body.duration_minutes
      if (
        duration !== null &&
        (typeof duration !== 'number' ||
          !Number.isInteger(duration) ||
          duration < 0 ||
          duration > 1440)
      ) {
        await fulfillJson(
          route,
          422,
          errorEnvelope('VALIDATION_FAILED', 'duration_minutes 格式错误'),
        )
        return
      }
      patch.duration_minutes = duration as number | null
    }
    if ('audience' in body) {
      if (
        !Array.isArray(body.audience) ||
        !body.audience.every((member) => typeof member === 'string')
      ) {
        await fulfillJson(route, 422, errorEnvelope('VALIDATION_FAILED', 'audience 格式错误'))
        return
      }
      patch.audience = body.audience as DraftDetail['audience']
    }

    let hasCoverUpdate = false
    let nextCover: string | null = null
    if ('cover_asset_id' in body) {
      const coverId = body.cover_asset_id
      if (coverId !== null && typeof coverId !== 'string') {
        await fulfillJson(
          route,
          422,
          errorEnvelope('VALIDATION_FAILED', 'cover_asset_id 必须是媒体 UUID 或 null'),
        )
        return
      }
      if (coverId !== null && !isKnownClean(coverId)) {
        await fulfillJson(
          route,
          422,
          errorEnvelope('VALIDATION_FAILED', '封面引用的媒体不可用', [
            {
              field: 'cover_asset_id',
              reason: '媒体不存在、尚未通过扫描，或无权引用',
            },
          ]),
        )
        return
      }
      hasCoverUpdate = true
      nextCover = coverId
    }

    if (patch.title !== undefined) draft.title = patch.title
    if ('summary' in patch) draft.summary = patch.summary ?? null
    if (patch.theme_tags !== undefined) draft.theme_tags = patch.theme_tags
    if ('duration_minutes' in patch) draft.duration_minutes = patch.duration_minutes ?? null
    if (patch.audience !== undefined) draft.audience = patch.audience
    if (hasCoverUpdate) {
      draft.cover_asset_id = nextCover
      draft.cover_url = nextCover === null ? null : (mediaAssetFor(nextCover)?.url ?? null)
    }
    lockVersion += 1
    draft.updated_at = new Date().toISOString()
    await fulfillJson(route, 200, draftOut())
  }

  function responseNode(input: unknown, index: number, previous: DraftNodes): DraftNode {
    if (!isRecord(input)) return previous[index] ?? nodeFixture()
    const placeId = typeof input.place_id === 'string' ? input.place_id : ''
    const matched = previous.find((node) => node.place?.id === placeId)
    const place = matched?.place ?? null
    return {
      position: index,
      place,
      place_missing: !place,
      stay_minutes:
        typeof input.stay_minutes === 'number'
          ? input.stay_minutes
          : (matched?.stay_minutes ?? 60),
      transport:
        typeof input.transport === 'string'
          ? (input.transport as DraftNode['transport'])
          : (matched?.transport ?? 'walk'),
      note: typeof input.note === 'string' ? input.note : (matched?.note ?? ''),
      price_min: typeof input.price_min === 'number' ? input.price_min : null,
      price_max: typeof input.price_max === 'number' ? input.price_max : null,
      source_ids: Array.isArray(input.source_ids)
        ? input.source_ids.filter((value): value is string => typeof value === 'string')
        : [],
      media_asset_ids: Array.isArray(input.media_asset_ids)
        ? input.media_asset_ids.filter((value): value is string => typeof value === 'string')
        : [],
    }
  }

  function nextMediaId(): string {
    mediaSequence += 1
    return uploadedMediaId(mediaSequence)
  }

  function isKnownClean(mediaId: string): boolean {
    const fixed = fixedMedia.get(mediaId)
    if (fixed) return fixed.zone === 'clean' && fixed.scan_state === 'clean'
    const created = createdMedia.get(mediaId)
    return Boolean(created?.completed && created.scanReleased && created.outcome === 'clean')
  }

  function mediaAssetFor(id: string): MediaAsset | null {
    const fixed = fixedMedia.get(id)
    if (fixed) return clone(fixed)
    const created = createdMedia.get(id)
    if (!created || !created.completed) return null
    const state = created.scanReleased ? created.outcome : 'scanning'
    return assetForState(created.id, state, created.url)
  }

  async function handle(route: Route, request: Request): Promise<void> {
    const url = new URL(request.url())
    const rawPath = url.pathname.replace(/^\/api\/v1/, '')
    const path = rawPath.length > 1 ? rawPath.replace(/\/+$/, '') : rawPath || '/'
    const method = request.method().toUpperCase()
    const headers = request.headers()
    const ifMatch = headers['if-match'] ?? null
    const rawIdempotencyKey = headers['idempotency-key']
    const idempotencyKey = rawIdempotencyKey?.trim() ?? ''
    const body = parseRequestBody(request)
    calls.push({ method, path, ifMatch, idempotencyKey: idempotencyKey || null, body })

    const uploadMatch = /^\/e2e-uploads\/([^/]+)$/.exec(path)
    if (uploadMatch) {
      if (method !== 'POST') {
        await fulfillJson(route, 405, errorEnvelope('METHOD_NOT_ALLOWED', '预签名上传仅支持 POST'))
        return
      }
      const created = createdMedia.get(uploadMatch[1])
      if (!created) {
        await fulfillJson(route, 404, errorEnvelope('NOT_FOUND', '上传意图不存在'))
        return
      }
      await created.uploadGate
      created.uploaded = true
      await route.fulfill({ status: 204 })
      return
    }

    if (!headers['authorization']?.startsWith('Bearer ')) {
      await fulfillJson(route, 401, errorEnvelope('UNAUTHORIZED', '缺少 Bearer Authorization'))
      return
    }
    if (method !== 'GET') {
      if (rawIdempotencyKey === undefined) {
        await fulfillJson(
          route,
          422,
          errorEnvelope('VALIDATION_FAILED', '参数校验未通过：Idempotency-Key（缺少必填字段）', [
            { field: 'Idempotency-Key', reason: '缺少必填字段' },
          ]),
        )
        return
      }
      if (idempotencyKey.length < 8 || idempotencyKey.length > 64) {
        await fulfillJson(
          route,
          422,
          errorEnvelope('VALIDATION_FAILED', 'Idempotency-Key 长度必须是 8-64 个字符', [
            { field: 'Idempotency-Key', reason: '长度必须是 8-64' },
          ]),
        )
        return
      }
    }

    if (path === '/route-drafts') {
      if (method !== 'GET') {
        await fulfillJson(route, 405, errorEnvelope('METHOD_NOT_ALLOWED', '仅支持 GET'))
        return
      }
      await fulfillJson(route, 200, { items: [draftSnapshot()], next_cursor: null })
      return
    }

    if (path === `/route-drafts/${draftId}`) {
      if (method === 'GET') {
        await fulfillJson(route, 200, draftSnapshot())
        return
      }
      if (method === 'PATCH') {
        await handleDraftPatch(route, body, ifMatch)
        return
      }
      await fulfillJson(route, 405, errorEnvelope('METHOD_NOT_ALLOWED', '仅支持 GET/PATCH'))
      return
    }

    if (path === `/route-drafts/${draftId}/nodes`) {
      if (method !== 'PUT') {
        await fulfillJson(route, 405, errorEnvelope('METHOD_NOT_ALLOWED', '仅支持 PUT'))
        return
      }
      if (options.conflictOnFirstSave && !conflictInjected) {
        conflictInjected = true
        lockVersion += 1
      }
      if (!ifMatch) {
        await fulfillJson(route, 422, errorEnvelope('VALIDATION_FAILED', '缺少 If-Match'))
        return
      }
      if (ifMatch !== String(lockVersion)) {
        await fulfillJson(
          route,
          412,
          errorEnvelope('STALE_DRAFT_VERSION', '草稿版本已过期，请刷新后重试'),
        )
        return
      }
      const nextNodes = isRecord(body) && Array.isArray(body.nodes) ? body.nodes : null
      if (!nextNodes) {
        await fulfillJson(route, 422, errorEnvelope('VALIDATION_FAILED', 'nodes 格式错误'))
        return
      }
      for (const input of nextNodes) {
        if (!isRecord(input) || !Array.isArray(input.media_asset_ids)) continue
        const unknown = input.media_asset_ids.find(
          (id) => typeof id === 'string' && !isKnownClean(id),
        )
        if (typeof unknown === 'string') {
          await fulfillJson(
            route,
            422,
            errorEnvelope('E2E_MEDIA_NOT_CLEAN', `媒体未通过扫描或不属于当前模拟数据：${unknown}`),
          )
          return
        }
      }
      nodes = nextNodes.map((input, index) => responseNode(input, index, nodes))
      lockVersion += 1
      await fulfillJson(route, 200, draftSnapshot())
      return
    }

    if (path === '/media/intent') {
      if (method !== 'POST') {
        await fulfillJson(route, 405, errorEnvelope('METHOD_NOT_ALLOWED', '仅支持 POST'))
        return
      }
      const intent = isRecord(body) ? body : null
      const filename = intent && typeof intent.filename === 'string' ? intent.filename : ''
      const mime = intent && typeof intent.mime === 'string' ? intent.mime : ''
      const size = intent && typeof intent.size === 'number' ? intent.size : NaN
      if (
        !filename ||
        !['image/jpeg', 'image/png', 'image/webp'].includes(mime) ||
        !Number.isInteger(size) ||
        size <= 0 ||
        size > 10 * 1024 * 1024
      ) {
        await fulfillJson(
          route,
          422,
          errorEnvelope('VALIDATION_FAILED', '上传意图 filename/mime/size 不合法'),
        )
        return
      }
      const assetId = nextMediaId()
      let releaseUploadGate!: () => void
      const uploadGate = new Promise<void>((resolve) => {
        releaseUploadGate = resolve
      })
      if (releasedUploads.has(assetId)) releaseUploadGate()
      const outcome = options.scanOutcomeByFilename?.[filename] ?? 'clean'
      createdMedia.set(assetId, {
        id: assetId,
        url: TEST_IMAGE_URL,
        outcome,
        uploadGate,
        releaseUploadGate,
        uploaded: false,
        scanReleased: false,
        completed: false,
      })
      await fulfillJson(route, 201, {
        asset_id: assetId,
        upload_url: `${url.origin}/api/v1/e2e-uploads/${assetId}`,
        fields: {},
        expires_at: TEST_EXPIRES_AT,
      })
      return
    }

    const completeMatch = /^\/media\/([^/]+)\/complete$/.exec(path)
    if (completeMatch) {
      if (method !== 'POST') {
        await fulfillJson(route, 405, errorEnvelope('METHOD_NOT_ALLOWED', '仅支持 POST'))
        return
      }
      const assetId = completeMatch[1]
      const created = createdMedia.get(assetId)
      if (!created) {
        await fulfillJson(route, 409, errorEnvelope('E2E_INTENT_MISSING', 'complete 前必须先创建上传意图'))
        return
      }
      if (!created.uploaded) {
        await fulfillJson(route, 409, errorEnvelope('E2E_UPLOAD_MISSING', 'complete 前必须先上传文件'))
        return
      }
      created.completed = true
      await fulfillJson(route, 202, assetForState(assetId, 'scanning', created.url))
      return
    }

    const mediaMatch = /^\/media\/([^/]+)$/.exec(path)
    if (mediaMatch) {
      const assetId = mediaMatch[1]
      if (method === 'DELETE') {
        options.onDeleteMedia?.()
        await route.fulfill({ status: 204 })
        return
      }
      if (method === 'GET') {
        const asset = mediaAssetFor(assetId)
        if (!asset) {
          await fulfillJson(route, 404, errorEnvelope('NOT_FOUND', '媒体不存在'))
          return
        }
        const created = createdMedia.get(assetId)
        if (created && !created.scanReleased) {
          heldScanResponseCounts.set(
            assetId,
            (heldScanResponseCounts.get(assetId) ?? 0) + 1,
          )
        }
        await fulfillJson(route, 200, asset)
        return
      }
      await fulfillJson(route, 405, errorEnvelope('METHOD_NOT_ALLOWED', '仅支持 GET/DELETE'))
      return
    }

    await fulfillJson(route, 404, errorEnvelope('NOT_FOUND', `未模拟的接口：${method} ${path}`))
  }

  return {
    draftId,
    calls,
    async attach(page: Page): Promise<void> {
      await page.route('**/api/v1/**', async (route) => {
        try {
          await handle(route, route.request())
        } catch (error) {
          await route.fulfill({
            status: 500,
            contentType: 'application/json',
            body: JSON.stringify(
              errorEnvelope(
                'E2E_FAKE_API_ERROR',
                error instanceof Error ? error.message : String(error),
              ),
            ),
          })
        }
      })
    },
    draftSnapshot,
    mediaIndex(): readonly string[] {
      return [...fixedMedia.keys(), ...createdMedia.keys()]
    },
    releaseUpload(mediaId: string): void {
      releasedUploads.add(mediaId)
      createdMedia.get(mediaId)?.releaseUploadGate()
    },
    releaseScan(mediaId: string): void {
      const created = createdMedia.get(mediaId)
      if (!created) throw new Error(`尚未创建媒体上传意图：${mediaId}`)
      created.scanReleased = true
    },
    heldScanResponses(mediaId: string): number {
      return heldScanResponseCounts.get(mediaId) ?? 0
    },
  }
}

export async function waitForHeldScan(api: FakeAuthoringApi, mediaId: string): Promise<void> {
  await expect.poll(() => api.heldScanResponses(mediaId)).toBeGreaterThan(0)
}

export async function openAuthoringDraft(page: Page, api: FakeAuthoringApi): Promise<void> {
  await page.addInitScript(() => {
    window.localStorage.setItem(
      'cw_user',
      JSON.stringify({
        id: '00000000-0000-4000-8000-000000000006',
        username: 'u06-author',
        role: 'user',
      }),
    )
    window.localStorage.setItem('cw_token', 'u06-access-token')
    window.localStorage.setItem('cw_refresh_token', 'u06-refresh-token')
  })
  await api.attach(page)
  await page.goto('/authoring/' + api.draftId)
  await expect(page.getByRole('heading', { name: '创作路线' })).toBeVisible()
}

export async function pickFile(
  page: Page,
  trigger: Locator,
  file: ReturnType<typeof validPng> | ReturnType<typeof oversizedPng> | ReturnType<typeof invalidMimeFile>,
): Promise<void> {
  const [chooser] = await Promise.all([page.waitForEvent('filechooser'), trigger.click()])
  await chooser.setFiles(file)
}

export function mediaCalls(api: FakeAuthoringApi): ApiCall[] {
  return api.calls.filter((call) => call.path.startsWith('/media/'))
}

export function expectNoMediaMutations(api: FakeAuthoringApi): void {
  expect(
    api.calls.filter(
      (call) =>
        (call.method === 'PATCH' || call.method === 'DELETE') &&
        call.path.startsWith('/media/'),
    ),
  ).toHaveLength(0)
}

export function expectDraftWriteCalls(api: FakeAuthoringApi, expectedPatches: number): void {
  const patches = api.calls.filter((call) => call.method === 'PATCH')
  expect(patches).toHaveLength(expectedPatches)
  for (const call of patches) {
    expect(call.path).toBe(`/route-drafts/${api.draftId}`)
  }
  expect(api.calls.filter((call) => call.method === 'DELETE')).toHaveLength(0)
}

export async function expectCoverStashCleared(page: Page, draftId: string): Promise<void> {
  await expect
    .poll(() =>
      page.evaluate((key) => window.localStorage.getItem(key), `cw_draft_cover:${draftId}`),
    )
    .toBeNull()
}
