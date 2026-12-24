import { computed, getCurrentInstance, onBeforeUnmount, ref } from 'vue'

import { errorMessage } from '@/api/adapters'
import { fetchMediaAsset } from '@/api/endpoints'
import { safeUuid } from '@/shared/uuid'

import {
  MEDIA_FAILED_MESSAGE,
  MEDIA_REJECTED_MESSAGE,
  MEDIA_TIMEOUT_MESSAGE,
  MEDIA_URL_MISSING_MESSAGE,
  isAbortError,
  pollMediaAsset,
  uploadMedia,
  validateMediaFile,
  type MediaUploadState,
  type PollMediaOptions,
  type PollMediaResult,
  type UploadMediaOptions,
  type UploadMediaResult,
} from './media-client'

export interface UseMediaUploadOptions {
  maxBytes?: number
  pollIntervalMs?: number
  pollMaxAttempts?: number
  /** 测试注入点：整体替换 uploadMedia；正常页面不要传。 */
  uploader?: (options: UploadMediaOptions) => Promise<UploadMediaResult>
  /** 测试注入点：替换单次刷新状态的轮询；正常页面不要传。 */
  poller?: (options: PollMediaOptions) => Promise<PollMediaResult>
  fetchAsset?: PollMediaOptions['fetchAsset']
  sleep?: PollMediaOptions['sleep']
}

