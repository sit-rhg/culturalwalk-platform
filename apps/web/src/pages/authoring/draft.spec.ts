import { describe, expect, it } from 'vitest'

import {
  buildNodePayload,
  canDeleteDraft,
  costText,
  costUnknownHint,
  extractPlaceSources,
  fenToYuan,
  isPriceInputValid,
  moveNode,
  normalizeTransport,
  removeNode,
  toggleSourceId,
  validateDraftMeta,
  validateNodes,
  yuanToFen,
} from './draft'
import type { EditableNode } from './draft'

function node(overrides: Partial<EditableNode> = {}): EditableNode {
  return {
    uid: 'u-1',
    place_id: 'p-1',
    name: '第一师范',
    district: '天心区',
    stay_minutes: 60,
    transport: 'walk',
    note: '',
    price_yuan: '',
    source_ids: [],
    ...overrides,
  }
}

describe('金额换算（接口分 / 输入元）', () => {
  it('元字符串换成分，写回时两位都等于这个分', () => {
    expect(yuanToFen('12.5')).toBe(1250)
    expect(yuanToFen('0')).toBe(0)
    expect(yuanToFen('  8 ')).toBe(800)
    expect(yuanToFen('')).toBeNull()
    expect(yuanToFen('-1')).toBeNull()
    expect(yuanToFen('abc')).toBeNull()
  })

  it('分回填到输入框，空值给空串让占位提示接管', () => {
    expect(fenToYuan(3200)).toBe('32')
    expect(fenToYuan(0)).toBe('0')
    expect(fenToYuan(2050)).toBe('20.5')
    expect(fenToYuan(null)).toBe('')
    expect(fenToYuan(undefined)).toBe('')
  })

  it('留空算合法（价格待核实），乱写不合法', () => {
    expect(isPriceInputValid('')).toBe(true)
    expect(isPriceInputValid('0')).toBe(true)
    expect(isPriceInputValid('1.5')).toBe(true)
    expect(isPriceInputValid('免费')).toBe(false)
  })
})

describe('节点排序与删除只在本地数组上做', () => {
  const list = ['a', 'b', 'c']

  it('上移下移换位置，不修改原数组', () => {
    expect(moveNode(list, 0, 1)).toEqual(['b', 'a', 'c'])
    expect(moveNode(list, 2, 1)).toEqual(['a', 'c', 'b'])
    expect(list).toEqual(['a', 'b', 'c'])
  })

  it('越界或原地不动时返回等值副本', () => {
    expect(moveNode(list, 0, -1)).toEqual(list)
    expect(moveNode(list, 2, 3)).toEqual(list)
    expect(moveNode(list, 1, 1)).toEqual(list)
    expect(moveNode(list, 0, -1)).not.toBe(list)
  })

  it('删除按位置移除，越界不动', () => {
    expect(removeNode(list, 1)).toEqual(['a', 'c'])
    expect(removeNode(list, 5)).toEqual(list)
  })
})

describe('保存前校验', () => {
  it('空节点表直接通过（可以存空草稿）', () => {
    expect(validateNodes([])).toBeNull()
  })

  it('停留分钟必须在契约的 10-480 之间', () => {
    expect(validateNodes([node({ stay_minutes: 0 })])).toBe(
      '第 1 个节点的停留分钟要在 10-480 之间',
    )
    expect(validateNodes([node({ stay_minutes: 9 })])).toBe(
      '第 1 个节点的停留分钟要在 10-480 之间',
    )
    expect(validateNodes([node({ stay_minutes: 481 })])).toBe(
      '第 1 个节点的停留分钟要在 10-480 之间',
    )
    expect(validateNodes([node({ stay_minutes: 10 })])).toBeNull()
    expect(validateNodes([node({ stay_minutes: Number.NaN })])).toBe(
      '第 1 个节点的停留分钟要填数字',
    )
  })

  it('价格乱写给到具体节点序号', () => {
    expect(validateNodes([node(), node({ price_yuan: '面议' })])).toBe(
      '第 2 个节点的门票价格要填非负数字',
    )
  })

  it('合法节点不报错', () => {
    expect(validateNodes([node({ price_yuan: '20' })])).toBeNull()
  })
})

