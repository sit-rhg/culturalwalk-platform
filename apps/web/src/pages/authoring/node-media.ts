/**
 * 节点实拍图：解析媒体访问地址、占位卡与上传状态口径。
 * 页面只读这里的结果，任何占位/失败分支都不得回写或删除节点上的 media_asset_ids。
 */
import { fetchMediaAsset } from '@/api/endpoints'
import type { Schemas } from '@/api/types'
import type { MediaUploadState } from '@/modules/media-upload/media-client'
import { sanitizeCoverUrl } from '@/modules/route-cover/cover'

export const NODE_MEDIA_MAX = 6
export const NODE_MEDIA_FULL_NOTICE = '每个节点最多 6 张实拍图'

export type NodeMediaFetch = (
  mediaId: string,
  signal?: AbortSignal,
) => Promise<Schemas['MediaAsset']>

/** 一张已绑定图片的展示信息；placeholder 非空时渲染占位卡而不是丢弃这张图。 */
export interface NodeMediaView {
  id: string
  url: string | null
  placeholder: string | null
  loading: boolean
  failed: boolean
}

export function nodeMediaPlaceholder(mediaId: string): string {
  return `已绑定图片 #${mediaId.slice(0, 6)}`
}

/** <img> 展示地址沿用 #288 的图片协议白名单（data:image/blob: 只允许进图片，不允许进跳转链接）。 */
export function nodeMediaImageSrc(url?: string | null): string | null {
  return sanitizeCoverUrl(url)
}

/** 节点图片跳转链接只允许 http(s) 与站内单斜杠路径，避免 data:/javascript: 落入 href。 */
export function sanitizeNodeMediaHref(url?: string | null): string | null {
  if (typeof url !== 'string') return null
  const trimmed = url.trim()
  if (!trimmed) return null
  if (/[\u0000-\u001f\u007f]/.test(trimmed)) return null
  const lower = trimmed.toLowerCase()
  if (lower.startsWith('http://') || lower.startsWith('https://')) return trimmed
  if (trimmed.startsWith('/') && !trimmed.startsWith('//') && !trimmed.startsWith('/\\')) {
    return trimmed
  }
  return null
}

export function nodeMediaPlaceholderView(mediaId: string, options: { failed?: boolean } = {}): NodeMediaView {
  return {
    id: mediaId,
    url: null,
    placeholder: nodeMediaPlaceholder(mediaId),
    loading: false,
    failed: options.failed ?? false,
  }
}

/**
 * 内存缓存 + 并发去重：同一 media_id 在多节点重复出现或同时刷新时只请求一次。
 * 请求失败也落到占位卡，绝不把空结果当成「解绑」。
 */
export function createNodeMediaResolver(fetchAsset: NodeMediaFetch = fetchMediaAsset) {
  const cache = new Map<string, NodeMediaView>()
  const inflight = new Map<string, Promise<NodeMediaView>>()

  function peek(mediaId: string): NodeMediaView | undefined {
    return cache.get(mediaId)
  }

  function remember(mediaId: string, url: string): NodeMediaView {
    const view: NodeMediaView = url
      ? { id: mediaId, url, placeholder: null, loading: false, failed: false }
      : nodeMediaPlaceholderView(mediaId)
    cache.set(mediaId, view)
    return view
  }

  function markBroken(mediaId: string): NodeMediaView {
    const view = nodeMediaPlaceholderView(mediaId, { failed: true })
    cache.set(mediaId, view)
    return view
  }

  function resolve(mediaId: string): Promise<NodeMediaView> {
    const id = mediaId.trim()
    if (!id) return Promise.resolve(nodeMediaPlaceholderView(''))
    const cached = cache.get(id)
    if (cached) return Promise.resolve(cached)
    const running = inflight.get(id)
    if (running) return running

    const task = (async (): Promise<NodeMediaView> => {
      try {
        const asset = await fetchAsset(id)
        const url = typeof asset.url === 'string' ? asset.url.trim() : ''
        return remember(id, url)
      } catch {
        return markBroken(id)
      } finally {
        inflight.delete(id)
      }
    })()
    inflight.set(id, task)
    return task
  }

  async function resolveAll(
    nodes: readonly NodeMediaNodeState[],
  ): Promise<Record<string, NodeMediaView>> {
    const ids = new Set<string>()
    for (const node of nodes) {
      for (const id of node.media_asset_ids ?? []) {
        if (id.trim()) ids.add(id)
      }
    }
    const views = await Promise.all([...ids].map((id) => resolve(id)))
    const record: Record<string, NodeMediaView> = {}
    for (const view of views) record[view.id] = view
    return record
  }

  function clear(): void {
    cache.clear()
    inflight.clear()
  }

  return { peek, resolve, resolveAll, remember, markBroken, clear }
}

