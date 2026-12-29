import { describe, expect, it } from 'vitest'

import type { RouteDraftDetail } from '@/api/adapters'
import type { Schemas } from '@/api/types'
import type { MediaUploadState } from '@/modules/media-upload/media-client'
import { handleMock } from '@/shared/mock/handlers'

import { mergeDraftBaseline } from './cover'
import { buildNodePayload, moveNode, removeNode, toEditableNode } from './draft'
import {
  NODE_MEDIA_FULL_NOTICE,
  NODE_MEDIA_MAX,
  createNodeMediaResolver,
  findUnsavedNewMediaIds,
  isNodeMediaFull,
  nodeMediaCount,
  nodeMediaImageSrc,
  nodeMediaPlaceholder,
  nodeMediaProcessingCount,
  nodeMediaProcessingNotice,
  nodeMediaUploadStatus,
  sanitizeNodeMediaHref,
  staleDraftMergeNotice,
  type NodeMediaUploadItem,
} from './node-media'

type DraftNodeInput = Parameters<typeof toEditableNode>[0]

function loadedNode(placeId: string, mediaIds: string[] = []) {
  return toEditableNode({
    place_missing: false,
    place: { id: placeId, name: placeId, district: '天心区' },
    media_asset_ids: mediaIds,
  } as unknown as DraftNodeInput)
}

function asset(id: string, url: string): Schemas['MediaAsset'] {
  return { id, url } as unknown as Schemas['MediaAsset']
}

function pendingItem(
  state: MediaUploadState,
  localKey = 'local-1',
): NodeMediaUploadItem {
  return {
    localKey,
    fileName: 'photo.jpg',
    assetId: '',
    state,
    progress: 40,
    error: '',
  }
}

describe('节点实拍图回显解析器', () => {
  it('按唯一 media_id 请求并缓存，并发重复 ID 只发一次请求', async () => {
    const calls: string[] = []
    const resolver = createNodeMediaResolver(async (id) => {
      calls.push(id)
      return asset(id, `https://cdn.test/${id}.jpg`)
    })

    const [first, second, third] = await Promise.all([
      resolver.resolve('m-1'),
      resolver.resolve('m-1'),
      resolver.resolve('m-2'),
    ])
    expect(calls).toEqual(['m-1', 'm-2'])
    expect(first.url).toBe('https://cdn.test/m-1.jpg')
    expect(second.url).toBe(first.url)
    expect(third.url).toBe('https://cdn.test/m-2.jpg')

    await resolver.resolve('m-1')
    expect(calls).toEqual(['m-1', 'm-2'])
    expect(resolver.peek('m-1')?.url).toBe('https://cdn.test/m-1.jpg')
  })

  it('resolveAll 跨节点去重：同一 ID 在多个节点出现只请求一次', async () => {
    const calls: string[] = []
    const resolver = createNodeMediaResolver(async (id) => {
      calls.push(id)
      return asset(id, `https://cdn.test/${id}.jpg`)
    })

    const views = await resolver.resolveAll([
      { media_asset_ids: ['m-1'] },
      { media_asset_ids: ['m-1', 'm-2'] },
      { media_asset_ids: [] },
    ])

    expect(calls.sort()).toEqual(['m-1', 'm-2'])
    expect(Object.keys(views).sort()).toEqual(['m-1', 'm-2'])
  })

  it('url 为空时返回「已绑定图片 #前6位」占位卡，不发空请求也不清空节点 ID', async () => {
    const calls: string[] = []
    const resolver = createNodeMediaResolver(async (id) => {
      calls.push(id)
      return asset(id, '   ')
    })
    const mediaId = 'abcdef1234567890'
    const node = loadedNode('p-1', [mediaId])
    const snapshot = [...(node.media_asset_ids ?? [])]

    const view = await resolver.resolve(mediaId)

    expect(calls).toEqual([mediaId])
    expect(view).toMatchObject({
      id: mediaId,
      url: null,
      placeholder: '已绑定图片 #abcdef',
      failed: false,
    })
    expect(node.media_asset_ids).toEqual(snapshot)
    expect(buildNodePayload([node])[0].media_asset_ids).toEqual([mediaId])
  })

  it('请求失败同样落到占位卡，原 media_asset_ids 仍可保存不丢', async () => {
    const resolver = createNodeMediaResolver(async () => {
      throw new Error('media service unavailable')
    })
    const mediaId = 'deadbeef-0000-0000-0000-000000000000'
    const node = loadedNode('p-1', [mediaId])

    const view = await resolver.resolve(mediaId)

    expect(view.placeholder).toBe('已绑定图片 #deadbe')
    expect(view.failed).toBe(true)
    expect(node.media_asset_ids).toEqual([mediaId])
    expect(buildNodePayload([node])[0].media_asset_ids).toEqual([mediaId])
    expect(nodeMediaPlaceholder('xyz987654321')).toBe('已绑定图片 #xyz987')
  })
})

