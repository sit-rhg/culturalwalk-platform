import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createMemoryHistory, createRouter } from 'vue-router'

import type { PendingPlaceFact } from '@/api/adapters'
import type { Schemas } from '@/api/types'
import { handleMock, MockError } from '@/shared/mock/handlers'

import {
  CLUE_STATUS_OPTIONS,
  MAX_QUERY_LENGTH,
  MAX_REJECT_REASON_LENGTH,
  MAX_VERIFY_NOTE_LENGTH,
  NO_SOURCE_VERIFIED_HINT,
  buildApproveInput,
  buildRejectInput,
  clueCountText,
  createRequestGuard,
  defaultApproveTarget,
  emptyTitle,
  hasSource,
  isApproveTargetDisabled,
  limitQueryInput,
  rejectReasonError,
  removeClue,
  searchQuery,
  sourceHref,
  sourceLinkLabel,
  statusLabel,
  verifyNoteError,
} from './logic'

const ADMIN_TOKEN = 'mock-token:u-900'
const USER_TOKEN = 'mock-token:u-001'
const EMPTY_QUERY = () => new URLSearchParams()

const storage = new Map<string, string>([
  ['cw_token', ADMIN_TOKEN],
  ['cw_user', JSON.stringify({ id: 'u-900', username: '审核编辑', role: 'admin' })],
])
const fetchMock = vi.fn()

vi.stubGlobal('localStorage', {
  getItem: (key: string) => storage.get(key) ?? null,
  setItem: (key: string, value: string) => void storage.set(key, value),
  removeItem: (key: string) => void storage.delete(key),
})
vi.stubEnv('VITE_USE_MOCK', 'false')
vi.stubGlobal('fetch', fetchMock)

