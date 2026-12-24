import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { MockError, handleMock } from '@/shared/mock/handlers'
import {
  clearMockDraftCovers,
  resetMockMedia,
  writeMockDraftCover,
} from '@/shared/mock/media'
import {
  COVER_STORAGE_PREFIX,
  coverStorageKey,
  persistDraftCover,
  readDraftCover,
  readStashedCover,
  type CoverStorage,
} from '@/pages/authoring/cover'

import {
  MEDIA_MAX_BYTES,
  MEDIA_POLL_INTERVAL_MS,
  MEDIA_POLL_MAX_ATTEMPTS,
  MEDIA_REJECTED_MESSAGE,
  MEDIA_TIMEOUT_MESSAGE,
  MediaUploadAbortedError,
  MediaUploadError,
  pollMediaAsset,
  simulateMockUpload,
  uploadMedia,
  uploadMultipartXhr,
  validateMediaFile,
  type PollMediaOptions,
  type PollMediaResult,
  type UploadMediaOptions,
  type UploadMediaResult,
  type UploadRequest,
} from './media-client'
import { useMediaUpload } from './use-media-upload'

function makeFile(name = 'cover.jpg', type = 'image/jpeg', bytes = 16): File {
  return new File([new ArrayBuffer(bytes)], name, { type })
}

function cleanResult(assetId: string, url = 'https://cdn.test/cover.jpg'): UploadMediaResult {
  return {
    state: 'clean',
    assetId,
    asset: { id: assetId, scan_state: 'clean', url },
    url,
  }
}

function memoryStorage(): CoverStorage & { values: Map<string, string> } {
  const values = new Map<string, string>()
  return {
    values,
    read: (key) => values.get(key) ?? null,
    write: (key, value) => {
      values.set(key, value)
    },
    remove: (key) => {
      values.delete(key)
    },
  }
}

interface Deferred<T> {
  promise: Promise<T>
  resolve: (value: T) => void
  reject: (reason: unknown) => void
}

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

/* ------------------------------------------------------------------ */
/* 文件名/MIME/大小本地校验                                             */
/* ------------------------------------------------------------------ */

describe('validateMediaFile', () => {
  it('只接受 JPEG/PNG/WebP', () => {
    expect(validateMediaFile({ type: 'image/jpeg', size: 10 })).toBeNull()
    expect(validateMediaFile({ type: 'image/png', size: 10 })).toBeNull()
    expect(validateMediaFile({ type: 'image/webp', size: 10 })).toBeNull()
    expect(validateMediaFile({ type: 'image/gif', size: 10 })).toContain('JPEG')
    expect(validateMediaFile({ type: 'image/svg+xml', size: 10 })).toContain('JPEG')
  })

  it('拒绝空文件与超过 10MB 的文件', () => {
    expect(validateMediaFile({ type: 'image/png', size: 0 })).toContain('为空')
    expect(validateMediaFile({ type: 'image/png', size: -1 })).toContain('为空')
    expect(validateMediaFile({ type: 'image/png', size: MEDIA_MAX_BYTES })).toBeNull()
    expect(validateMediaFile({ type: 'image/png', size: MEDIA_MAX_BYTES + 1 })).toContain(
      '10MB',
    )
  })

  it('支持更低的 UI 软限并明示上限', () => {
    expect(validateMediaFile({ type: 'image/png', size: 5 * 1024 * 1024 }, { maxBytes: 5 * 1024 * 1024 })).toBeNull()
    const message = validateMediaFile(
      { type: 'image/png', size: 5 * 1024 * 1024 + 1 },
      { maxBytes: 5 * 1024 * 1024 },
    )
    expect(message).toContain('5MB')
  })
})

/* ------------------------------------------------------------------ */
/* 轮询扫描状态                                                         */
/* ------------------------------------------------------------------ */