describe('节点实拍图地址协议白名单', () => {
  it('外链只放行 http/https 与站内单斜杠路径', () => {
    expect(sanitizeNodeMediaHref('https://cdn.test/a.jpg')).toBe('https://cdn.test/a.jpg')
    expect(sanitizeNodeMediaHref('HTTP://cdn.test/a.jpg')).toBe('HTTP://cdn.test/a.jpg')
    expect(sanitizeNodeMediaHref('/uploads/a.jpg')).toBe('/uploads/a.jpg')
    expect(sanitizeNodeMediaHref('  /uploads/a.jpg  ')).toBe('/uploads/a.jpg')
  })

  it('拒绝 javascript:、data:image/svg+xml、协议相对与反斜杠路径作为 href', () => {
    expect(sanitizeNodeMediaHref('javascript:alert(1)')).toBeNull()
    expect(sanitizeNodeMediaHref(' JavaScript:alert(1)')).toBeNull()
    expect(sanitizeNodeMediaHref('data:image/svg+xml,<svg onload=alert(1)>')).toBeNull()
    expect(sanitizeNodeMediaHref('//evil.test/a.jpg')).toBeNull()
    expect(sanitizeNodeMediaHref('/\\evil.test/a.jpg')).toBeNull()
    expect(sanitizeNodeMediaHref('blob:https://example.com/uuid')).toBeNull()
    expect(sanitizeNodeMediaHref('/uploads' + String.fromCharCode(10) + '/evil.jpg')).toBeNull()
    expect(sanitizeNodeMediaHref('')).toBeNull()
    expect(sanitizeNodeMediaHref(null)).toBeNull()
  })

  it('<img> 沿用 sanitizeCoverUrl：data:image/blob: 仅可展示，javascript: 仍拒绝', () => {
    expect(nodeMediaImageSrc('data:image/svg+xml,<svg/>')).toBe('data:image/svg+xml,<svg/>')
    expect(nodeMediaImageSrc('blob:https://example.com/uuid')).toBe('blob:https://example.com/uuid')
    expect(nodeMediaImageSrc('javascript:alert(1)')).toBeNull()
    expect(nodeMediaImageSrc('/\\evil.test/a.jpg')).toBeNull()
  })
})