function makeFact(overrides: Partial<PendingPlaceFact> = {}): PendingPlaceFact {
  return {
    fact_id: 'f-1',
    place_id: 'p-1',
    place_name: '岳麓书院',
    topic: '历史',
    claim: '一条待核验线索',
    confidence: 'unverified',
    source: {
      title: '岳麓书院官网',
      url: 'https://example.org/yuelu',
      publisher: '岳麓书院',
    },
    submitted_by: '文化漫步者',
    review_note: null,
    reject_reason: null,
    updated_at: '2026-05-01T00:00:00Z',
    ...overrides,
  }
}

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('文化线索核验纯逻辑', () => {
  it('三态选项与计数文案符合卡片约定', () => {
    expect(CLUE_STATUS_OPTIONS.map((option) => option.label)).toEqual([
      '待核验 (pending)',
      '已通过 (verified)',
      '已驳回 (rejected)',
    ])
    expect(statusLabel('pending')).toBe('待核验')
    expect(statusLabel('verified')).toBe('已通过')
    expect(statusLabel('rejected')).toBe('已驳回')
    expect(emptyTitle('pending')).toContain('暂无待核验')
    expect(clueCountText(3)).toBe('已加载 3 条')
  })

  it('关键词输入最多 80 字，请求前去掉首尾空白', () => {
    const long = 'a'.repeat(MAX_QUERY_LENGTH + 20)
    expect(limitQueryInput(long)).toHaveLength(MAX_QUERY_LENGTH)
    expect(searchQuery('  岳麓书院  ')).toBe('岳麓书院')
    expect(searchQuery('岳'.repeat(MAX_QUERY_LENGTH + 5))).toHaveLength(MAX_QUERY_LENGTH)
  })

  it('请求序号保护只认最后一次请求', () => {
    const guard = createRequestGuard()
    const first = guard.next()
    const second = guard.next()
    expect(guard.isCurrent(first)).toBe(false)
    expect(guard.isCurrent(second)).toBe(true)
    guard.next()
    expect(guard.isCurrent(second)).toBe(false)
  })

  it('无来源线索默认仅可升格为 likely，并禁用 verified', () => {
    const noSource = makeFact({ source: null })
    expect(hasSource(noSource)).toBe(false)
    expect(defaultApproveTarget(noSource)).toBe('likely')
    expect(isApproveTargetDisabled(noSource, 'verified')).toBe(true)
    expect(isApproveTargetDisabled(noSource, 'likely')).toBe(false)
    expect(NO_SOURCE_VERIFIED_HINT).toBe('无权威出处链接仅可设为较可信（likely）')

    const withSource = makeFact()
    expect(defaultApproveTarget(withSource)).toBe('verified')
    expect(isApproveTargetDisabled(withSource, 'verified')).toBe(false)
  })

  it('驳回理由 5–200 字，核验说明最多 200 字', () => {
    expect(rejectReasonError('一二三四')).toContain('至少需要 5 个字')
    expect(rejectReasonError('一二三四五')).toBe('')
    expect(rejectReasonError('字'.repeat(MAX_REJECT_REASON_LENGTH))).toBe('')
    expect(rejectReasonError('字'.repeat(MAX_REJECT_REASON_LENGTH + 1))).toContain('不能超过')
    expect(verifyNoteError('说'.repeat(MAX_VERIFY_NOTE_LENGTH))).toBe('')
    expect(verifyNoteError('说'.repeat(MAX_VERIFY_NOTE_LENGTH + 1))).toContain('不能超过')
  })

  it('构造通过/驳回请求体，reject 仍带生成类型必填的 target_confidence', () => {
    expect(buildApproveInput('verified', '  来源可查  ')).toEqual({
      action: 'approve',
      target_confidence: 'verified',
      verify_note: '来源可查',
    })
    expect(buildApproveInput('likely', '   ')).toEqual({
      action: 'approve',
      target_confidence: 'likely',
    })
    expect(buildRejectInput('  来源链接无法核验  ')).toEqual({
      action: 'reject',
      target_confidence: 'verified',
      reject_reason: '来源链接无法核验',
    })
  })

  it('来源外链仅允许 http(s)，危险协议保留为纯文本标签', () => {
    expect(sourceHref({ title: '来源', url: 'https://example.org/a' })).toBe('https://example.org/a')
    expect(sourceHref({ title: '来源', url: ' http://example.org/a ' })).toBe('http://example.org/a')
    expect(sourceHref({ title: '来源', url: 'javascript:alert(1)' })).toBe('')
    expect(sourceHref({ title: '来源', url: '//evil.example' })).toBe('')
    expect(sourceHref(null)).toBe('')
    expect(sourceLinkLabel({ title: ' 岳麓书院 ' })).toBe('岳麓书院')
    expect(sourceLinkLabel({ url: 'https://example.org/a' })).toBe('https://example.org/a')
    expect(sourceLinkLabel(null)).toBe('未命名来源')
  })

  it('成功后按 fact_id 从当前列表移除且保留其它项', () => {
    const items = [makeFact({ fact_id: 'f-1' }), makeFact({ fact_id: 'f-2' })]
    expect(removeClue(items, 'f-1').map((item) => item.fact_id)).toEqual(['f-2'])
    expect(removeClue(items, 'f-x')).toHaveLength(2)
  })
})