describe('pollMediaAsset', () => {
  it('默认每 1000ms 轮询一次、最多 30 次，仍是 scanning 时返回 timeout', async () => {
    const sleep = vi.fn(async (_ms: number, _signal?: AbortSignal) => {})
    const fetchAsset = vi.fn(async () => ({ id: 'a1', scan_state: 'scanning' as const }))
    const result = await pollMediaAsset({ mediaId: 'a1', fetchAsset, sleep })

    expect(result.outcome).toBe('timeout')
    expect(result.attempts).toBe(MEDIA_POLL_MAX_ATTEMPTS)
    expect(fetchAsset).toHaveBeenCalledTimes(MEDIA_POLL_MAX_ATTEMPTS)
    expect(sleep).toHaveBeenCalledTimes(MEDIA_POLL_MAX_ATTEMPTS)
    expect(sleep.mock.calls[0][0]).toBe(MEDIA_POLL_INTERVAL_MS)
    expect(MEDIA_POLL_INTERVAL_MS).toBe(1000)
    expect(MEDIA_POLL_MAX_ATTEMPTS).toBe(30)
  })

  it('scan_state 变为 clean 时提前成功', async () => {
    const seen: string[] = []
    const fetchAsset = vi
      .fn()
      .mockResolvedValueOnce({ id: 'a1', scan_state: 'scanning' })
      .mockResolvedValueOnce({ id: 'a1', scan_state: 'clean', url: 'https://cdn.test/a.jpg' })
    const result = await pollMediaAsset({
      mediaId: 'a1',
      fetchAsset,
      sleep: async () => {},
      onAsset: (asset) => seen.push(String(asset.scan_state)),
    })

    expect(result.outcome).toBe('clean')
    expect(result.attempts).toBe(2)
    expect(result.asset?.url).toBe('https://cdn.test/a.jpg')
    expect(seen).toEqual(['scanning', 'clean'])
  })

  it('scan_state 为 rejected 时立即终止', async () => {
    const fetchAsset = vi.fn(async () => ({ id: 'a1', scan_state: 'rejected' as const }))
    const sleep = vi.fn(async () => {})
    const result = await pollMediaAsset({ mediaId: 'a1', fetchAsset, sleep })

    expect(result.outcome).toBe('rejected')
    expect(result.attempts).toBe(1)
    expect(fetchAsset).toHaveBeenCalledTimes(1)
    expect(sleep).toHaveBeenCalledTimes(1)
  })

  it('AbortSignal 取消后不再请求', async () => {
    const controller = new AbortController()
    controller.abort()
    const fetchAsset = vi.fn(async () => ({ id: 'a1', scan_state: 'clean' as const }))
    await expect(
      pollMediaAsset({ mediaId: 'a1', fetchAsset, signal: controller.signal }),
    ).rejects.toBeInstanceOf(MediaUploadAbortedError)
    expect(fetchAsset).not.toHaveBeenCalled()
  })
})

/* ------------------------------------------------------------------ */
/* 上传编排                                                             */
/* ------------------------------------------------------------------ */

