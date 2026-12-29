import { createSSRApp, h, ref } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { RouteDraftDetail } from '@/api/adapters'
import { MockError, handleMock } from '@/shared/mock/handlers'
import {
  MOCK_COVERS_KEY,
  clearMockDraftCovers,
  getMockMediaSnapshot,
  readMockDraftCover,
  resetMockMedia,
  writeMockDraftCover,
} from '@/shared/mock/media'
import { writeItem } from '@/shared/storage'
import {
  COVER_CONFLICT_NOTICE,
  COVER_MANUAL_SYNC_NOTICE,
  COVER_PENDING_SYNC_NOTICE,
  COVER_STAGED_NOTICE,
  COVER_STORAGE_PREFIX,
  coverStagedNotice,
  coverStorageKey,
  mergeDraftBaseline,
  persistDraftCover,
  readDraftCover,
  readStashedCover,
  readStashedCoverEntry,
  syncPendingCover,
  useAuthoringCover,
  writeStashedCover,
  writeStashedCoverEntry,
  type CoverStorage,
} from '@/pages/authoring/cover'

import {
  MEDIA_MAX_BYTES,
  MEDIA_POLL_INTERVAL_MS,
  MEDIA_POLL_MAX_ATTEMPTS,
  MEDIA_REJECTED_MESSAGE,
  MEDIA_TIMEOUT_MESSAGE,
  MEDIA_UPLOAD_TIMEOUT_MS,
  MEDIA_URL_MISSING_MESSAGE,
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

function draftDetail(overrides: Record<string, unknown> = {}): RouteDraftDetail {
  return {
    id: 'd-1',
    lock_version: 1,
    nodes: [],
    ...overrides,
  } as unknown as RouteDraftDetail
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

  it('clean 但缺少访问地址时抛出 MEDIA_URL_MISSING，不返回空 url', async () => {
    await expect(
      uploadMedia({
        file: makeFile(),
        createIntent: async () => ({ asset_id: 'a-nourl', upload_url: 'https://upload.test/x' }),
        upload: async () => {},
        complete: async () => ({ id: 'a-nourl', scan_state: 'scanning' }),
        fetchAsset: async () => ({ id: 'a-nourl', scan_state: 'clean' }),
        sleep: async () => {},
      }),
    ).rejects.toMatchObject({
      name: 'MediaUploadError',
      code: 'MEDIA_URL_MISSING',
      message: MEDIA_URL_MISSING_MESSAGE,
    })
    expect(MEDIA_URL_MISSING_MESSAGE).toBe('上传结果缺少访问地址，请重新上传')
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
  static throwOnOpen = false
  static throwOnSend = false

  upload: { onprogress: ((event: ProgressEvent) => void) | null } = { onprogress: null }
  status = 0
  method = ''
  url = ''
  body: unknown = null
  aborted = false
  timeout = 0
  onload: (() => void) | null = null
  onerror: (() => void) | null = null
  onabort: (() => void) | null = null
  ontimeout: (() => void) | null = null

  constructor() {
    // 构造即登记，open/send 同步抛错时测试仍能检查监听器是否清理。
    FakeXHR.instances.push(this)
  }

  open(method: string, url: string): void {
    if (FakeXHR.throwOnOpen) throw new Error('open failed')
    this.method = method
    this.url = url
  }

  send(body: unknown): void {
    this.body = body
    if (FakeXHR.throwOnSend) throw new Error('send failed')
  }

  abort(): void {
    this.aborted = true
    this.onabort?.()
  }

  finish(status: number): void {
    this.status = status
    this.onload?.()
  }

  emitError(): void {
    this.onerror?.()
  }

  emitTimeout(): void {
    this.ontimeout?.()
  }

  emitProgress(loaded: number, total: number): void {
    this.upload.onprogress?.({
      lengthComputable: true,
      loaded,
      total,
    } as ProgressEvent)
  }
}

class FakeSignal {
  aborted = false
  readonly listeners = new Set<() => void>()
  addCount = 0
  removeCount = 0

  addEventListener(type: string, listener: () => void): void {
    if (type !== 'abort') return
    this.addCount += 1
    this.listeners.add(listener)
  }

  removeEventListener(type: string, listener: () => void): void {
    if (type !== 'abort') return
    this.removeCount += 1
    this.listeners.delete(listener)
  }

  abort(): void {
    this.aborted = true
    for (const listener of [...this.listeners]) listener()
  }

  asSignal(): AbortSignal {
    return this as unknown as AbortSignal
  }
}

describe('uploadMultipartXhr', () => {
  beforeEach(() => {
    FakeXHR.instances = []
    FakeXHR.nextStatus = 200
    FakeXHR.throwOnOpen = false
    FakeXHR.throwOnSend = false
    vi.stubGlobal('XMLHttpRequest', FakeXHR)
  })

  afterEach(() => {
    FakeXHR.throwOnOpen = false
    FakeXHR.throwOnSend = false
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
    expect(xhr.onabort).toBeNull()
    expect(xhr.onload).toBeNull()
  })

  it('默认/自定义直传超时写入 xhr.timeout，超时后清理事件与 signal 监听', async () => {
    const signal = new FakeSignal()
    const promise = uploadMultipartXhr({
      uploadUrl: 'https://upload.test/presigned',
      fields: {},
      file: makeFile(),
      signal: signal.asSignal(),
      timeoutMs: 1234,
    })
    const xhr = FakeXHR.instances.at(-1) as FakeXHR
    expect(xhr.timeout).toBe(1234)
    expect(signal.addCount).toBe(1)
    xhr.emitTimeout()
    await expect(promise).rejects.toMatchObject({
      name: 'MediaUploadError',
      code: 'MEDIA_UPLOAD_TIMEOUT',
      message: '图片上传超时，请重试',
    })
    expect(xhr.upload.onprogress).toBeNull()
    expect(xhr.onload).toBeNull()
    expect(xhr.onerror).toBeNull()
    expect(xhr.onabort).toBeNull()
    expect(xhr.ontimeout).toBeNull()
    expect(signal.listeners.size).toBe(0)
    expect(signal.removeCount).toBe(1)
  })

  it('未显式指定超时时使用默认值，并在成功后移除 signal 监听', async () => {
    const signal = new FakeSignal()
    const promise = uploadMultipartXhr({
      uploadUrl: 'https://upload.test/presigned',
      fields: {},
      file: makeFile(),
      signal: signal.asSignal(),
    })
    const xhr = FakeXHR.instances.at(-1) as FakeXHR
    expect(xhr.timeout).toBe(MEDIA_UPLOAD_TIMEOUT_MS)
    expect(MEDIA_UPLOAD_TIMEOUT_MS).toBe(60_000)
    xhr.finish(200)
    await expect(promise).resolves.toBeUndefined()
    expect(xhr.upload.onprogress).toBeNull()
    expect(xhr.onload).toBeNull()
    expect(xhr.onerror).toBeNull()
    expect(xhr.onabort).toBeNull()
    expect(xhr.ontimeout).toBeNull()
    expect(signal.listeners.size).toBe(0)
    expect(signal.removeCount).toBe(1)
  })

  it('网络错误（onerror）拒绝并清理监听器', async () => {
    const signal = new FakeSignal()
    const promise = uploadMultipartXhr({
      uploadUrl: 'https://upload.test/presigned',
      fields: {},
      file: makeFile(),
      signal: signal.asSignal(),
    })
    const xhr = FakeXHR.instances.at(-1) as FakeXHR
    xhr.emitError()
    await expect(promise).rejects.toMatchObject({
      code: 'MEDIA_UPLOAD_FAILED',
      message: '网络异常，图片上传失败',
    })
    expect(xhr.upload.onprogress).toBeNull()
    expect(xhr.onload).toBeNull()
    expect(xhr.onerror).toBeNull()
    expect(xhr.onabort).toBeNull()
    expect(xhr.ontimeout).toBeNull()
    expect(signal.listeners.size).toBe(0)
    expect(signal.removeCount).toBe(1)
  })

  it('open/send 同步抛错时也 reject 并完成清理', async () => {
    for (const mode of ['open', 'send']) {
      const signal = new FakeSignal()
      FakeXHR.throwOnOpen = mode === 'open'
      FakeXHR.throwOnSend = mode === 'send'
      const promise = uploadMultipartXhr({
        uploadUrl: 'https://upload.test/presigned',
        fields: { key: 'k1' },
        file: makeFile(),
        signal: signal.asSignal(),
      })
      const xhr = FakeXHR.instances.at(-1) as FakeXHR
      await expect(promise).rejects.toMatchObject({
        code: 'MEDIA_UPLOAD_FAILED',
        message: '图片上传失败，请稍后重试',
      })
      expect(xhr.upload.onprogress).toBeNull()
      expect(xhr.onload).toBeNull()
      expect(xhr.onerror).toBeNull()
      expect(xhr.onabort).toBeNull()
      expect(xhr.ontimeout).toBeNull()
      expect(signal.listeners.size).toBe(0)
      expect(signal.removeCount).toBe(1)
      FakeXHR.throwOnOpen = false
      FakeXHR.throwOnSend = false
    }
  })

  it('AbortSignal 主动取消后清理事件与 signal 监听', async () => {
    const signal = new FakeSignal()
    const promise = uploadMultipartXhr({
      uploadUrl: 'https://upload.test/presigned',
      fields: {},
      file: makeFile(),
      signal: signal.asSignal(),
    })
    const xhr = FakeXHR.instances.at(-1) as FakeXHR
    signal.abort()
    expect(xhr.aborted).toBe(true)
    await expect(promise).rejects.toBeInstanceOf(MediaUploadAbortedError)
    expect(xhr.upload.onprogress).toBeNull()
    expect(xhr.onload).toBeNull()
    expect(xhr.onerror).toBeNull()
    expect(xhr.onabort).toBeNull()
    expect(xhr.ontimeout).toBeNull()
    expect(signal.listeners.size).toBe(0)
    expect(signal.removeCount).toBe(1)
  })

  it('传入已取消的 signal 时不创建 XHR、不注册监听', async () => {
    const signal = new FakeSignal()
    signal.abort()
    await expect(
      uploadMultipartXhr({
        uploadUrl: 'https://upload.test/presigned',
        fields: {},
        file: makeFile(),
        signal: signal.asSignal(),
      }),
    ).rejects.toBeInstanceOf(MediaUploadAbortedError)
    expect(FakeXHR.instances.length).toBe(0)
    expect(signal.addCount).toBe(0)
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

  it('clean 结果缺少 url 时进入 failed 并展示缺地址文案，而不是 timeout', async () => {
    const uploader = vi.fn(
      async (): Promise<UploadMediaResult> => ({
        state: 'clean',
        assetId: 'u-nourl',
        asset: { id: 'u-nourl', scan_state: 'clean' },
        url: '',
      }),
    )
    const hook = useMediaUpload({ uploader })

    await hook.selectFile(makeFile())
    expect(hook.state.value).toBe('failed')
    expect(hook.error.value).toBe(MEDIA_URL_MISSING_MESSAGE)
    expect(hook.assetId.value).toBe('u-nourl')
    expect(hook.assetUrl.value).toBe('')
    expect(hook.busy.value).toBe(false)
  })

  it('刷新状态得到 clean 但缺 url 时同样进入 failed，不落入 timeout', async () => {
    const uploader = vi.fn(
      async (): Promise<UploadMediaResult> => ({
        state: 'timeout',
        assetId: 't-nourl',
        asset: null,
        message: MEDIA_TIMEOUT_MESSAGE,
      }),
    )
    const poller = vi.fn(
      async (): Promise<PollMediaResult> => ({
        outcome: 'clean',
        asset: { id: 't-nourl', scan_state: 'clean' },
        attempts: 1,
      }),
    )
    const hook = useMediaUpload({ uploader, poller })

    await hook.selectFile(makeFile())
    expect(hook.state.value).toBe('timeout')
    await hook.refreshStatus()
    expect(hook.state.value).toBe('failed')
    expect(hook.error.value).toBe(MEDIA_URL_MISSING_MESSAGE)
    expect(hook.assetUrl.value).toBe('')
  })

  it('retry 复用同一次选择的 idempotencyKey，换图才生成新 key', async () => {
    const keys: Array<string | undefined> = []
    let calls = 0
    const uploader = vi.fn(async (options: UploadMediaOptions): Promise<UploadMediaResult> => {
      keys.push(options.idempotencyKey)
      calls += 1
      if (calls === 1) throw new MediaUploadError('网络异常', 'MEDIA_UPLOAD_FAILED')
      return cleanResult(`ok-${calls}`)
    })
    const hook = useMediaUpload({ uploader })

    await hook.selectFile(makeFile('one.jpg'))
    expect(hook.state.value).toBe('failed')
    expect(keys.length).toBe(1)
    expect(keys[0]).toBeTruthy()
    expect(hook.idempotencyKey.value).toBe(keys[0])

    await hook.retry()
    expect(hook.state.value).toBe('clean')
    expect(keys.length).toBe(2)
    expect(keys[1]).toBe(keys[0])

    await hook.selectFile(makeFile('two.jpg'))
    expect(keys.length).toBe(3)
    expect(keys[2]).toBeTruthy()
    expect(keys[2] === keys[0]).toBe(false)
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
      source: 'legacy',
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

  it('旧暂存记录没有 source 时按 legacy 兼容，显式 manual 保持不自动同步标记', () => {
    const storage = memoryStorage()
    const cover = { assetId: 'asset-old', url: 'https://cdn.test/old.jpg' }
    storage.write(
      coverStorageKey('d-legacy-record'),
      JSON.stringify({ asset_id: cover.assetId, url: cover.url }),
    )
    expect(readStashedCoverEntry('d-legacy-record', storage)).toEqual({
      cover,
      source: 'legacy',
    })
    writeStashedCoverEntry('d-manual-record', { cover, source: 'manual' }, storage)
    expect(readStashedCoverEntry('d-manual-record', storage)).toEqual({
      cover,
      source: 'manual',
    })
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

  it('云端暂存视为待同步：草稿未回显时优先生效，已回显同资产时清理遗留 key', () => {
    const storage = memoryStorage()
    const draftId = 'd-migrate'
    const cover = { assetId: 'asset-1', url: 'https://cdn.test/asset-1.jpg' }
    writeStashedCover(draftId, cover, storage)

    expect(readDraftCover({}, draftId, { cloudEnabled: true, storage })).toEqual({
      cover,
      staged: true,
    })
    expect(
      readDraftCover(
        {
          id: draftId,
          cover_asset_id: 'asset-old',
          cover_url: 'https://cdn.test/old.jpg',
        },
        draftId,
        { cloudEnabled: true, storage },
      ),
    ).toEqual({ cover, staged: true })

    const echoed = readDraftCover(
      {
        id: draftId,
        cover_asset_id: cover.assetId,
        cover_url: cover.url,
      },
      draftId,
      { cloudEnabled: true, storage },
    )
    expect(echoed).toEqual({ cover, staged: false })
    expect(storage.values.has(coverStorageKey(draftId))).toBe(false)
  })

  it('云端交互式 PATCH 不写自动迁移暂存：在途保留旧状态，成功清理，失败不留下新封面', async () => {
    const storage = memoryStorage()
    const previous = { assetId: 'asset-old', url: 'https://cdn.test/old.jpg' }
    const cover = { assetId: 'asset-new', url: 'https://cdn.test/new.jpg' }
    writeStashedCoverEntry('d-cloud', { cover: previous, source: 'manual' }, storage)

    let stashedDuringPatch: unknown = null
    const patch = vi.fn(async () => {
      stashedDuringPatch = readStashedCoverEntry('d-cloud', storage)
      return {
        id: 'd-cloud',
        lock_version: 2,
        cover_asset_id: cover.assetId,
        cover_url: cover.url,
      }
    })
    const saved = await persistDraftCover('d-cloud', 1, cover, {
      cloudEnabled: true,
      storage,
      patch: patch as never,
    })
    // 交互式请求不能把自己的新封面写进自动迁移暂存，否则失败回滚后刷新会重放。
    expect(stashedDuringPatch).toEqual({ cover: previous, source: 'manual' })
    expect(saved.staged).toBe(false)
    expect(readStashedCoverEntry('d-cloud', storage)).toBeNull()

    // 无旧暂存时失败也不留下本次封面，存储与 UI 回滚一致。
    const failingCover = { assetId: 'asset-fail', url: 'https://cdn.test/fail.jpg' }
    const failingPatch = vi.fn(async () => {
      throw new Error('网络失败')
    })
    await expect(
      persistDraftCover('d-cloud', 2, failingCover, {
        cloudEnabled: true,
        storage,
        patch: failingPatch as never,
      }),
    ).rejects.toMatchObject({ message: '网络失败' })
    expect(readStashedCoverEntry('d-cloud', storage)).toBeNull()

    // 已有旧暂存时，失败恢复旧状态，且不会把新封面留在存储里。
    writeStashedCoverEntry('d-cloud', { cover: previous, source: 'legacy' }, storage)
    await expect(
      persistDraftCover('d-cloud', 2, failingCover, {
        cloudEnabled: true,
        storage,
        patch: failingPatch as never,
      }),
    ).rejects.toMatchObject({ message: '网络失败' })
    expect(readStashedCoverEntry('d-cloud', storage)).toEqual({
      cover: previous,
      source: 'legacy',
    })

    // 移除失败同样恢复旧暂存，不把已有封面清掉。
    await expect(
      persistDraftCover('d-cloud', 2, null, {
        cloudEnabled: true,
        storage,
        patch: failingPatch as never,
      }),
    ).rejects.toMatchObject({ message: '网络失败' })
    expect(readStashedCoverEntry('d-cloud', storage)).toEqual({
      cover: previous,
      source: 'legacy',
    })
  })

  it('开关切换：fallback 暂存被云端 syncPendingCover 一次性 PATCH 并清理', async () => {
    const storage = memoryStorage()
    const draftId = 'd-switch'
    const cover = { assetId: 'asset-switch', url: 'https://cdn.test/switch.jpg' }
    const noopPatch = vi.fn()

    const staged = await persistDraftCover(draftId, 3, cover, {
      cloudEnabled: false,
      storage,
      patch: noopPatch as never,
    })
    expect(staged).toEqual({ cover, staged: true })
    expect(noopPatch).not.toHaveBeenCalled()
    expect(coverStagedNotice(false)).toBe(COVER_STAGED_NOTICE)
    expect(coverStagedNotice(true)).toBe(COVER_PENDING_SYNC_NOTICE)

    // 模拟 COVER_B05_READY 从 false 切到 true：真实模式遗留暂存被识别为待同步。
    expect(
      readDraftCover({ id: draftId, lock_version: 3 }, draftId, {
        cloudEnabled: true,
        storage,
      }),
    ).toEqual({ cover, staged: true })

    const patch = vi.fn(async () => ({
      id: draftId,
      lock_version: 4,
      cover_asset_id: cover.assetId,
      cover_url: cover.url,
    }))
    const synced = await syncPendingCover(
      { id: draftId, lock_version: 3 },
      draftId,
      3,
      { cloudEnabled: true, storage, patch: patch as never },
    )
    expect(patch).toHaveBeenCalledTimes(1)
    expect(patch).toHaveBeenCalledWith(draftId, { cover_asset_id: cover.assetId }, 3)
    expect(synced).toMatchObject({ cover, staged: false, hadPending: true })
    expect((synced.draft as unknown as Record<string, unknown>).lock_version).toBe(4)
    expect(readStashedCover(draftId, storage)).toBeNull()

    // 云端已经回显同一资产时只清理遗留 key，不再重复 PATCH。
    writeStashedCover(draftId, cover, storage)
    const noopAgain = vi.fn()
    const already = await syncPendingCover(
      {
        id: draftId,
        lock_version: 4,
        cover_asset_id: cover.assetId,
        cover_url: cover.url,
      },
      draftId,
      4,
      { cloudEnabled: true, storage, patch: noopAgain as never },
    )
    expect(noopAgain).not.toHaveBeenCalled()
    expect(already).toMatchObject({ cover, staged: false, hadPending: true })
    expect(readStashedCover(draftId, storage)).toBeNull()
  })

  it('412 基线合并只吸收最新锁版本和基线，保留当前节点引用', () => {
    const current = {
      id: 'd-1',
      lock_version: 1,
      nodes: [{ id: 'local-node' }],
      summary: '旧摘要',
    }
    const latest = {
      id: 'd-1',
      lock_version: 2,
      nodes: [{ id: 'server-node' }],
      summary: '最新摘要',
    }
    const merged = mergeDraftBaseline(current, latest)
    expect(merged).toEqual({
      id: 'd-1',
      lock_version: 2,
      nodes: [{ id: 'local-node' }],
      summary: '最新摘要',
    })
    expect(merged.nodes).toBe(current.nodes)
    expect(current.lock_version).toBe(1)
  })
})

/* ------------------------------------------------------------------ */
/* 页面级封面状态机：切草稿并发、412、保存互斥、遗留暂存同步             */
/* ------------------------------------------------------------------ */

describe('useAuthoringCover', () => {
  it('切换草稿后旧请求不回写新草稿，也不提前解开新请求的保存锁', async () => {
    const storage = memoryStorage()
    const firstPatch = deferred<Record<string, unknown>>()
    const secondPatch = deferred<Record<string, unknown>>()
    const patch = vi.fn((draftId: string) =>
      draftId === 'd-1' ? firstPatch.promise : secondPatch.promise,
    )
    const first = draftDetail({ id: 'd-1', lock_version: 1, nodes: [{ id: 'node-1' }] })
    const second = draftDetail({ id: 'd-2', lock_version: 5, nodes: [{ id: 'node-2' }] })
    const detail = ref<RouteDraftDetail | null>(first)
    const editable = ref(true)
    const hook = useAuthoringCover({
      detail,
      editable,
      coverDeps: { cloudEnabled: true, storage, patch: patch as never },
    })

    const oldChange = hook.changeCover({ assetId: 'a-old', url: 'https://cdn.test/old.jpg' })
    expect(hook.coverSaving.value).toBe(true)
    expect(patch).toHaveBeenLastCalledWith(
      'd-1',
      { cover_asset_id: 'a-old' },
      1,
    )

    // 路由切草稿：页面调用 clear() 作废旧请求，再同步新草稿。
    hook.clear()
    detail.value = second
    hook.syncFromDetail(second)
    const newChange = hook.changeCover({ assetId: 'a-new', url: 'https://cdn.test/new.jpg' })
    expect(hook.coverSaving.value).toBe(true)
    expect(patch).toHaveBeenLastCalledWith(
      'd-2',
      { cover_asset_id: 'a-new' },
      5,
    )

    firstPatch.resolve({
      id: 'd-1',
      lock_version: 2,
      cover_asset_id: 'a-old',
      cover_url: 'https://cdn.test/old.jpg',
    })
    await oldChange
    expect(hook.coverSaving.value).toBe(true)
    expect(hook.cover.value).toEqual({ assetId: 'a-new', url: 'https://cdn.test/new.jpg' })
    expect(detail.value?.id).toBe('d-2')
    expect(detail.value?.lock_version).toBe(5)

    secondPatch.resolve({
      id: 'd-2',
      lock_version: 6,
      cover_asset_id: 'a-new',
      cover_url: 'https://cdn.test/new.jpg',
    })
    await newChange
    expect(hook.coverSaving.value).toBe(false)
    expect(hook.cover.value).toEqual({ assetId: 'a-new', url: 'https://cdn.test/new.jpg' })
    expect(hook.coverStaged.value).toBe(false)
    expect(detail.value?.lock_version).toBe(6)
    expect(detail.value?.nodes).toEqual([{ id: 'node-2' }])
    expect(readStashedCover('d-1', storage)).toBeNull()
    expect(readStashedCover('d-2', storage)).toBeNull()
  })

  it('封面保存遇到 412：只刷新 lock_version 基线、保留当前节点并回滚封面', async () => {
    const storage = memoryStorage()
    const attempted = { assetId: 'a-412', url: 'https://cdn.test/412.jpg' }
    const first = draftDetail({
      id: 'd-412',
      lock_version: 1,
      nodes: [{ id: 'local-node', title: '本地未保存' }],
      summary: '旧摘要',
    })
    const latest = draftDetail({
      id: 'd-412',
      lock_version: 2,
      nodes: [{ id: 'server-node' }],
      summary: '最新摘要',
    })
    const patch = vi.fn(async () => {
      throw new Error('412 stale')
    })
    const fetchLatest = vi.fn(async () => latest)
    const detail = ref<RouteDraftDetail | null>(first)
    const hook = useAuthoringCover({
      detail,
      editable: ref(true),
      coverDeps: { cloudEnabled: true, storage, patch: patch as never },
      fetchLatest,
      staleCheck: () => true,
      formatError: () => '不应使用的普通错误文案',
    })
    hook.syncFromDetail(first)

    await hook.changeCover(attempted)
    expect(patch).toHaveBeenCalledTimes(1)
    expect(patch).toHaveBeenCalledWith('d-412', { cover_asset_id: 'a-412' }, 1)
    expect(fetchLatest).toHaveBeenCalledWith('d-412')
    expect(hook.cover.value).toBeNull()
    expect(hook.coverStaged.value).toBe(false)
    expect(hook.coverSaving.value).toBe(false)
    expect(hook.coverError.value).toBe(COVER_CONFLICT_NOTICE)
    expect(detail.value?.id).toBe('d-412')
    expect(detail.value?.lock_version).toBe(2)
    expect(detail.value?.summary).toBe('最新摘要')
    expect(detail.value?.nodes).toEqual([{ id: 'local-node', title: '本地未保存' }])
    // 交互式 412 失败后不保留本次新封面，存储与 UI 回滚一致；刷新不会重放。
    expect(readStashedCoverEntry('d-412', storage)).toBeNull()
    const calls = patch.mock.calls.length
    const reloaded = draftDetail(latest)
    detail.value = reloaded
    hook.syncFromDetail(reloaded)
    expect(hook.cover.value).toBeNull()
    expect(hook.coverStaged.value).toBe(false)
    await hook.flushPending()
    expect(patch).toHaveBeenCalledTimes(calls)
  })

  it('云端交互式封面 PATCH 网络失败：回滚 UI、不留新暂存，刷新不重放', async () => {
    const storage = memoryStorage()
    const initial = draftDetail({
      id: 'd-net',
      lock_version: 2,
      cover_asset_id: 'a-old',
      cover_url: 'https://cdn.test/old.jpg',
      nodes: [{ id: 'keep-me' }],
    })
    const attempted = { assetId: 'a-new', url: 'https://cdn.test/new.jpg' }
    const patch = vi.fn(async () => {
      throw new Error('网络失败')
    })
    const detail = ref<RouteDraftDetail | null>(initial)
    const hook = useAuthoringCover({
      detail,
      editable: ref(true),
      coverDeps: { cloudEnabled: true, storage, patch: patch as never },
      formatError: (error) => (error instanceof Error ? error.message : '未知错误'),
    })
    hook.syncFromDetail(initial)

    await hook.changeCover(attempted)
    expect(hook.cover.value).toEqual({
      assetId: 'a-old',
      url: 'https://cdn.test/old.jpg',
    })
    expect(hook.coverStaged.value).toBe(false)
    expect(hook.coverManualSync.value).toBe(false)
    expect(hook.coverNotice.value).toBe('')
    expect(hook.coverError.value).toBe('网络失败')
    expect(readStashedCoverEntry('d-net', storage)).toBeNull()

    const calls = patch.mock.calls.length
    const reloaded = draftDetail(initial)
    detail.value = reloaded
    hook.syncFromDetail(reloaded)
    expect(hook.cover.value).toEqual({
      assetId: 'a-old',
      url: 'https://cdn.test/old.jpg',
    })
    await hook.flushPending()
    expect(patch).toHaveBeenCalledTimes(calls)
  })

  it('其他保存进行中时封面操作直接让路，不 PATCH 也不占用保存锁', async () => {
    const storage = memoryStorage()
    const patch = vi.fn(async () => ({}))
    const initial = draftDetail({ id: 'd-busy' })
    const detail = ref<RouteDraftDetail | null>(initial)
    const hook = useAuthoringCover({
      detail,
      editable: ref(true),
      isOtherSaving: () => true,
      coverDeps: { cloudEnabled: true, storage, patch: patch as never },
    })
    hook.syncFromDetail(initial)

    await hook.changeCover({ assetId: 'a-busy', url: 'https://cdn.test/busy.jpg' })
    expect(patch).not.toHaveBeenCalled()
    expect(hook.coverSaving.value).toBe(false)
    expect(hook.cover.value).toBeNull()
    expect(storage.values.size).toBe(0)
  })

  it('flushPending：云端用当前 lock_version 一次性 PATCH 遗留暂存，成功后清理并更新基线', async () => {
    const storage = memoryStorage()
    const cover = { assetId: 'a-pending', url: 'https://cdn.test/pending.jpg' }
    writeStashedCover('d-pending', cover, storage)
    const initial = draftDetail({
      id: 'd-pending',
      lock_version: 7,
      nodes: [{ id: 'keep-me' }],
      cover_asset_id: null,
      cover_url: null,
    })
    const detail = ref<RouteDraftDetail | null>(initial)
    const patch = vi.fn(async () => ({
      id: 'd-pending',
      lock_version: 8,
      cover_asset_id: cover.assetId,
      cover_url: cover.url,
    }))
    const hook = useAuthoringCover({
      detail,
      editable: ref(true),
      coverDeps: { cloudEnabled: true, storage, patch: patch as never },
    })
    hook.syncFromDetail(initial)
    expect(hook.cover.value).toEqual(cover)
    expect(hook.coverStaged.value).toBe(true)
    expect(hook.coverNotice.value).toBe(COVER_PENDING_SYNC_NOTICE)

    await hook.flushPending()
    expect(patch).toHaveBeenCalledTimes(1)
    expect(patch).toHaveBeenCalledWith('d-pending', { cover_asset_id: 'a-pending' }, 7)
    expect(hook.cover.value).toEqual(cover)
    expect(hook.coverStaged.value).toBe(false)
    expect(hook.coverNotice.value).toBe('')
    expect(hook.coverSaving.value).toBe(false)
    expect(detail.value?.lock_version).toBe(8)
    expect(detail.value?.nodes).toEqual([{ id: 'keep-me' }])
    expect(storage.values.size).toBe(0)
  })

  it('flushPending：legacy 迁移失败后降级 manual，刷新不自动重放，显式重试才 PATCH', async () => {
    const storage = memoryStorage()
    const cover = { assetId: 'a-fail', url: 'https://cdn.test/fail-sync.jpg' }
    writeStashedCover('d-pending', cover, storage)
    const initial = draftDetail({ id: 'd-pending', lock_version: 3 })
    const detail = ref<RouteDraftDetail | null>(initial)
    let attempt = 0
    const patch = vi.fn(async () => {
      attempt += 1
      if (attempt === 1) throw new Error('同步网络中断')
      return {
        id: 'd-pending',
        lock_version: 4,
        cover_asset_id: cover.assetId,
        cover_url: cover.url,
      }
    })
    const hook = useAuthoringCover({
      detail,
      editable: ref(true),
      coverDeps: { cloudEnabled: true, storage, patch: patch as never },
      staleCheck: () => false,
      formatError: (error) => (error instanceof Error ? error.message : '未知错误'),
    })
    hook.syncFromDetail(initial)

    await hook.flushPending()
    expect(patch).toHaveBeenCalledTimes(1)
    expect(hook.cover.value).toEqual(cover)
    expect(hook.coverStaged.value).toBe(true)
    expect(hook.coverManualSync.value).toBe(true)
    expect(hook.coverNotice.value).toBe(COVER_MANUAL_SYNC_NOTICE)
    expect(hook.coverError.value).toBe('同步网络中断')
    expect(hook.coverSaving.value).toBe(false)
    expect(readStashedCoverEntry('d-pending', storage)).toEqual({
      cover,
      source: 'manual',
    })

    // 模拟刷新：manual 暂存只展示，不再自动发 PATCH。
    hook.syncFromDetail(initial)
    expect(hook.coverManualSync.value).toBe(true)
    await hook.flushPending()
    expect(patch).toHaveBeenCalledTimes(1)

    // 只有用户显式重试才重新 PATCH，成功后清理暂存。
    await hook.retryPendingSync()
    expect(patch).toHaveBeenCalledTimes(2)
    expect(patch).toHaveBeenLastCalledWith(
      'd-pending',
      { cover_asset_id: 'a-fail' },
      3,
    )
    expect(hook.coverStaged.value).toBe(false)
    expect(hook.coverManualSync.value).toBe(false)
    expect(hook.coverNotice.value).toBe('')
    expect(detail.value?.lock_version).toBe(4)
    expect(readStashedCoverEntry('d-pending', storage)).toBeNull()
  })

  it('flushPending：legacy 迁移遇 412 后降级 manual，刷新不重放，重试使用最新锁版本', async () => {
    const storage = memoryStorage()
    const cover = { assetId: 'a-412-sync', url: 'https://cdn.test/412-sync.jpg' }
    writeStashedCover('d-412-sync', cover, storage)
    const initial = draftDetail({
      id: 'd-412-sync',
      lock_version: 3,
      nodes: [{ id: 'local-node' }],
    })
    const latest = draftDetail({
      id: 'd-412-sync',
      lock_version: 5,
      cover_asset_id: 'a-server',
      cover_url: 'https://cdn.test/server.jpg',
      nodes: [{ id: 'server-node' }],
    })
    const detail = ref<RouteDraftDetail | null>(initial)
    let attempt = 0
    const patch = vi.fn(async () => {
      attempt += 1
      if (attempt === 1) throw new Error('412 stale')
      return {
        id: 'd-412-sync',
        lock_version: 6,
        cover_asset_id: cover.assetId,
        cover_url: cover.url,
      }
    })
    const fetchLatest = vi.fn(async () => latest)
    const hook = useAuthoringCover({
      detail,
      editable: ref(true),
      coverDeps: { cloudEnabled: true, storage, patch: patch as never },
      fetchLatest,
      staleCheck: () => true,
      formatError: () => '不应使用的普通错误文案',
    })
    hook.syncFromDetail(initial)

    await hook.flushPending()
    expect(patch).toHaveBeenCalledTimes(1)
    expect(patch).toHaveBeenCalledWith(
      'd-412-sync',
      { cover_asset_id: 'a-412-sync' },
      3,
    )
    expect(fetchLatest).toHaveBeenCalledWith('d-412-sync')
    expect(hook.coverManualSync.value).toBe(true)
    expect(hook.coverNotice.value).toBe(COVER_MANUAL_SYNC_NOTICE)
    expect(hook.coverError.value).toBe(COVER_CONFLICT_NOTICE)
    expect(detail.value?.lock_version).toBe(5)
    expect(detail.value?.nodes).toEqual([{ id: 'local-node' }])
    expect(readStashedCoverEntry('d-412-sync', storage)).toEqual({
      cover,
      source: 'manual',
    })

    // 刷新后即使拿到最新的服务端封面，也不能自动重放本地暂存。
    hook.syncFromDetail(detail.value as RouteDraftDetail)
    expect(hook.cover.value).toEqual(cover)
    expect(hook.coverManualSync.value).toBe(true)
    await hook.flushPending()
    expect(patch).toHaveBeenCalledTimes(1)

    await hook.retryPendingSync()
    expect(patch).toHaveBeenCalledTimes(2)
    expect(patch).toHaveBeenLastCalledWith(
      'd-412-sync',
      { cover_asset_id: 'a-412-sync' },
      5,
    )
    expect(hook.coverStaged.value).toBe(false)
    expect(hook.coverManualSync.value).toBe(false)
    expect(detail.value?.lock_version).toBe(6)
    expect(detail.value?.nodes).toEqual([{ id: 'local-node' }])
    expect(readStashedCoverEntry('d-412-sync', storage)).toBeNull()
  })

  it('flushPending：非云端模式或其他保存进行中时不发 PATCH', async () => {
    const cover = { assetId: 'a-noop', url: 'https://cdn.test/noop.jpg' }
    const storageOff = memoryStorage()
    writeStashedCover('d-off', cover, storageOff)
    const patchOff = vi.fn(async () => ({}))
    const detailOff = ref<RouteDraftDetail | null>(draftDetail({ id: 'd-off' }))
    const hookOff = useAuthoringCover({
      detail: detailOff,
      editable: ref(true),
      coverDeps: { cloudEnabled: false, storage: storageOff, patch: patchOff as never },
    })
    await hookOff.flushPending()
    expect(patchOff).not.toHaveBeenCalled()
    expect(hookOff.coverSaving.value).toBe(false)

    const storageBusy = memoryStorage()
    writeStashedCover('d-guard', cover, storageBusy)
    const patchBusy = vi.fn(async () => ({}))
    const detailBusy = ref<RouteDraftDetail | null>(draftDetail({ id: 'd-guard' }))
    const hookBusy = useAuthoringCover({
      detail: detailBusy,
      editable: ref(true),
      isOtherSaving: () => true,
      coverDeps: { cloudEnabled: true, storage: storageBusy, patch: patchBusy as never },
    })
    await hookBusy.flushPending()
    expect(patchBusy).not.toHaveBeenCalled()
    expect(hookBusy.coverSaving.value).toBe(false)
    expect(readStashedCover('d-guard', storageBusy)).toEqual(cover)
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

  it('损坏的 mock 封面存储安全回退，坏条目忽略且有效条目保留', () => {
    writeItem(MOCK_COVERS_KEY, '{oops')
    expect(readMockDraftCover('d-001')).toBeNull()

    writeItem(
      MOCK_COVERS_KEY,
      JSON.stringify({
        bad: 'oops',
        partial: { cover_asset_id: 'only-id' },
        good: {
          cover_asset_id: 'a-good',
          cover_url: 'https://cdn.test/good.jpg',
        },
      }),
    )
    expect(readMockDraftCover('bad')).toBeNull()
    expect(readMockDraftCover('partial')).toBeNull()
    expect(readMockDraftCover('good')).toEqual({
      cover_asset_id: 'a-good',
      cover_url: 'https://cdn.test/good.jpg',
    })
  })

  it('媒体仍被草稿引用时 DELETE 返回 409 MEDIA_IN_USE，解绑后可删', async () => {
    const intent = await handleMock<JsonRecord>(
      'POST',
      '/media/intent',
      emptyQuery(),
      { filename: 'in-use.png', mime: 'image/png', size: 2048 },
      TOKEN,
    )
    const assetId = String(intent.asset_id)
    await handleMock('POST', `/media/${assetId}/complete`, emptyQuery(), {}, TOKEN)
    await handleMock('GET', `/media/${assetId}`, emptyQuery(), undefined, TOKEN)
    const clean = await handleMock<JsonRecord>(
      'GET',
      `/media/${assetId}`,
      emptyQuery(),
      undefined,
      TOKEN,
    )
    expect(clean.scan_state).toBe('clean')

    await handleMock(
      'PATCH',
      '/route-drafts/d-001',
      emptyQuery(),
      { cover_asset_id: assetId },
      TOKEN,
    )

    await expect(
      handleMock('DELETE', `/media/${assetId}`, emptyQuery(), undefined, TOKEN),
    ).rejects.toMatchObject({
      status: 409,
      code: 'MEDIA_IN_USE',
      message: '媒体仍被草稿引用，不能删除',
    })
    expect(getMockMediaSnapshot(assetId)?.scan_state).toBe('clean')

    await handleMock(
      'PATCH',
      '/route-drafts/d-001',
      emptyQuery(),
      { cover_asset_id: null },
      TOKEN,
    )
    await handleMock('DELETE', `/media/${assetId}`, emptyQuery(), undefined, TOKEN)
    expect(getMockMediaSnapshot(assetId)).toBeNull()
    await expect(
      handleMock('GET', `/media/${assetId}`, emptyQuery(), undefined, TOKEN),
    ).rejects.toMatchObject({ status: 404, code: 'MEDIA_NOT_FOUND' })
  })
})

/* ------------------------------------------------------------------ */
/* MediaUploader 组件（SSR）：可编辑性与无障碍属性                       */
/* ------------------------------------------------------------------ */

describe('MediaUploader 组件（SSR）', () => {
  it('不可编辑时隐藏上传/更换/移除，保留 aria-live、标题关联和文件类型限制', async () => {
    const MediaUploader = (await import('./MediaUploader.vue')).default
    const html = await renderToString(
      createSSRApp({ render: () => h(MediaUploader, { editable: false }) }),
    )

    expect(html).toContain('尚未设置路线封面')
    expect(html).toContain('未设置路线封面')
    expect(html).toContain('role="status"')
    expect(html).toContain('aria-live="polite"')
    expect(html).toContain('accept="image/jpeg,image/png,image/webp"')
    expect(html).toContain('aria-labelledby=')
    const hiddenInput = html.match(/<input[^>]*class="cover-file"[^>]*>/)?.[0] ?? ''
    expect(hiddenInput).toContain('disabled')
    expect(html.includes('上传封面')).toBe(false)
    expect(html.includes('更换封面')).toBe(false)
    expect(html.includes('移除封面')).toBe(false)
  })

  it('可编辑时展示上传/更换/移除入口，并渲染已有封面预览', async () => {
    const MediaUploader = (await import('./MediaUploader.vue')).default
    const emptyHtml = await renderToString(
      createSSRApp({ render: () => h(MediaUploader, { editable: true }) }),
    )
    expect(emptyHtml).toContain('上传封面')
    const editableInput = emptyHtml.match(/<input[^>]*class="cover-file"[^>]*>/)?.[0] ?? ''
    expect(editableInput).not.toBe('')
    expect(editableInput).not.toContain('disabled')

    const modelValue = { assetId: 'a-1', url: 'https://cdn.test/a-1.jpg' }
    const html = await renderToString(
      createSSRApp({ render: () => h(MediaUploader, { editable: true, modelValue }) }),
    )
    expect(html).toContain('更换封面')
    expect(html).toContain('移除封面')
    expect(html).toContain('src="https://cdn.test/a-1.jpg"')
    expect(html).toContain('alt="路线封面"')
    expect(html).toContain('已设置路线封面')
    expect(html.includes('上传封面')).toBe(false)
  })

  it('多实例的标题 id 不重复（useId）', async () => {
    const MediaUploader = (await import('./MediaUploader.vue')).default
    const html = await renderToString(
      createSSRApp({
        render: () => h('div', [h(MediaUploader), h(MediaUploader)]),
      }),
    )
    const labelled = [...html.matchAll(/aria-labelledby="([^"]+)"/g)].map((match) => match[1])
    expect(labelled.length).toBe(2)
    expect(labelled[0]).toBeTruthy()
    expect(labelled[0] === labelled[1]).toBe(false)
    expect(html).toContain(`id="${labelled[0]}"`)
    expect(html).toContain(`id="${labelled[1]}"`)
  })
});
