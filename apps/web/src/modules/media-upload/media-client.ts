/**
 * 媒体上传客户端：/media/intent → 预签名直传（XMLHttpRequest，可看进度/可取消）
 * → /media/{id}/complete → 轮询扫描状态。
 *
 * 页面和组件只通过 useMediaUpload 使用这里的状态机；本文件保持无 Vue 依赖，方便单测。
 */
import {
  completeMediaUpload,
  createMediaIntent,
  fetchMediaAsset,
  type MediaIntentInput,
} from '@/api/endpoints'
import type { Schemas } from '@/api/types'

export const MEDIA_ACCEPTED_MIME = ['image/jpeg', 'image/png', 'image/webp'] as const
export const MEDIA_MAX_BYTES = 10 * 1024 * 1024
export const MEDIA_POLL_INTERVAL_MS = 1000
export const MEDIA_POLL_MAX_ATTEMPTS = 30

export const MEDIA_REJECTED_MESSAGE = '图片未通过安全检查，请更换正常实拍照片重试'
export const MEDIA_TIMEOUT_MESSAGE = '安全扫描耗时较长，请稍后刷新状态或重新上传'
export const MEDIA_FAILED_MESSAGE = '图片上传失败，请稍后重试'
export const MEDIA_URL_MISSING_MESSAGE = '上传结果缺少访问地址，请重新上传'
export const MEDIA_UPLOAD_TIMEOUT_MS = 60_000

export type MediaUploadState =
  | 'idle'
  | 'uploading'
  | 'scanning'
  | 'clean'
  | 'rejected'
  | 'timeout'
  | 'failed'

export interface UploadedMedia {
  assetId: string
  url: string
}

export interface MediaFileLike {
  name?: string
  type: string
  size: number
}

export interface ValidateMediaOptions {
  maxBytes?: number
}

function formatLimit(bytes: number): string {
  const mb = bytes / (1024 * 1024)
  return Number.isInteger(mb) ? `${mb}MB` : `${mb.toFixed(1)}MB`
}

/** 返回 null 表示通过；否则返回可直接展示的中文提示。不合规文件不会发出任何请求。 */
export function validateMediaFile(
  file: MediaFileLike,
  options: ValidateMediaOptions = {},
): string | null {
  const maxBytes = options.maxBytes ?? MEDIA_MAX_BYTES
  if (!(MEDIA_ACCEPTED_MIME as readonly string[]).includes(file.type)) {
    return '仅支持 JPEG、PNG、WebP 格式的图片'
  }
  if (!Number.isFinite(file.size) || file.size <= 0) {
    return '图片文件为空，请重新选择'
  }
  if (file.size > maxBytes) {
    return `图片大小不能超过 ${formatLimit(maxBytes)}`
  }
  return null
}

export class MediaUploadAbortedError extends Error {
  constructor() {
    super('上传已取消')
    this.name = 'AbortError'
  }
}

export class MediaUploadError extends Error {
  constructor(
    message: string,
    readonly code: string = 'MEDIA_UPLOAD_FAILED',
  ) {
    super(message)
    this.name = 'MediaUploadError'
  }
}

export function isAbortError(error: unknown): boolean {
  if (error instanceof MediaUploadAbortedError) return true
  if (error instanceof Error && error.name === 'AbortError') return true
  return (
    !!error &&
    typeof error === 'object' &&
    (error as { code?: unknown }).code === 'ABORTED'
  )
}

export function abortableSleep(ms: number, signal?: AbortSignal): Promise<void> {
  if (signal?.aborted) return Promise.reject(new MediaUploadAbortedError())
  return new Promise<void>((resolve, reject) => {
    let timer: ReturnType<typeof setTimeout> | undefined
    const cleanup = (): void => {
      if (timer !== undefined) clearTimeout(timer)
      signal?.removeEventListener('abort', onAbort)
    }
    const onAbort = (): void => {
      cleanup()
      reject(new MediaUploadAbortedError())
    }
    timer = setTimeout(() => {
      cleanup()
      resolve()
    }, ms)
    signal?.addEventListener('abort', onAbort, { once: true })
  })
}

export interface UploadRequest {
  uploadUrl: string
  /** 预签名表单字段：必须全部原样 append，最后再 append file。 */
  fields: Record<string, string>
  file: Blob
  signal?: AbortSignal
  onProgress?: (percent: number) => void
  /** 直传超时（毫秒）；默认 MEDIA_UPLOAD_TIMEOUT_MS。 */
  timeoutMs?: number
}