export type NodeMediaResolver = ReturnType<typeof createNodeMediaResolver>

/** 页面级默认解析器：切草稿/切节点后仍复用已取到的 URL，少打一次媒体详情接口。 */
export const nodeMediaResolver = createNodeMediaResolver()

export interface NodeMediaUploadItem {
  localKey: string
  fileName: string
  assetId: string
  state: MediaUploadState
  progress: number
  error: string
}

export interface NodeMediaNodeState {
  media_asset_ids?: string[]
  /** 从草稿载入时的媒体编号快照：用于区分「服务端已有」和「本次刚上传未保存」。 */
  _orig_media_asset_ids?: string[]
  /** 新图状态；只有 clean 的新图可提交，缺省状态只对原草稿已有编号放行。 */
  _media_states?: Record<string, MediaUploadState>
  /** 上传中的本地卡片：扫描通过前不进入 media_asset_ids，避免误保存未过审图片。 */
  _media_pending?: NodeMediaUploadItem[]
}

export function isNodeMediaProcessing(state: MediaUploadState | undefined): boolean {
  return state === 'uploading' || state === 'scanning'
}

/** 上传卡片的可读状态；失败时优先展示底层错误提示。 */
export function nodeMediaUploadStatus(
  item: Pick<NodeMediaUploadItem, 'state' | 'progress' | 'error'>,
): string {
  if (item.state === 'uploading') return `上传中 ${Math.round(item.progress)}%`
  if (item.state === 'scanning') return '安全扫描中，请稍候…'
  if (item.state === 'clean') return '已通过安全检查'
  return item.error || '图片上传失败，请重新选择'
}

export function nodeMediaCount(node: NodeMediaNodeState): number {
  return (node.media_asset_ids?.length ?? 0) + (node._media_pending?.length ?? 0)
}

export function isNodeMediaFull(node: NodeMediaNodeState): boolean {
  return nodeMediaCount(node) >= NODE_MEDIA_MAX
}

/** 统计所有节点里 uploading/scanning 的图片数；保存按钮据此禁用。 */
export function nodeMediaProcessingCount(nodes: readonly NodeMediaNodeState[]): number {
  let count = 0
  for (const node of nodes) {
    const states = node._media_states ?? {}
    for (const id of node.media_asset_ids ?? []) {
      if (isNodeMediaProcessing(states[id])) count += 1
    }
    for (const pending of node._media_pending ?? []) {
      if (isNodeMediaProcessing(pending.state)) count += 1
    }
  }
  return count
}

export function nodeMediaProcessingNotice(count: number): string {
  return `有 ${count} 张图片正在处理，请稍候`
}

/** 构建 PUT 载荷时的媒体编号：只放行已 clean 或原草稿已有的编号，扫描中/失败的新图不提交。 */
export function nodeMediaPayloadIds(node: NodeMediaNodeState): string[] {
  const original = new Set(node._orig_media_asset_ids ?? [])
  const states = node._media_states ?? {}
  const seen = new Set<string>()
  const result: string[] = []
  for (const raw of node.media_asset_ids ?? []) {
    const id = raw.trim()
    if (!id || seen.has(id)) continue
    seen.add(id)
    if (original.has(id)) {
      result.push(id)
      continue
    }
    const state = states[id]
    if (state === 'clean') result.push(id)
  }
  return result
}

/** 412 重拉后需要特别提示的本地新图：既不在载入快照里，也不在服务端最新草稿里。 */
export function findUnsavedNewMediaIds(
  nodes: readonly NodeMediaNodeState[],
  serverNodes: readonly NodeMediaNodeState[] = [],
): string[] {
  const serverIds = new Set<string>()
  for (const node of serverNodes) {
    for (const id of node.media_asset_ids ?? []) serverIds.add(id)
  }
  const result: string[] = []
  for (const node of nodes) {
    const original = new Set(node._orig_media_asset_ids ?? [])
    for (const id of nodeMediaPayloadIds(node)) {
      if (original.has(id) || serverIds.has(id) || result.includes(id)) continue
      result.push(id)
    }
  }
  return result
}

export function staleDraftMergeNotice(unsavedNewCount: number): string {
  return unsavedNewCount > 0
    ? `草稿已在别处更新，已刷新草稿版本；本地刚上传的 ${unsavedNewCount} 张实拍图已保留，核对后再次保存即可合并`
    : '草稿已在别处更新，已刷新草稿版本，请核对当前编辑后再保存'
}