export function useMediaUpload(options: UseMediaUploadOptions = {}) {
  const uploader = options.uploader ?? uploadMedia
  const fetchAsset = options.fetchAsset ?? fetchMediaAsset
  const poller = options.poller ?? pollMediaAsset

  const state = ref<MediaUploadState>('idle')
  const progress = ref(0)
  const error = ref('')
  const assetId = ref('')
  const assetUrl = ref('')
  const previewUrl = ref('')
  const lastFile = ref<File | null>(null)
  const idempotencyKey = ref('')

  let controller: AbortController | null = null
  let seq = 0

  const busy = computed(() => state.value === 'uploading' || state.value === 'scanning')
  const displayUrl = computed(() => previewUrl.value || assetUrl.value)
  const statusText = computed(() => {
    switch (state.value) {
      case 'uploading':
        return `上传中 ${progress.value}%`
      case 'scanning':
        return '安全扫描中，请稍候…'
      case 'clean':
        return '图片已通过安全检查，请设为封面'
      case 'rejected':
      case 'timeout':
      case 'failed':
        return error.value
      default:
        return '未设置路线封面'
    }
  })

  function releasePreview(): void {
    if (!previewUrl.value) return
    try {
      URL.revokeObjectURL(previewUrl.value)
    } catch {
      // SSR/Node 或环境未实现，无可释放的对象 URL。
    }
    previewUrl.value = ''
  }

  function clampPercent(percent: number): number {
    if (!Number.isFinite(percent)) return 0
    return Math.min(100, Math.max(0, Math.round(percent)))
  }

  function applyPoll(result: PollMediaResult): void {
    if (result.outcome === 'clean') {
      if (!result.asset?.url) {
        // 已通过扫描却没有访问地址：刷新状态解决不了，只能重新上传。
        state.value = 'failed'
        assetUrl.value = ''
        error.value = MEDIA_URL_MISSING_MESSAGE
        return
      }
      state.value = 'clean'
      assetUrl.value = result.asset.url
      error.value = ''
      return
    }
    if (result.outcome === 'rejected') {
      state.value = 'rejected'
      assetUrl.value = ''
      error.value = MEDIA_REJECTED_MESSAGE
      return
    }
    state.value = 'timeout'
    assetUrl.value = ''
    error.value = MEDIA_TIMEOUT_MESSAGE
  }

  async function runFile(file: File): Promise<void> {
    const mySeq = seq
    const signal = controller?.signal
    try {
      const result = await uploader({
        file,
        signal,
        idempotencyKey: idempotencyKey.value,
        pollIntervalMs: options.pollIntervalMs,
        pollMaxAttempts: options.pollMaxAttempts,
        fetchAsset,
        sleep: options.sleep,
        onProgress: (percent) => {
          if (seq !== mySeq) return
          progress.value = clampPercent(percent)
        },
        onPhase: (phase) => {
          if (seq !== mySeq) return
          state.value = phase
        },
        onAssetId: (id) => {
          if (seq !== mySeq) return
          assetId.value = id
        },
      })
      if (seq !== mySeq) return
      assetId.value = result.assetId
      progress.value = 100
      if (result.state === 'clean') {
        if (!result.url) {
          state.value = 'failed'
          assetUrl.value = ''
          error.value = MEDIA_URL_MISSING_MESSAGE
          return
        }
        state.value = 'clean'
        assetUrl.value = result.url
        error.value = ''
      } else if (result.state === 'rejected') {
        state.value = 'rejected'
        assetUrl.value = ''
        error.value = result.message || MEDIA_REJECTED_MESSAGE
      } else {
        state.value = 'timeout'
        assetUrl.value = ''
        error.value = result.message || MEDIA_TIMEOUT_MESSAGE
      }
    } catch (err) {
      if (seq !== mySeq) return
      if (isAbortError(err)) {
        // 只有非主动换图/重置触发的 AbortSignal 才会走到这里，回到可重新选择的状态。
        state.value = 'idle'
        return
      }
      state.value = 'failed'
      error.value = errorMessage(err, MEDIA_FAILED_MESSAGE)
    }
  }

  async function selectFile(file: File): Promise<void> {
    seq += 1
    const mySeq = seq
    controller?.abort()
    controller = new AbortController()
    releasePreview()
    assetId.value = ''
    assetUrl.value = ''
    error.value = ''
    progress.value = 0

    const invalid = validateMediaFile(file, { maxBytes: options.maxBytes })
    if (invalid) {
      lastFile.value = null
      idempotencyKey.value = ''
      state.value = 'failed'
      error.value = invalid
      return
    }

    lastFile.value = file
    // 同一文件的重试复用这把幂等键，换图才换新 key。
    idempotencyKey.value = safeUuid()
    try {
      if (typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
        previewUrl.value = URL.createObjectURL(file)
      }
    } catch {
      previewUrl.value = ''
    }
    state.value = 'uploading'
    if (seq !== mySeq) return
    await runFile(file)
  }

  async function retry(): Promise<void> {
    if (busy.value || !lastFile.value) return
    seq += 1
    const mySeq = seq
    controller?.abort()
    controller = new AbortController()
    assetId.value = ''
    assetUrl.value = ''
    error.value = ''
    progress.value = 0
    state.value = 'uploading'
    if (seq !== mySeq) return
    // 不重新 createObjectURL，也不更换 idempotencyKey。
    await runFile(lastFile.value)
  }

  async function refreshStatus(): Promise<void> {
    if (busy.value || !assetId.value) return
    seq += 1
    const mySeq = seq
    controller?.abort()
    controller = new AbortController()
    state.value = 'scanning'
    error.value = ''
    try {
      const result = await poller({
        mediaId: assetId.value,
        fetchAsset,
        intervalMs: 0,
        maxAttempts: 1,
        signal: controller.signal,
        sleep: options.sleep,
      })
      if (seq !== mySeq) return
      applyPoll(result)
    } catch (err) {
      if (seq !== mySeq) return
      if (isAbortError(err)) {
        state.value = 'timeout'
        return
      }
      // 刷新失败仍保留「刷新状态 / 重新上传」入口，不把用户卡死在 scanning。
      state.value = 'timeout'
      error.value = errorMessage(err, MEDIA_TIMEOUT_MESSAGE)
    }
  }

  function reset(): void {
    seq += 1
    controller?.abort()
    controller = null
    releasePreview()
    lastFile.value = null
    idempotencyKey.value = ''
    state.value = 'idle'
    progress.value = 0
    error.value = ''
    assetId.value = ''
    assetUrl.value = ''
  }

  function dispose(): void {
    reset()
  }

  if (getCurrentInstance()) {
    onBeforeUnmount(dispose)
  }

  return {
    state,
    progress,
    error,
    assetId,
    assetUrl,
    previewUrl,
    displayUrl,
    busy,
    statusText,
    lastFile,
    idempotencyKey,
    selectFile,
    retry,
    refreshStatus,
    reset,
    dispose,
  }
}