describe('PUT /route-drafts/{id}/nodes 载荷', () => {
  it('place_id 取 node.place 的 id，门票 price_min 与 price_max 相等', () => {
    const payload = buildNodePayload([
      node({ place_id: 'p-1', price_yuan: '20', note: '  斋饭 11:00 开  ' }),
      node({ place_id: 'p-2', price_yuan: '' }),
    ])
    expect(payload).toEqual([
      {
        place_id: 'p-1',
        stay_minutes: 60,
        transport: 'walk',
        note: '斋饭 11:00 开',
        price_min: 2000,
        price_max: 2000,
        source_ids: [],
        media_asset_ids: [],
      },
      {
        place_id: 'p-2',
        stay_minutes: 60,
        transport: 'walk',
        note: null,
        price_min: null,
        price_max: null,
        source_ids: [],
        media_asset_ids: [],
      },
    ])
  })

  it('交通值按枚举归一，脏值退回步行', () => {
    expect(normalizeTransport('metro')).toBe('metro')
    expect(normalizeTransport(undefined)).toBe('walk')
    expect(normalizeTransport('ufo')).toBe('walk')
  })

  it('加载编辑再保存时保留 source_ids', async () => {
    const { toEditableNode } = await import('./draft') as unknown as {
      toEditableNode: (node: unknown) => EditableNode
    }
    const sourceIds = ['39335734-8b7a-52c0-8fff-1ed83f344f06']

    const loaded = toEditableNode({
      place: { id: 'p-1', name: '第一师范', district: '天心区' },
      source_ids: sourceIds,
    })
    const payload = buildNodePayload([loaded])

    expect(payload[0].source_ids).toEqual(sourceIds)
  })

  it('删光实拍图后仍显式提交 media_asset_ids: []，让服务端能清空', async () => {
    const { toEditableNode } = await import('./draft') as unknown as {
      toEditableNode: (node: unknown) => EditableNode
    }
    const loaded = toEditableNode({
      place: { id: 'p-1', name: '第一师范', district: '天心区' },
      media_asset_ids: ['m-1', 'm-2'],
    })
    loaded.media_asset_ids = []

    const payload = buildNodePayload([loaded])

    expect(payload[0].media_asset_ids).toEqual([])
    expect('media_asset_ids' in payload[0]).toBe(true)
  })

  it('扫描中/失败的新图不提交，原草稿已有编号即使状态缺失仍保留', async () => {
    const { toEditableNode } = await import('./draft') as unknown as {
      toEditableNode: (node: unknown) => EditableNode
    }
    const loaded = toEditableNode({
      place: { id: 'p-1', name: '第一师范', district: '天心区' },
      media_asset_ids: ['orig-1'],
    })
    loaded.media_asset_ids = ['orig-1', 'scan-1', 'clean-1', 'failed-1']
    loaded._media_states = {
      'scan-1': 'scanning',
      'clean-1': 'clean',
      'failed-1': 'failed',
    }

    expect(buildNodePayload([loaded])[0].media_asset_ids).toEqual(['orig-1', 'clean-1'])
  })

  it('新 ID 没有扫描状态时不进载荷', async () => {
    const { toEditableNode } = await import('./draft') as unknown as {
      toEditableNode: (node: unknown) => EditableNode
    }
    const loaded = toEditableNode({
      place: { id: 'p-1', name: '第一师范', district: '天心区' },
      media_asset_ids: ['orig-1'],
    })
    loaded.media_asset_ids = ['orig-1', 'no-state-1', 'clean-1']
    loaded._media_states = { 'clean-1': 'clean' }

    expect(buildNodePayload([loaded])[0].media_asset_ids).toEqual(['orig-1', 'clean-1'])
  })
})

describe('预算展示', () => {
  it('用 moneyRange 展示接口返回的 cost', () => {
    expect(costText({ min_total: 200, max_total: 200, currency: 'CNY', unknown_count: 0 })).toBe(
      '¥2',
    )
    expect(costText({ min_total: 0, max_total: 200, currency: 'CNY', unknown_count: 0 })).toBe(
      '¥0-¥2',
    )
    expect(costText(null)).toBe('价格待核实')
  })

  it('unknown_count 大于 0 才提示缺价格', () => {
    expect(costUnknownHint({ min_total: 0, max_total: 0, currency: 'CNY', unknown_count: 3 })).toBe(
      '还有 3 个节点缺价格',
    )
    expect(costUnknownHint({ currency: 'CNY', unknown_count: 0 })).toBe('')
    expect(costUnknownHint(undefined)).toBe('')
  })
})

describe('V102-A02 元数据校验、删除判定与节点文化来源', () => {
  it('只有 EDITING 且未发布过（route_id 为空）的草稿才允许删除', () => {
    expect(
      canDeleteDraft({ id: 'd-1', title: '草稿', state: 'EDITING', lock_version: 1, route_id: null }),
    ).toBe(true)
    expect(
      canDeleteDraft({
        id: 'd-2',
        title: '已发版',
        state: 'EDITING',
        lock_version: 1,
        route_id: 'r-1',
      }),
    ).toBe(false)
    expect(
      canDeleteDraft({
        id: 'd-3',
        title: '审核中',
        state: 'SUBMITTED_LOCKED',
        lock_version: 2,
        route_id: null,
      }),
    ).toBe(false)
    expect(canDeleteDraft(null)).toBe(false)
  })

  it('校验草稿标题与建议时长', () => {
    expect(validateDraftMeta({ title: '  ', durationMinutes: '' })).toBe('标题必填')
    expect(validateDraftMeta({ title: '好路线', durationMinutes: '5' })).toContain('10–1440')
    expect(validateDraftMeta({ title: '好路线', durationMinutes: '180' })).toBeNull()
    expect(validateDraftMeta({ title: '好路线', durationMinutes: '' })).toBeNull()
  })

  it('勾选/取消节点来源 ID 并从地点详情去重提取可选来源', () => {
    expect(toggleSourceId([], 's-1')).toEqual(['s-1'])
    expect(toggleSourceId(['s-1', 's-2'], 's-1')).toEqual(['s-2'])

    const options = extractPlaceSources({
      id: 'p-1',
      name: '岳麓书院',
      lat: 28.18,
      lon: 112.95,
      facts: [
        {
          id: 'f-1',
          claim: '始建于北宋',
          confidence: 'verified',
          sources: [{ id: 's-1', title: '湖南大学校史', publisher: '湖南大学' }],
        },
        {
          id: 'f-2',
          claim: '补充口述',
          confidence: 'unverified',
          sources: [{ id: 's-2', title: '碑刻摘录' }],
        },
        {
          id: 'f-3',
          claim: '同一出处弱说法',
          confidence: 'unverified',
          sources: [{ id: 's-1', title: '湖南大学校史' }],
        },
      ],
    })
    expect(options.map((item) => [item.id, item.confidence])).toEqual([
      ['s-1', 'verified'],
      ['s-2', 'unverified'],
    ])
  })
})