describe('节点实拍图保存链路', () => {
  it('3 个节点分别挂 0 / 1 / 2 张图保存，显式输出 media_asset_ids', () => {
    const nodes = [
      loadedNode('p-1', []),
      loadedNode('p-2', ['m-1']),
      loadedNode('p-3', ['m-2', 'm-3']),
    ]

    const payload = buildNodePayload(nodes)

    expect(payload.map((item) => item.media_asset_ids)).toEqual([
      [],
      ['m-1'],
      ['m-2', 'm-3'],
    ])
  })

  it('清空某节点全部实拍图后仍提交 []，且脏状态快照能感知变化', () => {
    const node = loadedNode('p-1', ['m-1', 'm-2'])
    const before = JSON.stringify(buildNodePayload([node]))

    node.media_asset_ids = []
    const afterPayload = buildNodePayload([node])
    const after = JSON.stringify(afterPayload)

    expect(afterPayload[0].media_asset_ids).toEqual([])
    expect(after).not.toBe(before)
  })

  it('调序与删节点后各节点的图仍跟随原节点，不串位也不丢失', () => {
    const nodes = [
      loadedNode('p-1', []),
      loadedNode('p-2', ['m-1']),
      loadedNode('p-3', ['m-2', 'm-3']),
    ]

    const reordered = moveNode(nodes, 0, 2)
    expect(buildNodePayload(reordered).map((item) => item.media_asset_ids)).toEqual([
      ['m-1'],
      ['m-2', 'm-3'],
      [],
    ])

    const removed = removeNode(reordered, 1)
    expect(buildNodePayload(removed).map((item) => item.media_asset_ids)).toEqual([
      ['m-1'],
      [],
    ])
  })

  it('只提交 clean 的新图或原草稿已有 ID，扫描中/失败的新图被过滤', () => {
    const node = loadedNode('p-1', ['orig-1'])
    node.media_asset_ids = ['orig-1', 'scan-1', 'clean-1', 'rejected-1']
    node._media_states = {
      'orig-1': 'scanning',
      'scan-1': 'scanning',
      'clean-1': 'clean',
      'rejected-1': 'rejected',
    }

    expect(buildNodePayload([node])[0].media_asset_ids).toEqual(['orig-1', 'clean-1'])
  })

  it('新 ID 没有扫描状态时不进载荷，只有 clean 的新图可提交', () => {
    const node = loadedNode('p-1', ['orig-1'])
    node.media_asset_ids = ['orig-1', 'no-state-1', 'clean-1']
    node._media_states = { 'clean-1': 'clean' }

    expect(buildNodePayload([node])[0].media_asset_ids).toEqual(['orig-1', 'clean-1'])
    expect(findUnsavedNewMediaIds([node], [loadedNode('p-1', ['orig-1'])])).toEqual(['clean-1'])
  })
})

describe('节点实拍图数量与处理中状态', () => {
  it('单节点最多 6 张；满 6 张时给出固定提示', () => {
    expect(NODE_MEDIA_MAX).toBe(6)
    expect(NODE_MEDIA_FULL_NOTICE).toBe('每个节点最多 6 张实拍图')

    const five = loadedNode('p-1', ['m-1', 'm-2', 'm-3', 'm-4', 'm-5'])
    expect(nodeMediaCount(five)).toBe(5)
    expect(isNodeMediaFull(five)).toBe(false)

    five._media_pending = [pendingItem('uploading')]
    expect(nodeMediaCount(five)).toBe(6)
    expect(isNodeMediaFull(five)).toBe(true)

    expect(isNodeMediaFull(loadedNode('p-2', ['1', '2', '3', '4', '5', '6']))).toBe(true)
  })

  it('存在 uploading/scanning 图片时统计 N 并生成保存按钮提示', () => {
    const nodes = [
      loadedNode('p-1', ['m-1']),
      loadedNode('p-2', ['m-2', 'm-3']),
    ]
    nodes[0]._media_states = { 'm-1': 'scanning' }
    nodes[1]._media_states = { 'm-2': 'clean', 'm-3': 'uploading' }
    nodes[1]._media_pending = [pendingItem('uploading', 'local-2')]

    expect(nodeMediaProcessingCount(nodes)).toBe(3)
    expect(nodeMediaProcessingNotice(3)).toBe('有 3 张图片正在处理，请稍候')

    nodes[0]._media_states = { 'm-1': 'clean' }
    nodes[1]._media_states = { 'm-2': 'clean', 'm-3': 'failed' }
    nodes[1]._media_pending = []
    expect(nodeMediaProcessingCount(nodes)).toBe(0)
  })

  it('上传卡片展示上传进度与扫描中文案', () => {
    expect(nodeMediaUploadStatus({ state: 'uploading', progress: 42, error: '' })).toBe('上传中 42%')
    expect(nodeMediaUploadStatus({ state: 'scanning', progress: 80, error: '' })).toBe(
      '安全扫描中，请稍候…',
    )
    expect(nodeMediaUploadStatus({ state: 'failed', progress: 100, error: '网络异常' })).toBe(
      '网络异常',
    )
  })
})