/** 预签名地址是对象存储，不走 shared/api（它只封装 JSON API）。 */
export function uploadMultipartXhr(input: UploadRequest): Promise<void> {
  return new Promise<void>((resolve, reject) => {
    if (input.signal?.aborted) {
      reject(new MediaUploadAbortedError())
      return
    }
    let xhr: XMLHttpRequest
    try {
      xhr = new XMLHttpRequest()
    } catch {
      reject(new MediaUploadError(MEDIA_FAILED_MESSAGE, 'MEDIA_UPLOAD_FAILED'))
      return
    }

    let settled = false
    const cleanup = (): void => {
      xhr.upload.onprogress = null
      xhr.onload = null
      xhr.onerror = null
      xhr.onabort = null
      xhr.ontimeout = null
      input.signal?.removeEventListener('abort', onAbort)
    }
    const finish = (action: () => void): void => {
      if (settled) return
      settled = true
      cleanup()
      action()
    }
    const onAbort = (): void => {
      try {
        xhr.abort()
      } catch {
        // abort 失败也必须结束等待，否则 Promise 和监听器会一起泄漏。
      }
      finish(() => reject(new MediaUploadAbortedError()))
    }

    try {
      const form = new FormData()
      for (const [key, value] of Object.entries(input.fields)) form.append(key, value)
      form.append('file', input.file)

      xhr.upload.onprogress = (event: ProgressEvent): void => {
        if (!event.lengthComputable || event.total <= 0) return
        input.onProgress?.(Math.min(100, Math.round((event.loaded / event.total) * 100)))
      }
      xhr.onload = (): void => {
        if (xhr.status === 200 || xhr.status === 201 || xhr.status === 204) {
          input.onProgress?.(100)
          finish(() => resolve())
          return
        }
        finish(() =>
          reject(new MediaUploadError(`上传失败（${xhr.status}）`, 'MEDIA_UPLOAD_FAILED')),
        )
      }
      xhr.onerror = (): void => {
        finish(() =>
          reject(new MediaUploadError('网络异常，图片上传失败', 'MEDIA_UPLOAD_FAILED')),
        )
      }
      xhr.ontimeout = (): void => {
        finish(() =>
          reject(new MediaUploadError('图片上传超时，请重试', 'MEDIA_UPLOAD_TIMEOUT')),
        )
      }
      xhr.onabort = (): void => {
        finish(() => reject(new MediaUploadAbortedError()))
      }
      input.signal?.addEventListener('abort', onAbort, { once: true })
      if (input.signal?.aborted) {
        onAbort()
        return
      }
      xhr.open('POST', input.uploadUrl)
      const timeoutMs = input.timeoutMs ?? MEDIA_UPLOAD_TIMEOUT_MS
      if (timeoutMs > 0) xhr.timeout = timeoutMs
      xhr.send(form)
    } catch {
      finish(() => reject(new MediaUploadError(MEDIA_FAILED_MESSAGE, 'MEDIA_UPLOAD_FAILED')))
    }
  })
}

export interface SimulateMockUploadOptions {
  signal?: AbortSignal
  onProgress?: (percent: number) => void
  stepMs?: number
  steps?: number
}

/** Mock 模式没有对象存储，用分步进度模拟预签名直传，保留取消能力。 */
export async function simulateMockUpload(options: SimulateMockUploadOptions = {}): Promise<void> {
  const steps = Math.max(1, options.steps ?? 4)
  const stepMs = options.stepMs ?? 90
  options.onProgress?.(0)
  for (let step = 1; step <= steps; step += 1) {
    await abortableSleep(stepMs, options.signal)
    options.onProgress?.(Math.round((step / steps) * 100))
  }
}

export type PollMediaOutcome = 'clean' | 'rejected' | 'timeout'

export interface PollMediaResult {
  outcome: PollMediaOutcome
  asset: Schemas['MediaAsset'] | null
  attempts: number
}

export interface PollMediaOptions {
  mediaId: string
  fetchAsset: (mediaId: string, signal?: AbortSignal) => Promise<Schemas['MediaAsset']>
  intervalMs?: number
  maxAttempts?: number
  signal?: AbortSignal
  onAsset?: (asset: Schemas['MediaAsset']) => void
  sleep?: (ms: number, signal?: AbortSignal) => Promise<void>
}

export async function pollMediaAsset(options: PollMediaOptions): Promise<PollMediaResult> {
  const intervalMs = options.intervalMs ?? MEDIA_POLL_INTERVAL_MS
  const maxAttempts = Math.max(1, options.maxAttempts ?? MEDIA_POLL_MAX_ATTEMPTS)
  const sleep = options.sleep ?? abortableSleep
  let asset: Schemas['MediaAsset'] | null = null

  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    await sleep(intervalMs, options.signal)
    if (options.signal?.aborted) throw new MediaUploadAbortedError()
    asset = await options.fetchAsset(options.mediaId, options.signal)
    options.onAsset?.(asset)
    if (asset.scan_state === 'clean') return { outcome: 'clean', asset, attempts: attempt }
    if (asset.scan_state === 'rejected') return { outcome: 'rejected', asset, attempts: attempt }
  }
  return { outcome: 'timeout', asset, attempts: maxAttempts }
}