describe('mock 文化线索接口', () => {
  it('需要编辑或管理员权限，未登录 401、普通用户 403', async () => {
    await expect(
      handleMock<unknown>('GET', '/places/facts/pending', EMPTY_QUERY(), null, null),
    ).rejects.toMatchObject({ status: 401 })
    await expect(
      handleMock<unknown>('GET', '/places/facts/pending', EMPTY_QUERY(), null, USER_TOKEN),
    ).rejects.toBeInstanceOf(MockError)
    await expect(
      handleMock<unknown>('GET', '/places/facts/pending', EMPTY_QUERY(), null, USER_TOKEN),
    ).rejects.toMatchObject({ status: 403 })
  })

  it('支持三态筛选、关键词过滤、limit 与 cursor 分页', async () => {
    const pending = await handleMock<Schemas['PendingPlaceFactPage']>(
      'GET',
      '/places/facts/pending',
      EMPTY_QUERY(),
      null,
      ADMIN_TOKEN,
    )
    const withSource = pending.items.find((item) => item.fact_id === 'f-101')
    const noSource = pending.items.find((item) => item.fact_id === 'f-004')
    expect(withSource?.source?.url).toBe('https://example.org/yuelu-zibei')
    expect(withSource?.confidence).toBe('unverified')
    expect(noSource?.source).toBeNull()

    const verified = await handleMock<Schemas['PendingPlaceFactPage']>(
      'GET',
      '/places/facts/pending',
      new URLSearchParams({ status: 'verified' }),
      null,
      ADMIN_TOKEN,
    )
    expect(verified.items.length).toBeGreaterThan(0)
    expect(
      verified.items.every((item) => item.confidence === 'verified' || item.confidence === 'likely'),
    ).toBe(true)

    const bySubmitter = await handleMock<Schemas['PendingPlaceFactPage']>(
      'GET',
      '/places/facts/pending',
      new URLSearchParams({ q: '陈游客' }),
      null,
      ADMIN_TOKEN,
    )
    expect(bySubmitter.items.map((item) => item.fact_id)).toEqual(['f-004'])

    const firstPage = await handleMock<Schemas['PendingPlaceFactPage']>(
      'GET',
      '/places/facts/pending',
      new URLSearchParams({ status: 'pending', limit: '1' }),
      null,
      ADMIN_TOKEN,
    )
    expect(firstPage.items).toHaveLength(1)
    expect(firstPage.next_cursor).not.toBeNull()
    const secondPage = await handleMock<Schemas['PendingPlaceFactPage']>(
      'GET',
      '/places/facts/pending',
      new URLSearchParams({ status: 'pending', limit: '1', cursor: firstPage.next_cursor ?? '' }),
      null,
      ADMIN_TOKEN,
    )
    expect(secondPage.items).toHaveLength(1)
    expect(secondPage.items[0].fact_id).not.toBe(firstPage.items[0].fact_id)
    expect(secondPage.next_cursor).toBeNull()

    await expect(
      handleMock<unknown>(
        'GET',
        '/places/facts/pending',
        new URLSearchParams({ status: 'unknown' }),
        null,
        ADMIN_TOKEN,
      ),
    ).rejects.toMatchObject({ status: 422 })
    await expect(
      handleMock<unknown>(
        'GET',
        '/places/facts/pending',
        new URLSearchParams({ q: '字'.repeat(81) }),
        null,
        ADMIN_TOKEN,
      ),
    ).rejects.toMatchObject({ status: 422 })
    await expect(
      handleMock<unknown>(
        'GET',
        '/places/facts/pending',
        new URLSearchParams({ limit: '51' }),
        null,
        ADMIN_TOKEN,
      ),
    ).rejects.toMatchObject({ status: 422 })
    await expect(
      handleMock<unknown>(
        'GET',
        '/places/facts/pending',
        new URLSearchParams({ cursor: 'not-a-valid-cursor' }),
        null,
        ADMIN_TOKEN,
      ),
    ).rejects.toMatchObject({ status: 400 })
  })

  it('有 next_cursor 时审核移除当前页线索后再加载更多不跳项、不重复', async () => {
    const firstCreated = await handleMock<Schemas['PlaceFact']>(
      'POST',
      '/places/p-yuelushuyuan/contributions',
      EMPTY_QUERY(),
      {
        claim: 'A09 分页回归线索甲',
        source: { title: '分页回归来源甲', url: 'https://example.org/page-a' },
      },
      ADMIN_TOKEN,
    )
    const secondCreated = await handleMock<Schemas['PlaceFact']>(
      'POST',
      '/places/p-yuelushuyuan/contributions',
      EMPTY_QUERY(),
      {
        claim: 'A09 分页回归线索乙',
        source: { title: '分页回归来源乙', url: 'https://example.org/page-b' },
      },
      ADMIN_TOKEN,
    )
    expect(firstCreated.confidence).toBe('unverified')
    expect(secondCreated.confidence).toBe('unverified')

    const firstQuery = new URLSearchParams({
      status: 'pending',
      q: 'A09 分页回归',
      limit: '1',
    })
    const firstPage = await handleMock<Schemas['PendingPlaceFactPage']>(
      'GET',
      '/places/facts/pending',
      firstQuery,
      null,
      ADMIN_TOKEN,
    )
    expect(firstPage.items).toHaveLength(1)
    expect(firstPage.next_cursor).not.toBeNull()
    const cursor = firstPage.next_cursor ?? ''

    const nextQuery = new URLSearchParams({
      status: 'pending',
      q: 'A09 分页回归',
      limit: '1',
      cursor,
    })
    const baselineNext = await handleMock<Schemas['PendingPlaceFactPage']>(
      'GET',
      '/places/facts/pending',
      nextQuery,
      null,
      ADMIN_TOKEN,
    )
    expect(baselineNext.items).toHaveLength(1)

    const removed = firstPage.items[0]
    await handleMock<PendingPlaceFact>(
      'PATCH',
      `/places/${removed.place_id}/facts/${removed.fact_id}`,
      EMPTY_QUERY(),
      { action: 'approve', target_confidence: 'likely' },
      ADMIN_TOKEN,
    )

    const afterNext = await handleMock<Schemas['PendingPlaceFactPage']>(
      'GET',
      '/places/facts/pending',
      nextQuery,
      null,
      ADMIN_TOKEN,
    )
    expect(afterNext.items.map((item) => item.fact_id)).toEqual(
      baselineNext.items.map((item) => item.fact_id),
    )
    expect(afterNext.items.some((item) => item.fact_id === removed.fact_id)).toBe(false)
    const combinedIds = [...firstPage.items, ...afterNext.items].map((item) => item.fact_id)
    expect(new Set(combinedIds).size).toBe(combinedIds.length)
  })

  it('approve 无来源不可 verified；可升格 likely 并记录说明', async () => {
    await expect(
      handleMock<unknown>(
        'PATCH',
        '/places/p-aiwanting/facts/f-004',
        EMPTY_QUERY(),
        { action: 'approve', target_confidence: 'verified' },
        ADMIN_TOKEN,
      ),
    ).rejects.toMatchObject({ status: 422, code: 'VALIDATION_FAILED' })

    const approved = await handleMock<PendingPlaceFact>(
      'PATCH',
      '/places/p-aiwanting/facts/f-004',
      EMPTY_QUERY(),
      { action: 'approve', target_confidence: 'likely', verify_note: '  经核验可作较可信线索  ' },
      ADMIN_TOKEN,
    )
    expect(approved.confidence).toBe('likely')
    expect(approved.review_note).toBe('经核验可作较可信线索')
    expect(approved.submitted_by).toBe('陈游客')

    const verifiedMatches = await handleMock<Schemas['PendingPlaceFactPage']>(
      'GET',
      '/places/facts/pending',
      new URLSearchParams({ status: 'verified', q: '陈游客' }),
      null,
      ADMIN_TOKEN,
    )
    expect(verifiedMatches.items.map((item) => item.fact_id)).toEqual(['f-004'])
  })

  it('有来源线索可由投稿创建并升格为 verified', async () => {
    const created = await handleMock<Schemas['PlaceFact']>(
      'POST',
      '/places/p-yuelushuyuan/contributions',
      EMPTY_QUERY(),
      {
        claim: '一条带来源的新投稿线索',
        source: {
          title: '测试来源',
          url: 'https://example.org/source',
          publisher: '测试出版社',
        },
      },
      ADMIN_TOKEN,
    )
    expect(created.confidence).toBe('unverified')

    const approved = await handleMock<PendingPlaceFact>(
      'PATCH',
      `/places/p-yuelushuyuan/facts/${created.id}`,
      EMPTY_QUERY(),
      { action: 'approve', target_confidence: 'verified', verify_note: '来源可查' },
      ADMIN_TOKEN,
    )
    expect(approved.confidence).toBe('verified')
    expect(approved.review_note).toBe('来源可查')
    expect(approved.submitted_by).toBe('审核编辑')
    expect(approved.source?.title).toBe('测试来源')
  })

  it('reject 校验 5–200 字，成功后移到 rejected 并可从三态中查到', async () => {
    const preApproved = await handleMock<PendingPlaceFact>(
      'PATCH',
      '/places/p-yuelushuyuan/facts/f-101',
      EMPTY_QUERY(),
      { action: 'approve', target_confidence: 'likely', verify_note: '先标记为较可信待复核' },
      ADMIN_TOKEN,
    )
    expect(preApproved.review_note).toBe('先标记为较可信待复核')

    await expect(
      handleMock<unknown>(
        'PATCH',
        '/places/p-yuelushuyuan/facts/f-101',
        EMPTY_QUERY(),
        { action: 'reject', target_confidence: 'verified', reject_reason: ' 太短 ' },
        ADMIN_TOKEN,
      ),
    ).rejects.toMatchObject({ status: 422 })
    await expect(
      handleMock<unknown>(
        'PATCH',
        '/places/p-yuelushuyuan/facts/f-101',
        EMPTY_QUERY(),
        {
          action: 'reject',
          target_confidence: 'verified',
          reject_reason: '字'.repeat(MAX_REJECT_REASON_LENGTH + 1),
        },
        ADMIN_TOKEN,
      ),
    ).rejects.toMatchObject({ status: 422 })

    const rejected = await handleMock<PendingPlaceFact>(
      'PATCH',
      '/places/p-yuelushuyuan/facts/f-101',
      EMPTY_QUERY(),
      { action: 'reject', target_confidence: 'verified', reject_reason: '  来源链接无法核验  ' },
      ADMIN_TOKEN,
    )
    expect(rejected.fact_id).toBe('f-101')
    expect(rejected.reject_reason).toBe('来源链接无法核验')
    expect(rejected.review_note).toBeNull()
    expect(rejected.source?.url).toBe('https://example.org/yuelu-zibei')

    const rejectedPage = await handleMock<Schemas['PendingPlaceFactPage']>(
      'GET',
      '/places/facts/pending',
      new URLSearchParams({ status: 'rejected', q: '林溪' }),
      null,
      ADMIN_TOKEN,
    )
    const rejectedItem = rejectedPage.items.find((item) => item.fact_id === 'f-101')
    expect(rejectedItem).toBeDefined()
    expect(rejectedItem?.review_note).toBeNull()

    const pendingAfter = await handleMock<Schemas['PendingPlaceFactPage']>(
      'GET',
      '/places/facts/pending',
      EMPTY_QUERY(),
      null,
      ADMIN_TOKEN,
    )
    expect(pendingAfter.items.some((item) => item.fact_id === 'f-101')).toBe(false)
  })

  it('已核实史实不可通过驳回接口直接删除（409）', async () => {
    await expect(
      handleMock<unknown>(
        'PATCH',
        '/places/p-yuelushuyuan/facts/f-001',
        EMPTY_QUERY(),
        { action: 'reject', target_confidence: 'verified', reject_reason: '来源无法核验' },
        ADMIN_TOKEN,
      ),
    ).rejects.toMatchObject({ status: 409, code: 'FACT_ALREADY_VERIFIED' })
  })
})