describe('uploadMedia', () => {
  it('不合规文件在本地拦截，不创建 intent', async () => {
    const createIntent = vi.fn()
    await expect(
      uploadMedia({
        file: makeFile('cover.gif', 'image/gif'),
        createIntent,
        sleep: async () => {},
      }),
    ).rejects.toMatchObject({ code: 'INVALID_MEDIA' })
    expect(createIntent).not.toHaveBeenCalled()
  })

  it('完整编排：intent → 直传 → complete → 轮询 clean', async () => {
    const order: string[] = []
    const progress: number[] = []
    const phases: string[] = []
    const assetIds: string[] = []
    const uploaded = vi.fn(async (input: UploadRequest) => {
      order.push('upload')
      expect(input.uploadUrl).toBe('https://upload.test/presigned')
      expect(input.fields).toEqual({ key: 'k1', policy: 'p1', size: '16' })
      input.onProgress?.(40)
      input.onProgress?.(100)
    })
    const createIntent = vi.fn(async () => {
      order.push('intent')
      return {
        asset_id: 'a1',
        upload_url: 'https://upload.test/presigned',
        fields: { key: 'k1', policy: 'p1', size: 16 },
      }
    })
    const complete = vi.fn(async () => {
      order.push('complete')
      return { id: 'a1', scan_state: 'scanning' as const }
    })
    const fetchAsset = vi
      .fn()
      .mockImplementationOnce(async () => {
        order.push('poll-1')
        return { id: 'a1', scan_state: 'scanning' as const }
      })
      .mockImplementationOnce(async () => {
        order.push('poll-2')
        return {
          id: 'a1',
          scan_state: 'clean' as const,
          url: 'https://cdn.test/a1.jpg',
        }
      })
    const sleep = vi.fn(async () => {})

    const result = await uploadMedia({
      file: makeFile('cover.jpg', 'image/jpeg', 16),
      idempotencyKey: 'idem-1',
      createIntent,
      complete,
      fetchAsset,
      upload: uploaded,
      sleep,
      onProgress: (value) => progress.push(value),
      onPhase: (phase) => phases.push(phase),
      onAssetId: (id) => assetIds.push(id),
    })

    expect(createIntent).toHaveBeenCalledWith(
      { filename: 'cover.jpg', mime: 'image/jpeg', size: 16 },
      'idem-1',
    )
    expect(order).toEqual(['intent', 'upload', 'complete', 'poll-1', 'poll-2'])
    expect(sleep).toHaveBeenCalledTimes(2)
    expect(phases).toEqual(['uploading', 'scanning'])
    expect(progress).toEqual([40, 100, 100])
    expect(assetIds).toEqual(['a1'])
    expect(result).toMatchObject({
      state: 'clean',
      assetId: 'a1',
      url: 'https://cdn.test/a1.jpg',
    })
  })

  it('rejected 使用固定中文文案', async () => {
    const result = await uploadMedia({
      file: makeFile(),
      createIntent: async () => ({ asset_id: 'a1', upload_url: 'https://upload.test/x' }),
      upload: async () => {},
      complete: async () => ({ id: 'a1', scan_state: 'scanning' }),
      fetchAsset: async () => ({ id: 'a1', scan_state: 'rejected' }),
      sleep: async () => {},
    })

    expect(result).toMatchObject({ state: 'rejected', message: MEDIA_REJECTED_MESSAGE })
    expect(MEDIA_REJECTED_MESSAGE).toBe('图片未通过安全检查，请更换正常实拍照片重试')
  })

  it('30 次轮询仍非终态时返回 timeout 且保留 assetId', async () => {
    const fetchAsset = vi.fn(async () => ({ id: 'a9', scan_state: 'scanning' as const }))
    const sleep = vi.fn(async () => {})
    const result = await uploadMedia({
      file: makeFile(),
      createIntent: async () => ({ asset_id: 'a9', upload_url: 'https://upload.test/x' }),
      upload: async () => {},
      complete: async () => ({ id: 'a9', scan_state: 'scanning' }),
      fetchAsset,
      sleep,
    })

    expect(result).toMatchObject({
      state: 'timeout',
      assetId: 'a9',
      message: MEDIA_TIMEOUT_MESSAGE,
    })
    expect(fetchAsset).toHaveBeenCalledTimes(MEDIA_POLL_MAX_ATTEMPTS)
    expect(sleep).toHaveBeenCalledTimes(MEDIA_POLL_MAX_ATTEMPTS)
  })

  it('mock:// 上传地址走本地模拟上传，不依赖 XHR', async () => {
    const progress: number[] = []
    const result = await uploadMedia({
      file: makeFile(),
      createIntent: async () => ({
        asset_id: 'm1',
        upload_url: 'mock://media/upload/m1',
        fields: {},
      }),
      complete: async () => ({ id: 'm1', scan_state: 'scanning' }),
      fetchAsset: async () => ({
        id: 'm1',
        scan_state: 'clean',
        url: 'data:image/svg+xml;charset=utf-8,cover',
      }),
      sleep: async () => {},
      onProgress: (value) => progress.push(value),
    })

    expect(result.state).toBe('clean')
    expect(progress[0]).toBe(0)
    expect(progress.at(-1)).toBe(100)
  })

  it('simulateMockUpload 支持进度与取消', async () => {
    const progress: number[] = []
    await simulateMockUpload({ steps: 2, stepMs: 1, onProgress: (value) => progress.push(value) })
    expect(progress).toEqual([0, 50, 100])

    const controller = new AbortController()
    controller.abort()
    await expect(
      simulateMockUpload({ signal: controller.signal, steps: 3, stepMs: 5 }),
    ).rejects.toBeInstanceOf(MediaUploadAbortedError)
  })
})