export interface UploadMediaDeps {
  createIntent?: (
    input: MediaIntentInput,
    idempotencyKey?: string,
  ) => Promise<Schemas['MediaIntent']>
  complete?: (mediaId: string) => Promise<Schemas['MediaAsset']>
  fetchAsset?: (mediaId: string, signal?: AbortSignal) => Promise<Schemas['MediaAsset']>
  upload?: (input: UploadRequest) => Promise<void>
  sleep?: (ms: number, signal?: AbortSignal) => Promise<void>
}

export interface UploadMediaOptions extends UploadMediaDeps {
  file: File
  signal?: AbortSignal
  idempotencyKey?: string
  pollIntervalMs?: number
  pollMaxAttempts?: number
  /** 预签名直传超时（毫秒）；不传使用 MEDIA_UPLOAD_TIMEOUT_MS。 */
  uploadTimeoutMs?: number
  onProgress?: (percent: number) => void
  onPhase?: (phase: 'uploading' | 'scanning') => void
  onAssetId?: (assetId: string) => void
  onAsset?: (asset: Schemas['MediaAsset']) => void
}

export type UploadMediaResult =
  | { state: 'clean'; assetId: string; asset: Schemas['MediaAsset']; url: string }
  | {
      state: 'rejected'
      assetId: string
      asset: Schemas['MediaAsset'] | null
      message: string
    }
  | {
      state: 'timeout'
      assetId: string
      asset: Schemas['MediaAsset'] | null
      message: string
    }

function throwIfAborted(signal?: AbortSignal): void {
  if (signal?.aborted) throw new MediaUploadAbortedError()
}

function stringifyFields(fields: Record<string, unknown> | undefined): Record<string, string> {
  const result: Record<string, string> = {}
  for (const [key, value] of Object.entries(fields ?? {})) {
    if (value === null || value === undefined) continue
    result[key] = typeof value === 'string' ? value : String(value)
  }
  return result
}

export async function uploadMedia(options: UploadMediaOptions): Promise<UploadMediaResult> {
  const invalid = validateMediaFile(options.file)
  if (invalid) throw new MediaUploadError(invalid, 'INVALID_MEDIA')

  const createIntent = options.createIntent ?? createMediaIntent
  const complete = options.complete ?? completeMediaUpload
  const fetchAsset = options.fetchAsset ?? fetchMediaAsset
  const upload = options.upload ?? uploadMultipartXhr
  const sleep = options.sleep ?? abortableSleep

  throwIfAborted(options.signal)
  const intent = await createIntent(
    {
      filename: options.file.name,
      mime: options.file.type as MediaIntentInput['mime'],
      size: options.file.size,
    },
    options.idempotencyKey,
  )
  const assetId = intent.asset_id ?? ''
  const uploadUrl = intent.upload_url ?? ''
  if (!assetId || !uploadUrl) {
    throw new MediaUploadError('上传服务返回异常，请稍后重试', 'MEDIA_INTENT_INVALID')
  }
  options.onAssetId?.(assetId)
  throwIfAborted(options.signal)

  options.onPhase?.('uploading')
  const fields = stringifyFields(intent.fields)
  if (uploadUrl.startsWith('mock://') && !options.upload) {
    await simulateMockUpload({ signal: options.signal, onProgress: options.onProgress })
  } else {
    await upload({
      uploadUrl,
      fields,
      file: options.file,
      signal: options.signal,
      timeoutMs: options.uploadTimeoutMs,
      onProgress: options.onProgress,
    })
  }
  options.onProgress?.(100)
  throwIfAborted(options.signal)

  options.onPhase?.('scanning')
  await complete(assetId)
  throwIfAborted(options.signal)

  const polled = await pollMediaAsset({
    mediaId: assetId,
    fetchAsset,
    intervalMs: options.pollIntervalMs,
    maxAttempts: options.pollMaxAttempts,
    signal: options.signal,
    onAsset: options.onAsset,
    sleep,
  })

  if (polled.outcome === 'clean') {
    const url = polled.asset?.url ?? ''
    if (!url) {
      throw new MediaUploadError(MEDIA_URL_MISSING_MESSAGE, 'MEDIA_URL_MISSING')
    }
    return { state: 'clean', assetId, asset: polled.asset as Schemas['MediaAsset'], url }
  }
  if (polled.outcome === 'rejected') {
    return {
      state: 'rejected',
      assetId,
      asset: polled.asset,
      message: MEDIA_REJECTED_MESSAGE,
    }
  }
  return {
    state: 'timeout',
    assetId,
    asset: polled.asset,
    message: MEDIA_TIMEOUT_MESSAGE,
  }
}