describe('文化线索 API 契约', () => {
  type Endpoints = typeof import('@/api/endpoints')
  let endpoints: Endpoints

  beforeAll(async () => {
    vi.resetModules()
    endpoints = await import('@/api/endpoints')
  })

  beforeEach(() => {
    fetchMock.mockReset()
  })

  afterEach(() => {
    fetchMock.mockReset()
  })

  function urlOf(index = 0): string {
    return String(fetchMock.mock.calls[index][0])
  }

  function initOf(index = 0): RequestInit {
    return fetchMock.mock.calls[index][1] as RequestInit
  }

  function bodyOf(index = 0): unknown {
    const raw = initOf(index).body
    return typeof raw === 'string' ? JSON.parse(raw) : undefined
  }

  it('fetchPendingFacts 用 GET /places/facts/pending 并归一化分页', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(200, {
        items: [makeFact({ fact_id: 'f-9' })],
        next_cursor: '20',
      }),
    )

    const page = await endpoints.fetchPendingFacts({
      status: 'rejected',
      q: '岳麓',
      cursor: '20',
      limit: 20,
    })

    expect(urlOf()).toBe(
      '/api/v1/places/facts/pending?status=rejected&q=%E5%B2%B3%E9%BA%93&cursor=20&limit=20',
    )
    expect(initOf().method ?? 'GET').toBe('GET')
    expect(page.items.map((item) => item.fact_id)).toEqual(['f-9'])
    expect(page.nextCursor).toBe('20')
  })

  it('fetchPendingFacts 空参数不拼多余查询串，缺字段归一成空页', async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, {}))

    await expect(endpoints.fetchPendingFacts()).resolves.toEqual({ items: [], nextCursor: null })
    expect(urlOf()).toBe('/api/v1/places/facts/pending')
  })

  it('moderatePlaceFact 用 PATCH 路径并原样发送通过请求体', async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, makeFact({ fact_id: 'f-2', confidence: 'likely' })))

    await endpoints.moderatePlaceFact('p-1', 'f/2', {
      action: 'approve',
      target_confidence: 'likely',
      verify_note: '来源可查',
    })

    expect(urlOf()).toBe('/api/v1/places/p-1/facts/f%2F2')
    expect(initOf().method).toBe('PATCH')
    expect(bodyOf()).toEqual({
      action: 'approve',
      target_confidence: 'likely',
      verify_note: '来源可查',
    })
  })

  it('moderatePlaceFact 驳回请求仍带 target_confidence，满足生成类型', async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, makeFact({ reject_reason: '来源无法核验' })))

    await endpoints.moderatePlaceFact('p-1', 'f-2', buildRejectInput('  来源无法核验  '))

    expect(urlOf()).toBe('/api/v1/places/p-1/facts/f-2')
    expect(initOf().method).toBe('PATCH')
    expect(bodyOf()).toEqual({
      action: 'reject',
      target_confidence: 'verified',
      reject_reason: '来源无法核验',
    })
  })
})