/* ------------------------------------------------------------------ */
/* XMLHttpRequest 预签名直传                                            */
/* ------------------------------------------------------------------ */

class FakeXHR {
  static instances: FakeXHR[] = []
  static nextStatus = 200

  upload: { onprogress: ((event: ProgressEvent) => void) | null } = { onprogress: null }
  status = 0
  method = ''
  url = ''
  body: unknown = null
  aborted = false
  onload: (() => void) | null = null
  onerror: (() => void) | null = null
  onabort: (() => void) | null = null
  ontimeout: (() => void) | null = null

  open(method: string, url: string): void {
    this.method = method
    this.url = url
  }

  send(body: unknown): void {
    this.body = body
    FakeXHR.instances.push(this)
  }

  abort(): void {
    this.aborted = true
    this.onabort?.()
  }

  finish(status: number): void {
    this.status = status
    this.onload?.()
  }

  emitProgress(loaded: number, total: number): void {
    this.upload.onprogress?.({
      lengthComputable: true,
      loaded,
      total,
    } as ProgressEvent)
  }
}

describe('uploadMultipartXhr', () => {
  beforeEach(() => {
    FakeXHR.instances = []
    FakeXHR.nextStatus = 200
    vi.stubGlobal('XMLHttpRequest', FakeXHR)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('先 append 全部 fields 再 append file，200/201/204 都算成功并回报进度', async () => {
    for (const status of [200, 201, 204]) {
      const progress: number[] = []
      const promise = uploadMultipartXhr({
        uploadUrl: 'https://upload.test/presigned',
        fields: { policy: 'p1', signature: 's1', key: 'k1' },
        file: makeFile('cover.jpg'),
        onProgress: (value) => progress.push(value),
      })
      const xhr = FakeXHR.instances.at(-1) as FakeXHR
      expect(xhr.method).toBe('POST')
      expect(xhr.url).toBe('https://upload.test/presigned')
      const form = xhr.body as FormData
      expect(Array.from(form.keys())).toEqual(['policy', 'signature', 'key', 'file'])
      expect(form.get('policy')).toBe('p1')
      expect(form.get('file')).toBeInstanceOf(File)

      xhr.emitProgress(50, 100)
      xhr.emitProgress(100, 100)
      xhr.finish(status)
      await expect(promise).resolves.toBeUndefined()
      expect(progress).toEqual([50, 100, 100])
    }
  })

  it('非 200/201/204 状态 reject', async () => {
    const promise = uploadMultipartXhr({
      uploadUrl: 'https://upload.test/presigned',
      fields: {},
      file: makeFile(),
    })
    const xhr = FakeXHR.instances.at(-1) as FakeXHR
    xhr.finish(500)
    await expect(promise).rejects.toBeInstanceOf(MediaUploadError)
  })

  it('AbortSignal 触发 xhr.abort 并以取消错误收场', async () => {
    const controller = new AbortController()
    const promise = uploadMultipartXhr({
      uploadUrl: 'https://upload.test/presigned',
      fields: {},
      file: makeFile(),
      signal: controller.signal,
    })
    const xhr = FakeXHR.instances.at(-1) as FakeXHR
    controller.abort()
    expect(xhr.aborted).toBe(true)
    await expect(promise).rejects.toBeInstanceOf(MediaUploadAbortedError)
  })
})

/* ------------------------------------------------------------------ */
/* useMediaUpload 状态机                                                */
/* ------------------------------------------------------------------ */

describe('useMediaUpload', () => {
  beforeEach(() => {
    let counter = 0
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => {
      counter += 1
      return `blob:mock-${counter}`
    })
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('本地校验失败进入 failed，不调用上传', async () => {
    const uploader = vi.fn(async () => cleanResult('a1'))
    const hook = useMediaUpload({ uploader })

    await hook.selectFile(makeFile('cover.gif', 'image/gif'))
    expect(hook.state.value).toBe('failed')
    expect(hook.error.value).toContain('JPEG')
    expect(uploader).not.toHaveBeenCalled()
  })

  it('状态流 uploading → scanning → clean，commit/reset 释放 objectURL', async () => {
    const observed: string[] = []
    let hook: ReturnType<typeof useMediaUpload>
    const uploader = vi.fn(async (options: UploadMediaOptions): Promise<UploadMediaResult> => {
      options.onPhase?.('uploading')
      observed.push(hook.state.value)
      options.onProgress?.(40)
      observed.push(String(hook.progress.value))
      options.onAssetId?.('a1')
      observed.push(hook.assetId.value)
      options.onPhase?.('scanning')
      observed.push(hook.state.value)
      return cleanResult('a1')
    })
    hook = useMediaUpload({ uploader })

    await hook.selectFile(makeFile())
    expect(observed).toEqual(['uploading', '40', 'a1', 'scanning'])
    expect(hook.state.value).toBe('clean')
    expect(hook.progress.value).toBe(100)
    expect(hook.assetId.value).toBe('a1')
    expect(hook.assetUrl.value).toBe('https://cdn.test/cover.jpg')
    expect(hook.previewUrl.value).toBe('blob:mock-1')
    expect(hook.displayUrl.value).toBe('blob:mock-1')

    hook.reset()
    expect(hook.state.value).toBe('idle')
    expect(hook.assetId.value).toBe('')
    expect(hook.assetUrl.value).toBe('')
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:mock-1')
  })

  it('换图时 abort 旧请求并忽略晚到的旧结果', async () => {
    const first = deferred<UploadMediaResult>()
    const signals: AbortSignal[] = []
    const uploader = vi.fn((options: UploadMediaOptions) => {
      signals.push(options.signal as AbortSignal)
      if (signals.length === 1) return first.promise
      return Promise.resolve(cleanResult('a2'))
    })
    const hook = useMediaUpload({ uploader })

    const firstRun = hook.selectFile(makeFile('one.jpg'))
    const secondRun = hook.selectFile(makeFile('two.jpg'))
    await secondRun
    expect(signals[0].aborted).toBe(true)
    expect(hook.assetId.value).toBe('a2')

    first.resolve(cleanResult('a1'))
    await firstRun
    expect(hook.assetId.value).toBe('a2')
    expect(hook.assetUrl.value).toBe('https://cdn.test/cover.jpg')
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:mock-1')
  })

  it('失败后用同一文件 retry 成功', async () => {
    let calls = 0
    const uploader = vi.fn(async (): Promise<UploadMediaResult> => {
      calls += 1
      if (calls === 1) throw new MediaUploadError('网络异常', 'MEDIA_UPLOAD_FAILED')
      return cleanResult('retry-ok')
    })
    const hook = useMediaUpload({ uploader })

    await hook.selectFile(makeFile())
    expect(hook.state.value).toBe('failed')
    expect(hook.error.value).toBe('网络异常')

    await hook.retry()
    expect(hook.state.value).toBe('clean')
    expect(hook.assetId.value).toBe('retry-ok')
  })

  it('timeout 后刷新状态：单次立即重查，clean 后恢复展示地址', async () => {
    const uploader = vi.fn(
      async (): Promise<UploadMediaResult> => ({
        state: 'timeout',
        assetId: 't1',
        asset: null,
        message: MEDIA_TIMEOUT_MESSAGE,
      }),
    )
    const poller = vi.fn(
      async (_options: PollMediaOptions): Promise<PollMediaResult> => ({
        outcome: 'clean',
        asset: { id: 't1', scan_state: 'clean', url: 'https://cdn.test/t1.jpg' },
        attempts: 1,
      }),
    )
    const hook = useMediaUpload({ uploader, poller })

    await hook.selectFile(makeFile())
    expect(hook.state.value).toBe('timeout')
    expect(hook.assetId.value).toBe('t1')

    await hook.refreshStatus()
    const pollOptions = poller.mock.calls[0][0]
    expect(pollOptions.mediaId).toBe('t1')
    expect(pollOptions.intervalMs).toBe(0)
    expect(pollOptions.maxAttempts).toBe(1)
    expect(hook.state.value).toBe('clean')
    expect(hook.assetUrl.value).toBe('https://cdn.test/t1.jpg')
  })

  it('刷新状态失败时仍停留在 timeout，保留重新操作入口', async () => {
    const uploader = vi.fn(
      async (): Promise<UploadMediaResult> => ({
        state: 'timeout',
        assetId: 't2',
        asset: null,
        message: MEDIA_TIMEOUT_MESSAGE,
      }),
    )
    const poller = vi.fn(async () => {
      throw new Error('网络中断')
    })
    const hook = useMediaUpload({ uploader, poller })

    await hook.selectFile(makeFile())
    await hook.refreshStatus()
    expect(hook.state.value).toBe('timeout')
    expect(hook.error.value).toBe('网络中断')
  })
})

/* ------------------------------------------------------------------ */
/* cover.ts：云端(mock/B-05)与本地暂存 fallback                         */
/* ------------------------------------------------------------------ */

describe('authoring cover persistence', () => {
  it('真实模式 fallback 只写 shared/storage 的 cw_draft_cover:<draftId>，不调用 PATCH', async () => {
    const storage = memoryStorage()
    const patch = vi.fn()
    const draftId = 'd-fallback'
    const cover = { assetId: 'asset-1', url: 'https://cdn.test/asset-1.jpg' }

    const saved = await persistDraftCover(draftId, 4, cover, {
      cloudEnabled: false,
      storage,
      patch: patch as never,
    })
    expect(saved).toEqual({ cover, staged: true })
    expect(patch).not.toHaveBeenCalled()
    expect(coverStorageKey(draftId)).toBe(`${COVER_STORAGE_PREFIX}${draftId}`)
    expect(coverStorageKey(draftId)).toBe('cw_draft_cover:d-fallback')
    expect(JSON.parse(storage.values.get('cw_draft_cover:d-fallback') ?? '{}')).toEqual({
      asset_id: 'asset-1',
      url: 'https://cdn.test/asset-1.jpg',
    })

    const read = readDraftCover({}, draftId, { cloudEnabled: false, storage })
    expect(read).toEqual({ cover, staged: true })

    const removed = await persistDraftCover(draftId, 4, null, {
      cloudEnabled: false,
      storage,
      patch: patch as never,
    })
    expect(removed).toEqual({ cover: null, staged: false })
    expect(storage.values.has('cw_draft_cover:d-fallback')).toBe(false)
    expect(readStashedCover(draftId, storage)).toBeNull()
    expect(patch).not.toHaveBeenCalled()
  })

  it('fallback 解析损坏的暂存 JSON 时安全回退为空', () => {
    const storage = memoryStorage()
    storage.write(coverStorageKey('bad'), '{oops')
    expect(readStashedCover('bad', storage)).toBeNull()
    storage.write(coverStorageKey('partial'), JSON.stringify({ asset_id: 'a1' }))
    expect(readStashedCover('partial', storage)).toBeNull()
  })

  it('云端模式只向 patchDraft 传 cover_asset_id，移除传 null，不调用 DELETE', async () => {
    interface PatchEcho {
      id: string
      lock_version: number
      cover_asset_id: string | null
      cover_url: string | null
    }
    const patch = vi.fn(
      async (_draftId: string, _payload: unknown, _lock: number): Promise<PatchEcho> => ({
        id: 'd-cloud',
        lock_version: 5,
        cover_asset_id: 'asset-1',
        cover_url: 'https://cdn.test/asset-1.jpg',
      }),
    )
    const cover = { assetId: 'asset-1', url: 'https://cdn.test/asset-1.jpg' }

    const saved = await persistDraftCover('d-cloud', 4, cover, {
      cloudEnabled: true,
      patch: patch as never,
    })
    expect(patch).toHaveBeenCalledWith(
      'd-cloud',
      { cover_asset_id: 'asset-1' },
      4,
    )
    expect(saved.cover).toEqual(cover)
    expect(saved.staged).toBe(false)
    const savedDraft = saved.draft as unknown as Record<string, unknown> | undefined
    expect(savedDraft?.cover_url).toBe('https://cdn.test/asset-1.jpg')

    patch.mockResolvedValueOnce({
      id: 'd-cloud',
      lock_version: 6,
      cover_asset_id: null,
      cover_url: null,
    })
    const removed = await persistDraftCover('d-cloud', 5, null, {
      cloudEnabled: true,
      patch: patch as never,
    })
    expect(patch).toHaveBeenLastCalledWith(
      'd-cloud',
      { cover_asset_id: null },
      5,
    )
    expect(removed).toEqual({ cover: null, staged: false, draft: {
      id: 'd-cloud',
      lock_version: 6,
      cover_asset_id: null,
      cover_url: null,
    } })

    const runtime = readDraftCover(
      {
        id: 'd-cloud',
        cover_asset_id: 'asset-1',
        cover_url: 'https://cdn.test/asset-1.jpg',
      },
      'd-cloud',
      { cloudEnabled: true },
    )
    expect(runtime).toEqual({ cover, staged: false })
  })

  it('云端响应缺 cover_url 时保留刚上传的预览信息', async () => {
    const cover = { assetId: 'asset-9', url: 'blob:preview-9' }
    const patch = vi.fn(async () => ({ id: 'd-cloud', lock_version: 2 }))
    const saved = await persistDraftCover('d-cloud', 1, cover, {
      cloudEnabled: true,
      patch: patch as never,
    })
    expect(saved.cover).toEqual(cover)
  })
})

/* ------------------------------------------------------------------ */
/* Mock 全链路：intent → complete → 轮询 → PATCH 草稿 → 回显 → 移除      */
/* ------------------------------------------------------------------ */

const TOKEN = 'mock-token:u-001'
const emptyQuery = (): URLSearchParams => new URLSearchParams()

type JsonRecord = Record<string, unknown>

describe('mock 媒体与草稿封面链路', () => {
  beforeEach(() => {
    clearMockDraftCovers()
    resetMockMedia()
  })

  afterEach(() => {
    writeMockDraftCover('d-001', null)
    clearMockDraftCovers()
    resetMockMedia()
  })

  it('完整上传、扫描、绑定回显与移除（移除不删媒体）', async () => {
    const intent = await handleMock<JsonRecord>(
      'POST',
      '/media/intent',
      emptyQuery(),
      { filename: 'cover.jpg', mime: 'image/jpeg', size: 2048 },
      TOKEN,
    )
    const assetId = String(intent.asset_id)
    expect(assetId).toBeTruthy()
    expect(String(intent.upload_url)).toBe(`mock://media/upload/${assetId}`)

    const completed = await handleMock<JsonRecord>(
      'POST',
      `/media/${assetId}/complete`,
      emptyQuery(),
      {},
      TOKEN,
    )
    expect(completed.scan_state).toBe('scanning')

    const firstPoll = await handleMock<JsonRecord>(
      'GET',
      `/media/${assetId}`,
      emptyQuery(),
      undefined,
      TOKEN,
    )
    expect(firstPoll.scan_state).toBe('scanning')

    const cleanAsset = await handleMock<JsonRecord>(
      'GET',
      `/media/${assetId}`,
      emptyQuery(),
      undefined,
      TOKEN,
    )
    expect(cleanAsset.scan_state).toBe('clean')
    expect(cleanAsset.zone).toBe('clean')
    expect(String(cleanAsset.url)).toContain('data:image/svg+xml')

    const patched = await handleMock<JsonRecord>(
      'PATCH',
      '/route-drafts/d-001',
      emptyQuery(),
      { cover_asset_id: assetId },
      TOKEN,
    )
    expect(patched.cover_asset_id).toBe(assetId)
    expect(patched.cover_url).toBe(cleanAsset.url)

    const detail = await handleMock<JsonRecord>(
      'GET',
      '/route-drafts/d-001',
      emptyQuery(),
      undefined,
      TOKEN,
    )
    expect(detail.cover_asset_id).toBe(assetId)
    expect(detail.cover_url).toBe(cleanAsset.url)

    const list = await handleMock<{ items?: JsonRecord[] }>(
      'GET',
      '/route-drafts',
      emptyQuery(),
      undefined,
      TOKEN,
    )
    const listed = (list.items ?? []).find((item) => item.id === 'd-001')
    expect(listed?.cover_url).toBe(cleanAsset.url)

    // 不带 cover 字段的元数据 PATCH 不能顺手清封面。
    const metaPatched = await handleMock<JsonRecord>(
      'PATCH',
      '/route-drafts/d-001',
      emptyQuery(),
      { summary: '更新后的摘要' },
      TOKEN,
    )
    expect(metaPatched.cover_asset_id).toBe(assetId)

    const removed = await handleMock<JsonRecord>(
      'PATCH',
      '/route-drafts/d-001',
      emptyQuery(),
      { cover_asset_id: null },
      TOKEN,
    )
    expect(removed.cover_asset_id).toBeNull()
    expect(removed.cover_url).toBeNull()

    const afterRemove = await handleMock<JsonRecord>(
      'GET',
      '/route-drafts/d-001',
      emptyQuery(),
      undefined,
      TOKEN,
    )
    expect(afterRemove.cover_asset_id).toBeNull()

    // 移除封面仅解绑，媒体本身仍可查询（没有调用 DELETE /media/{id}）。
    const assetStillThere = await handleMock<JsonRecord>(
      'GET',
      `/media/${assetId}`,
      emptyQuery(),
      undefined,
      TOKEN,
    )
    expect(assetStillThere.id).toBe(assetId)
  })

  it('mock 校验 MIME/大小，并拒绝绑定未 clean 的媒体', async () => {
    await expect(
      handleMock(
        'POST',
        '/media/intent',
        emptyQuery(),
        { filename: 'cover.gif', mime: 'image/gif', size: 100 },
        TOKEN,
      ),
    ).rejects.toMatchObject({ code: 'VALIDATION_FAILED' })

    await expect(
      handleMock(
        'POST',
        '/media/intent',
        emptyQuery(),
        { filename: 'big.png', mime: 'image/png', size: 10 * 1024 * 1024 + 1 },
        TOKEN,
      ),
    ).rejects.toBeInstanceOf(MockError)

    const intent = await handleMock<JsonRecord>(
      'POST',
      '/media/intent',
      emptyQuery(),
      { filename: 'pending.png', mime: 'image/png', size: 100 },
      TOKEN,
    )
    const assetId = String(intent.asset_id)
    await handleMock('POST', `/media/${assetId}/complete`, emptyQuery(), {}, TOKEN)

    await expect(
      handleMock(
        'PATCH',
        '/route-drafts/d-001',
        emptyQuery(),
        { cover_asset_id: assetId },
        TOKEN,
      ),
    ).rejects.toMatchObject({ message: '封面图片尚未通过安全检查' })
  })
})
