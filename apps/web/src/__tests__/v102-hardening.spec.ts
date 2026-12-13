/**
 * 全仓深度体检发现的前端 P0/P1 隐患回归测试集（v1.0.2 加固收口）。
 */
import { afterEach, describe, expect, it, vi } from 'vitest'

import { snapshotToText } from '@/modules/review-queue/diff'
import { canDecide, decisionBlockedReason } from '@/modules/review-queue/state'
import {
  buildNodePayload,
  costText as draftCostText,
  toEditableNode,
  validateDraftMeta,
} from '@/pages/authoring/draft'
import { validateRegister } from '@/pages/login/validation'
import { routeMeta } from '@/pages/me/logic'
import { draftCostLabel } from '@/pages/submit/draft-state'
import { safeUuid } from '@/shared/uuid'

describe('全仓前端 P0/P1 修复回归测试', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('P0-4：创作页载入并保存节点时，保留既有 media_asset_ids 与未修改的区间价', () => {
    const editable = toEditableNode({
      position: 1,
      place_missing: false,
      place: { id: 'p-1', name: '岳麓书院', lat: 28.18, lon: 112.95, crs: 'OGC:CRS84' },
      stay_minutes: 90,
      transport: 'walk',
      note: '早去人少',
      price_min: 0,
      price_max: 4000,
      media_asset_ids: ['m-1', 'm-2'],
      source_ids: ['s-1'],
    })
    const [payload] = buildNodePayload([editable])
    expect(payload.price_min).toBe(0)
    expect(payload.price_max).toBe(4000)
    expect(payload.media_asset_ids).toEqual(['m-1', 'm-2'])
    expect(payload.source_ids).toEqual(['s-1'])

    // 用户手动改价格后，写回新单价且仍保留配图
    editable.price_yuan = '50'
    const [editedPayload] = buildNodePayload([editable])
    expect(editedPayload.price_min).toBe(5000)
    expect(editedPayload.price_max).toBe(5000)
    expect(editedPayload.media_asset_ids).toEqual(['m-1', 'm-2'])
  })

  it('P1-10：待核价费用不误显示为 ¥0（authoring / submit / me 三处统一口径）', () => {
    expect(draftCostText({ min_total: 0, max_total: 0, currency: 'CNY', unknown_count: 2 })).toBe(
      '费用待核实',
    )
    expect(
      draftCostLabel({ min_total: 0, max_total: 0, currency: 'CNY', unknown_count: 2 }),
    ).toBe('费用待核实（2 个节点待核价）')
    const meta = routeMeta({
      id: 'r-1',
      title: '测试路线',
      channel: 'user',
      cost: { min_total: 0, max_total: 0, currency: 'CNY', unknown_count: 3 },
    })
    expect(meta.cost).toBe('费用待核实')
  })

  it('P1-7 & P1-9：他人已领任务禁止裁决；注册用户名/审核理由/草稿摘要长度上限与后端一致', () => {
    expect(canDecide({ id: 't-1', state: 'CLAIMED', assignee_id: 'u-a' }, 'u-a')).toBe(true)
    expect(canDecide({ id: 't-1', state: 'CLAIMED', assignee_id: 'u-a' }, 'u-b')).toBe(false)
    expect(decisionBlockedReason('request_changes', 'a'.repeat(1001))).toContain('1000')
    expect(
      validateRegister({ username: 'a'.repeat(25), password: 'password123', confirm: 'password123' }),
    )?.toMatchObject({ field: 'username' })
    expect(
      validateDraftMeta({ title: '测试', summary: 'x'.repeat(301), durationMinutes: '120' }),
    ).toContain('300')
  })

  it('P2-13：审核快照 Diff 渲染适合人群 audience', () => {
    const text = snapshotToText({ title: '老城漫步', audience: ['family', 'senior'] })
    expect(text).toContain('适合人群：亲子、长者')
  })

  it('P0-1：401 错峰并发刷新只调用一次 /auth/refresh，晚到的旧令牌 401 直接复用新令牌不二次刷新', async () => {
    vi.stubEnv('VITE_USE_MOCK', 'false')
    vi.resetModules()
    const storage = await import('@/shared/storage')
    const apiMod = await import('@/shared/api')
    storage.writeItem('cw_refresh_token', 'refresh-1')
    apiMod.setToken('tok-old')

    let refreshCalls = 0
    let releaseSecond401!: () => void
    const second401Gate = new Promise<void>((resolve) => {
      releaseSecond401 = resolve
    })

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const auth = new Headers(init?.headers).get('Authorization')
      if (url.endsWith('/auth/refresh')) {
        refreshCalls += 1
        return new Response(
          JSON.stringify({ access_token: 'tok-new', refresh_token: 'refresh-2' }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url.endsWith('/second') && auth === 'Bearer tok-old') {
        await second401Gate
        return new Response(JSON.stringify({ error: { code: 'UNAUTHORIZED', message: 'expired' } }), {
          status: 401,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      if (auth === 'Bearer tok-old') {
        return new Response(JSON.stringify({ error: { code: 'UNAUTHORIZED', message: 'expired' } }), {
          status: 401,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      return new Response(JSON.stringify({ ok: true, url }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    })
    vi.stubGlobal('fetch', fetchMock)

    const p1 = apiMod.api.get<{ ok: boolean }>('/first')
    const p2 = apiMod.api.get<{ ok: boolean }>('/second')
    const r1 = await p1
    // 第一个请求已刷完令牌且 refreshing 已重置为 null，此时第二个旧请求才收到 401
    releaseSecond401()
    const r2 = await p2

    expect(r1.ok).toBe(true)
    expect(r2.ok).toBe(true)
    expect(refreshCalls).toBe(1)
  })

  it('P1-11：safeUuid 在缺失 crypto.randomUUID 时仍能产出合法 UUID v4', () => {
    const stubbed = {
      getRandomValues: (arr: Uint8Array) => {
        arr.fill(0xab)
        return arr
      },
    }
    vi.stubGlobal('crypto', stubbed)
    const id = safeUuid()
    expect(id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/)
  })
})