describe('412 乐观锁冲突重拉时保留本地新图', () => {
  it('识别本地刚上传成功但服务端还没有的图，并生成合并提示', () => {
    const local = loadedNode('p-1', ['orig-1'])
    local.media_asset_ids = ['orig-1', 'new-clean']
    local._media_states = { 'new-clean': 'clean' }
    const serverNodes = [loadedNode('p-1', ['orig-1'])]

    const unsaved = findUnsavedNewMediaIds([local], serverNodes)

    expect(unsaved).toEqual(['new-clean'])
    expect(staleDraftMergeNotice(unsaved.length)).toContain('本地刚上传的 1 张实拍图已保留')
    expect(staleDraftMergeNotice(0)).toBe('草稿已在别处更新，已刷新草稿版本，请核对当前编辑后再保存')

    const beforeMerge = buildNodePayload([local])
    expect(beforeMerge[0].media_asset_ids).toEqual(['orig-1', 'new-clean'])
  })

  it('mergeDraftBaseline 只吸收最新锁版本/基线，不以内网刷新覆盖当前编辑中的节点', () => {
    const localNode = loadedNode('p-1', ['orig-1'])
    localNode.media_asset_ids = ['orig-1', 'new-clean']
    localNode._media_states = { 'new-clean': 'clean' }
    const currentNodes = [localNode]
    const currentNode = loadedNode('p-1', ['orig-1'])
    const current = {
      id: 'd-1',
      title: '本地标题',
      state: 'EDITING',
      lock_version: 2,
      nodes: [currentNode],
    } as unknown as RouteDraftDetail
    const latest = {
      id: 'd-1',
      title: '服务端标题',
      state: 'EDITING',
      lock_version: 4,
      nodes: [loadedNode('p-1', ['server-2'])],
    } as unknown as RouteDraftDetail

    const merged = mergeDraftBaseline(current, latest)

    expect(merged.lock_version).toBe(4)
    expect(merged.nodes).toBe(current.nodes)
    expect(merged.nodes).toHaveLength(1)
    expect(merged.nodes?.[0]?.media_asset_ids).toEqual(['orig-1'])
    expect(currentNodes[0].media_asset_ids).toEqual(['orig-1', 'new-clean'])
    expect(buildNodePayload(currentNodes)[0].media_asset_ids).toEqual(['orig-1', 'new-clean'])
    expect(findUnsavedNewMediaIds(currentNodes, latest.nodes)).toEqual(['new-clean'])
  })
})

describe('Mock 路由草稿节点 media_asset_ids 持久化与回显', () => {
  it('PUT /nodes 持久化 0/1/2 张图，GET 详情原样回显，再次 PUT 可清空', async () => {
    const token = 'mock-token:u-001'
    const query = new URLSearchParams()
    const created = await handleMock<RouteDraftDetail>(
      'POST',
      '/route-drafts',
      query,
      { title: '实拍图持久化测试' },
      token,
    )

    const baseNode = {
      stay_minutes: 60,
      transport: 'walk',
      note: null,
      price_min: null,
      price_max: null,
      source_ids: [],
    }
    const nodes = [
      { ...baseNode, place_id: 'p-001', media_asset_ids: [] },
      { ...baseNode, place_id: 'p-002', media_asset_ids: ['m-a'] },
      { ...baseNode, place_id: 'p-003', media_asset_ids: ['m-b', 'm-c'] },
    ]

    const saved = await handleMock<RouteDraftDetail>(
      'PUT',
      `/route-drafts/${created.id}/nodes`,
      query,
      { nodes },
      token,
    )
    expect(saved.nodes?.map((item) => item.media_asset_ids)).toEqual([
      [],
      ['m-a'],
      ['m-b', 'm-c'],
    ])

    const fetched = await handleMock<RouteDraftDetail>(
      'GET',
      `/route-drafts/${created.id}`,
      query,
      undefined,
      token,
    )
    expect(fetched.nodes?.map((item) => item.media_asset_ids)).toEqual([
      [],
      ['m-a'],
      ['m-b', 'm-c'],
    ])

    const cleared = await handleMock<RouteDraftDetail>(
      'PUT',
      `/route-drafts/${created.id}/nodes`,
      query,
      { nodes: nodes.map((item) => ({ ...item, media_asset_ids: [] })) },
      token,
    )
    expect(cleared.nodes?.map((item) => item.media_asset_ids)).toEqual([[], [], []])

    const fetchedAfterClear = await handleMock<RouteDraftDetail>(
      'GET',
      `/route-drafts/${created.id}`,
      query,
      undefined,
      token,
    )
    expect(fetchedAfterClear.nodes?.map((item) => item.media_asset_ids)).toEqual([[], [], []])
  })
})