describe('文化线索核验页面渲染', () => {
  it('分段筛选、80 字上限与空态首帧可渲染，不出现演示提示', async () => {
    const { default: ClueReviewPanel } = await import('./ClueReviewPanel.vue')
    const html = await renderToString(createSSRApp(ClueReviewPanel))

    expect(html).toContain('文化线索核验')
    expect(html).toContain('待核验 (pending)')
    expect(html).toContain('已通过 (verified)')
    expect(html).toContain('已驳回 (rejected)')
    expect(html).toContain('maxlength="80"')
    expect(html).toContain('已加载 0 条')
    expect(html).not.toContain('演示数据，接口未接入')
  })

  it('admin 支持 ?tab=clues 直达并保留既有三个 Tab 名称', async () => {
    const { default: Admin } = await import('@/pages/admin/index.vue')
    const Blank = { render: () => null }
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/admin', component: Admin },
        { path: '/login', component: Blank },
        { path: '/routes/:id', component: Blank },
      ],
    })
    await router.push('/admin?tab=clues')
    await router.isReady()
    const app = createSSRApp(Admin)
    app.use(router)
    const html = await renderToString(app)

    expect(html).toContain('审核队列')
    expect(html).toContain('文化线索核验')
    expect(html).toContain('待核验 (pending)')
    expect(html).toContain('已发布路线')
    expect(html).toContain('审计日志')
    expect(html).not.toContain('演示数据，接口未接入')
  })
})
