import { afterEach, describe, expect, it, vi } from 'vitest'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import type { Router } from 'vue-router'

import type { Schemas } from '@/api/types'
import { ApiError } from '@/shared/api'
import { clearMockRouteForkState, clearMockRoutePublication, handleMock } from '@/shared/mock/handlers'
import { ROUTE_NODES } from '@/shared/mock/places'
import { ROUTES } from '@/shared/mock/routes'
import {
  forkActionLabel,
  forkConfirmMessage,
  forkDestination,
  forkErrorMessage,
  forkOutcome,
  forkOutcomeMessage,
  useForkRoute,
} from './use-fork-route'
import ForkConfirmModal from './ForkConfirmModal.vue'

type ForkNodeFixture = (typeof ROUTE_NODES)[string][number] & {
  media_asset_ids?: string[]
  source_ids?: string[]
}

const UUID_A = '11111111-1111-4111-8111-111111111111'
const UUID_B = '22222222-2222-4222-8222-222222222222'
const UUID_C = '33333333-3333-4333-8333-333333333333'
const UUID_D = '44444444-4444-4444-8444-444444444444'
const UUID_E = '55555555-5555-4555-8555-555555555555'
const UUID_F = '66666666-6666-4666-8666-666666666666'
const UUID_G = '77777777-7777-4777-8777-777777777777'
const UUID_H = '88888888-8888-4888-8888-888888888888'
const UUID_I = '99999999-9999-4999-8999-999999999999'

function makeDraft(overrides: Partial<Schemas['RouteDraft']> = {}): Schemas['RouteDraft'] {
  return {
    id: 'd-created',
    route_id: null,
    title: '路线',
    summary: null,
    state: 'EDITING',
    lock_version: 1,
    base_version_id: null,
    ...overrides,
  }
}

function makeRouter() {
  const pushes: unknown[] = []
  const router = {
    push: async (to: unknown) => {
      pushes.push(to)
      return undefined
    },
  } as unknown as Pick<Router, 'push'>
  return { router, pushes }
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

async function renderModal(props: {
  error?: string
  keyReused?: boolean
}): Promise<string> {
  const ctx: Parameters<typeof renderToString>[1] = {}
  const rendered = await renderToString(
    createSSRApp({
      render: () =>
        h(ForkConfirmModal, {
          open: true,
          isAuthor: false,
          submitting: false,
          ...props,
        }),
    }),
    ctx,
  )
  return rendered + (ctx?.teleports?.body ?? '')
}

async function prepareForkedDraft(
  draftId: string,
  token: string,
): Promise<Schemas['Submission']> {
  const submission = await handleMock<Schemas['Submission']>(
    'POST',
    `/route-drafts/${draftId}/submit`,
    new URLSearchParams(),
    {},
    token,
  )
  const tasks = await handleMock<{ items: Schemas['ReviewTask'][] }>(
    'GET',
    '/review/tasks',
    new URLSearchParams({ state: 'OPEN' }),
    undefined,
    'mock-token:u-900',
  )
  const task = tasks.items.find((item) => item.submission_id === submission.id)
  if (!task?.id) throw new Error('review task missing')
  await handleMock(
    'POST',
    `/review/tasks/${task.id}/decision`,
    new URLSearchParams(),
    { action: 'approve' },
    'mock-token:u-900',
  )
  return submission
}

async function publishSubmission(
  submissionId: string,
  token: string,
): Promise<Schemas['Publication']> {
  return handleMock<Schemas['Publication']>(
    'POST',
    `/submissions/${submissionId}/publish`,
    new URLSearchParams(),
    undefined,
    token,
  )
}

async function publishForkedDraft(
  draftId: string,
  token: string,
): Promise<{
  submittedRouteId: Schemas['Submission']['route_id']
  publication: Schemas['Publication']
}> {
  const submission = await prepareForkedDraft(draftId, token)
  const submittedRouteId = submission.route_id
  const publication = await publishSubmission(submission.id, token)
  return { submittedRouteId, publication }
}

const FORK_ROUTE_ORIGINAL = (() => {
  const route = ROUTES.find((item) => item.id === 'r-yuelu')
  const node = ROUTE_NODES['r-yuelu']?.[0] as ForkNodeFixture | undefined
  if (!route || !node) throw new Error('r-yuelu fixture missing')
  return {
    route,
    node,
    title: route.title,
    summary: route.summary,
    cover: route.cover_url,
    channel: route.channel,
    tags: route.theme_tags ? [...route.theme_tags] : route.theme_tags,
    audience: route.audience ? [...route.audience] : route.audience,
    duration: route.duration_minutes,
    cost: route.cost ? { ...route.cost } : route.cost,
    media: node.media_asset_ids ? [...node.media_asset_ids] : node.media_asset_ids,
    sources: node.source_ids ? [...node.source_ids] : node.source_ids,
  }
})()

function restoreForkRouteFields(): void {
  const { route, node, ...original } = FORK_ROUTE_ORIGINAL
  route.title = original.title
  route.summary = original.summary
  route.cover_url = original.cover
  route.channel = original.channel
  route.theme_tags = original.tags ? [...original.tags] : original.tags
  route.audience = original.audience ? [...original.audience] : original.audience
  route.duration_minutes = original.duration
  route.cost = original.cost ? { ...original.cost } : original.cost
  if (original.media === undefined) delete node.media_asset_ids
  else node.media_asset_ids = [...original.media]
  if (original.sources === undefined) delete node.source_ids
  else node.source_ids = [...original.sources]
}

function installForkFixture() {
  const { route, node } = FORK_ROUTE_ORIGINAL
  clearMockRoutePublication('r-yuelu')
  restoreForkRouteFields()
  route.cover_url = 'https://example.test/r-yuelu-cover.jpg'
  node.media_asset_ids = ['asset-a', 'asset-b']
  node.source_ids = ['source-a', 'source-b']
  return () => {
    clearMockRoutePublication('r-yuelu')
    restoreForkRouteFields()
  }
}

describe('route fork 文案与结果判定', () => {
  it('按作者身份给出精确的操作文案和确认说明', () => {
    expect(forkActionLabel(true)).toBe('修订新版')
    expect(forkActionLabel(false)).toBe('复制为草稿')
    expect(forkConfirmMessage(true)).toBe(
      '将基于当前线上版本生成新草稿并关联原路线，修改提审发布后更新线上版本；审发前线上版本不受影响。',
    )
    expect(forkConfirmMessage(false)).toBe(
      '将复制为你的独立新草稿（不含原路线评论、收藏、封面与原作者节点配图），原路线不受影响。',
    )
  })

  it('按响应 route_id 判定作者新版本或独立路线，并跳 authoring 路由', () => {
    expect(forkOutcome(makeDraft({ route_id: 'r-yuelu' }))).toBe('revision')
    expect(forkOutcome(makeDraft({ route_id: null }))).toBe('independent')
    expect(forkOutcome(makeDraft({ route_id: undefined }))).toBe('independent')
    expect(forkOutcomeMessage('revision')).toContain('审发前线上版本不受影响')
    expect(forkOutcomeMessage('independent')).toContain('原路线不受影响')
    expect(forkDestination(makeDraft({ id: 'd-abc' }))).toBe('/authoring/d-abc')
    expect(forkDestination(makeDraft({ id: 'd/abc' }))).toBe('/authoring/d%2Fabc')
    expect(forkDestination(makeDraft({ id: 'd-abc' }))).not.toContain('?draft=')
  })

  it('把 401/404/网络错误/409 幂等键复用映射为可读的就地提示', () => {
    expect(forkErrorMessage(new ApiError(401, 'UNAUTHORIZED', '登录失效'))).toBe(
      '登录已失效，请重新登录后再试。',
    )
    expect(forkErrorMessage(new ApiError(404, 'ROUTE_NOT_FOUND', '路线不存在或已下线'))).toBe(
      '路线不存在或已下线',
    )
    expect(
      forkErrorMessage(new ApiError(409, 'IDEMPOTENCY_KEY_REUSED', '这个 Idempotency-Key 已用于另一条路线')),
    ).toBe('这次确认的 Idempotency-Key 已用于另一条路线，请关闭后重新发起确认。')
    expect(forkErrorMessage(new ApiError(0, 'NETWORK_ERROR', '网络连接失败'))).toBe(
      '网络异常，请检查网络后重试。',
    )
    expect(forkErrorMessage(new TypeError('Failed to fetch'))).toBe('网络异常，请检查网络后重试。')
  })
})

describe('useForkRoute 确认与重试', () => {
  it('未登录直接跳登录页，不生成 key、不弹框、不发请求', () => {
    const { router, pushes } = makeRouter()
    let keyCalls = 0
    const fork = vi.fn(async () => makeDraft())
    const flow = useForkRoute({
      router,
      currentPath: '/routes/r-yuelu?tab=1',
      loggedIn: () => false,
      fork,
      generateKey: () => {
        keyCalls += 1
        return UUID_A
      },
    })

    flow.open({ routeId: 'r-yuelu', isAuthor: false })

    expect(pushes).toEqual([
      { path: '/login', query: { redirect: '/routes/r-yuelu?tab=1' } },
    ])
    expect(flow.isOpen.value).toBe(false)
    expect(keyCalls).toBe(0)
    expect(fork).not.toHaveBeenCalled()
  })

  it('同一确认复用 key，提交中禁止关闭和重复提交，失败重试复用 key，成功后跳转', async () => {
    const { router, pushes } = makeRouter()
    const keys = [UUID_A, UUID_B]
    let keyIndex = 0
    let pending = deferred<Schemas['RouteDraft']>()
    const fork = vi.fn((_routeId: string, _key: string) => pending.promise)
    const flow = useForkRoute({
      router,
      currentPath: '/routes/r-yuelu',
      loggedIn: () => true,
      fork,
      generateKey: () => keys[keyIndex++]!,
    })

    flow.open({ routeId: 'r-yuelu', isAuthor: true })
    flow.open({ routeId: 'r-yuelu', isAuthor: true })
    flow.open({ routeId: 'r-laocheng', isAuthor: false })
    expect(flow.isOpen.value).toBe(true)
    expect(flow.activeRouteId.value).toBe('r-yuelu')
    expect(flow.activeIsAuthor.value).toBe(true)
    expect(keyIndex).toBe(1)

    const first = flow.confirm()
    const duplicate = flow.confirm()
    expect(fork).toHaveBeenCalledTimes(1)
    expect(fork.mock.calls[0]![1]).toBe(UUID_A)
    expect(flow.submitting.value).toBe(true)

    flow.close()
    expect(flow.isOpen.value).toBe(true)

    pending.reject(new ApiError(0, 'NETWORK_ERROR', '网络连接失败，请检查网络后重试'))
    await first
    await duplicate

    expect(flow.submitting.value).toBe(false)
    expect(flow.isOpen.value).toBe(true)
    expect(flow.errorText.value).toBe('网络异常，请检查网络后重试。')

    pending = deferred<Schemas['RouteDraft']>()
    const retry = flow.confirm()
    expect(fork).toHaveBeenCalledTimes(2)
    expect(fork.mock.calls[1]![1]).toBe(UUID_A)
    pending.resolve(makeDraft({ id: 'd-revision', route_id: 'r-yuelu' }))
    await retry

    expect(flow.outcome.value).toBe('revision')
    expect(flow.outcomeText.value).toBe(forkOutcomeMessage('revision'))
    expect(flow.isOpen.value).toBe(false)
    expect(flow.activeRouteId.value).toBeNull()
    expect(flow.activeIsAuthor.value).toBe(false)
    expect(flow.isKeyReused.value).toBe(false)
    expect(pushes.at(-1)).toBe('/authoring/d-revision')

    flow.open({ routeId: 'r-yuelu', isAuthor: true })
    expect(keyIndex).toBe(2)
    pending = deferred<Schemas['RouteDraft']>()
    const next = flow.confirm()
    expect(fork).toHaveBeenCalledTimes(3)
    expect(fork.mock.calls[2]![1]).toBe(UUID_B)
    pending.resolve(makeDraft({ id: 'd-independent', route_id: null }))
    await next

    expect(flow.outcome.value).toBe('independent')
    expect(flow.outcomeText.value).toBe(forkOutcomeMessage('independent'))
    expect(pushes.at(-1)).toBe('/authoring/d-independent')
  })

  it('401、404 与 409 幂等键复用都保留确认框并就地显示原因', async () => {
    const cases = [
      {
        error: new ApiError(401, 'UNAUTHORIZED', '登录失效'),
        text: '登录已失效，请重新登录后再试。',
        keyReused: false,
      },
      {
        error: new ApiError(404, 'ROUTE_NOT_FOUND', '路线不存在或已下线'),
        text: '路线不存在或已下线',
        keyReused: false,
      },
      {
        error: new ApiError(409, 'IDEMPOTENCY_KEY_REUSED', '这个 Idempotency-Key 已用于另一条路线'),
        text: '这次确认的 Idempotency-Key 已用于另一条路线，请关闭后重新发起确认。',
        keyReused: true,
      },
    ]

    for (const item of cases) {
      const { router } = makeRouter()
      const flow = useForkRoute({
        router,
        currentPath: '/routes/r-yuelu',
        loggedIn: () => true,
        generateKey: () => UUID_A,
        fork: async () => {
          throw item.error
        },
      })
      flow.open({ routeId: 'r-yuelu', isAuthor: false })
      await flow.confirm()
      expect(flow.isOpen.value).toBe(true)
      expect(flow.submitting.value).toBe(false)
      expect(flow.errorText.value).toBe(item.text)
      expect(flow.isKeyReused.value).toBe(item.keyReused)
    }
  })

  it('409 幂等键复用后阻止复用旧 key，关闭重开生成新 key 并成功', async () => {
    const { router, pushes } = makeRouter()
    const keys = [UUID_G, UUID_H]
    let keyIndex = 0
    const fork = vi
      .fn<(routeId: string, key: string) => Promise<Schemas['RouteDraft']>>()
      .mockRejectedValueOnce(new ApiError(409, 'IDEMPOTENCY_KEY_REUSED', 'key reused'))
      .mockResolvedValueOnce(makeDraft({ id: 'd-recovered', route_id: null }))
    const flow = useForkRoute({
      router,
      currentPath: '/routes/r-yuelu',
      loggedIn: () => true,
      fork,
      generateKey: () => keys[keyIndex++]!,
    })

    flow.open({ routeId: 'r-yuelu', isAuthor: false })
    await flow.confirm()
    expect(flow.isOpen.value).toBe(true)
    expect(flow.isKeyReused.value).toBe(true)
    expect(flow.errorText.value).toContain('关闭后重新发起确认')
    expect(fork).toHaveBeenCalledTimes(1)
    expect(fork.mock.calls[0]![1]).toBe(UUID_G)

    await flow.confirm()
    expect(fork).toHaveBeenCalledTimes(1)
    expect(keyIndex).toBe(1)

    flow.close()
    expect(flow.isOpen.value).toBe(false)
    expect(flow.isKeyReused.value).toBe(false)
    expect(flow.activeRouteId.value).toBeNull()

    flow.open({ routeId: 'r-yuelu', isAuthor: false })
    expect(keyIndex).toBe(2)
    await flow.confirm()
    expect(fork).toHaveBeenCalledTimes(2)
    expect(fork.mock.calls[1]![1]).toBe(UUID_H)
    expect(pushes.at(-1)).toBe('/authoring/d-recovered')
  })
})

describe('ForkConfirmModal 失败动作', () => {
  it('409 幂等键复用只提供关闭后重新发起，不提供复用旧 key 的重试', async () => {
    const html = await renderModal({
      error: '这次确认的 Idempotency-Key 已用于另一条路线，请关闭后重新发起确认。',
      keyReused: true,
    })
    expect(html).toContain('关闭后重新发起')
    expect(html).not.toContain('重试')
  })

  it('401/404 与网络错误仍提供同一次确认内的重试', async () => {
    for (const error of [
      '登录已失效，请重新登录后再试。',
      '原路线不存在或已下线，无法创建草稿。',
      '网络异常，请检查网络后重试。',
    ]) {
      const html = await renderModal({ error, keyReused: false })
      expect(html).toContain('重试')
      expect(html).not.toContain('关闭后重新发起')
    }
  })
});

describe('mock /routes/:route_id/fork', () => {
  it('作者返回严格 RouteDraft；发布保留频道/封面，节点媒体与来源复制，同 key 重放同一草稿', async () => {
    const restore = installForkFixture()
    let createdId: string | undefined
    try {
      const created = await handleMock<Schemas['RouteDraft']>(
        'POST',
        '/routes/r-yuelu/fork',
        new URLSearchParams(),
        undefined,
        'mock-token:u-900',
        { idempotencyKey: UUID_A },
      )
      expect(Object.keys(created).sort()).toEqual([
        'audience',
        'base_version_id',
        'cover_url',
        'duration_minutes',
        'id',
        'lock_version',
        'route_id',
        'state',
        'summary',
        'theme_tags',
        'title',
        'updated_at',
      ])
      createdId = created.id
      expect(created.route_id).toBe('r-yuelu')
      expect(created.cover_url).toBe('https://example.test/r-yuelu-cover.jpg')
      expect(created.state).toBe('EDITING')
      expect(created.lock_version).toBe(1)
      expect(created.base_version_id).toBe('v-r-yuelu-3')

      const detail = await handleMock<Schemas['RouteDraftDetail']>(
        'GET',
        `/route-drafts/${created.id}`,
        new URLSearchParams(),
        undefined,
        'mock-token:u-900',
      )
      expect(detail.nodes?.[0]?.media_asset_ids).toEqual(['asset-a', 'asset-b'])
      expect(detail.nodes?.[0]?.source_ids).toEqual(['source-a', 'source-b'])
      expect(detail.nodes?.[0]?.note).toBeTruthy()
      expect(detail.nodes?.length).toBe(ROUTE_NODES['r-yuelu']!.length)

      const replay = await handleMock<Schemas['RouteDraft']>(
        'POST',
        '/routes/r-yuelu/fork',
        new URLSearchParams(),
        undefined,
        'mock-token:u-900',
        { idempotencyKey: UUID_A },
      )
      expect(replay.id).toBe(created.id)
      expect(replay.route_id).toBe('r-yuelu')

      await handleMock<Schemas['RouteDraft']>(
        'PATCH',
        `/route-drafts/${created.id}`,
        new URLSearchParams(),
        {
          title: '岳麓山修订版',
          summary: '修订后的路线摘要',
          theme_tags: ['历史', '修订'],
          audience: ['family', 'student'],
          duration_minutes: 240,
        },
        'mock-token:u-900',
      )
      await handleMock<Schemas['RouteDraftDetail']>(
        'PUT',
        `/route-drafts/${created.id}/nodes`,
        new URLSearchParams(),
        {
          nodes: [
            { place_id: 'p-yuelushuyuan', stay_minutes: 120, transport: 'walk', price_min: 5000, price_max: 5000 },
            { place_id: 'p-aiwanting', stay_minutes: 30, transport: 'walk', price_min: 100, price_max: 200 },
          ],
        },
        'mock-token:u-900',
      )
      const routesBefore = await handleMock<{ items: Schemas['RouteSummary'][] }>(
        'GET',
        '/routes',
        new URLSearchParams(),
        undefined,
        'mock-token:u-900',
      )
      const beforeRoute = routesBefore.items.find((route) => route.id === 'r-yuelu')
      const originalAuthor = beforeRoute?.author ? { ...beforeRoute.author } : null
      const originalCommentCount = beforeRoute?.comment_count
      const originalFavoriteCount = beforeRoute?.favorite_count
      expect(originalAuthor).toEqual({ id: 'u-900', username: '平台编辑部' })
      expect(originalCommentCount).toBe(3)
      expect(originalFavoriteCount).toBe(42)

      const submission = await prepareForkedDraft(created.id, 'mock-token:u-900')
      expect(submission.route_id).toBe('r-yuelu')
      const submissionDetail = await handleMock<Schemas['SubmissionDetail']>(
        'GET',
        `/submissions/${submission.id}`,
        new URLSearchParams(),
        undefined,
        'mock-token:u-900',
      )
      expect(submissionDetail.current_publication_id).toBe('pub-r-yuelu')

      await expect(publishSubmission(submission.id, 'mock-token:u-900')).rejects.toMatchObject({
        status: 409,
        code: 'ROUTE_ALREADY_PUBLISHED',
      })

      const unpublished = await handleMock<Schemas['Publication']>(
        'POST',
        `/publications/${submissionDetail.current_publication_id}/unpublish`,
        new URLSearchParams(),
        { reason: '升级到第二版路线' },
        'mock-token:u-900',
      )
      expect(unpublished.state).toBe('UNPUBLISHED')
      expect(unpublished.id).toBe(submissionDetail.current_publication_id)
      const unpublishedHistory = await handleMock<{ items: Schemas['PublicationSummary'][] }>(
        'GET',
        '/publications',
        new URLSearchParams({ state: 'UNPUBLISHED' }),
        undefined,
        'mock-token:u-900',
      )
      const unpublishedRecord = unpublishedHistory.items.find((item) => item.route_id === 'r-yuelu')
      expect(unpublishedRecord?.id).toBe(unpublished.id)
      expect(unpublishedRecord?.state).toBe('UNPUBLISHED')
      expect(unpublishedRecord?.unpublished_reason).toBe('升级到第二版路线')
      const routesAfterUnpublish = await handleMock<{ items: Schemas['RouteSummary'][] }>(
        'GET',
        '/routes',
        new URLSearchParams(),
        undefined,
        'mock-token:u-900',
      )
      expect(routesAfterUnpublish.items.find((route) => route.id === 'r-yuelu')).toBeUndefined()
      await expect(
        handleMock('GET', '/routes/r-yuelu', new URLSearchParams(), undefined, 'mock-token:u-900'),
      ).rejects.toMatchObject({ status: 404, code: 'ROUTE_NOT_FOUND' })

      const published = await publishSubmission(submission.id, 'mock-token:u-900')
      expect(published.id).not.toBe(unpublished.id)
      const routes = await handleMock<{ items: Schemas['RouteSummary'][] }>(
        'GET',
        '/routes',
        new URLSearchParams(),
        undefined,
        'mock-token:u-900',
      )
      const publishedRoute = routes.items.find((route) => route.id === published.route_id)
      expect(published.route_id).toBe('r-yuelu')
      expect(routes.items).toHaveLength(routesBefore.items.length)
      expect(routes.items.filter((route) => route.id === 'r-yuelu')).toHaveLength(1)
      expect(publishedRoute?.author).toEqual(originalAuthor)
      expect(publishedRoute?.comment_count).toBe(originalCommentCount)
      expect(publishedRoute?.favorite_count).toBe(originalFavoriteCount)
      expect(publishedRoute?.title).toBe('岳麓山修订版')
      expect(publishedRoute?.summary).toBe('修订后的路线摘要')
      expect(publishedRoute?.theme_tags).toEqual(['历史', '修订'])
      expect(publishedRoute?.audience).toEqual(['family', 'student'])
      expect(publishedRoute?.duration_minutes).toBe(240)
      expect(publishedRoute?.cost?.min_total).toBe(5100)
      expect(publishedRoute?.cost?.max_total).toBe(5200)
      expect(publishedRoute?.channel).toBe('official')
      expect(publishedRoute?.cover_url).toBe('https://example.test/r-yuelu-cover.jpg')
      const publishedDetail = await handleMock<Schemas['RouteDetail']>(
        'GET',
        '/routes/r-yuelu',
        new URLSearchParams(),
        undefined,
        'mock-token:u-900',
      )
      expect(publishedDetail.version_id).toBe(submission.version_id)
      expect(publishedDetail.content_hash).toBe(submission.content_hash)
      expect(publishedDetail.title).toBe('岳麓山修订版')
      expect(publishedDetail.summary).toBe('修订后的路线摘要')
      expect(publishedDetail.channel).toBe('official')
      expect(publishedDetail.cover_url).toBe('https://example.test/r-yuelu-cover.jpg')
      const publishedItems = publishedDetail.days?.[0]?.items ?? []
      expect(publishedItems).toHaveLength(2)
      expect(publishedItems[0]).toMatchObject({
        stay_minutes: 120,
        transport: 'walk',
        price_min: 5000,
        price_max: 5000,
      })
      expect(publishedItems[0]?.place?.id).toBe('p-yuelushuyuan')
      expect(publishedItems[1]?.place?.id).toBe('p-aiwanting')
      const stablePublishedAt = publishedDetail.published_at
      expect(stablePublishedAt).toBeTruthy()
      const publishedDetailAgain = await handleMock<Schemas['RouteDetail']>(
        'GET',
        '/routes/r-yuelu',
        new URLSearchParams(),
        undefined,
        'mock-token:u-900',
      )
      expect(publishedDetailAgain.published_at).toBe(stablePublishedAt)
      const allPublications = async () =>
        (
          await handleMock<{ items: Schemas['PublicationSummary'][] }>(
            'GET',
            '/publications',
            new URLSearchParams(),
            undefined,
            'mock-token:u-900',
          )
        ).items.filter((item) => item.route_id === 'r-yuelu')
      const publicationsAfterPublish = await allPublications()
      expect(publicationsAfterPublish).toHaveLength(2)
      expect(new Set(publicationsAfterPublish.map((item) => item.id)).size).toBe(2)
      const publishedRecord = publicationsAfterPublish.find((item) => item.id === published.id)
      expect(publishedRecord?.state).toBe('PUBLISHED')
      expect(publishedRecord?.version_id).toBe(submission.version_id)
      expect(publishedRecord?.published_at).toBe(stablePublishedAt)
      const historicalRecord = publicationsAfterPublish.find((item) => item.id === unpublished.id)
      expect(historicalRecord?.state).toBe('UNPUBLISHED')
      expect(historicalRecord?.version_id).toBe(unpublished.version_id)
      expect(historicalRecord?.version_id).not.toBe(submission.version_id)
      expect(historicalRecord?.unpublished_reason).toBe('升级到第二版路线')
      const publishedOnly = await handleMock<{ items: Schemas['PublicationSummary'][] }>(
        'GET',
        '/publications',
        new URLSearchParams({ state: 'PUBLISHED' }),
        undefined,
        'mock-token:u-900',
      )
      expect(publishedOnly.items.filter((item) => item.route_id === 'r-yuelu')).toHaveLength(1)
      expect(publishedOnly.items.find((item) => item.route_id === 'r-yuelu')?.id).toBe(published.id)
      const unpublishedAfterPublish = await handleMock<{ items: Schemas['PublicationSummary'][] }>(
        'GET',
        '/publications',
        new URLSearchParams({ state: 'UNPUBLISHED' }),
        undefined,
        'mock-token:u-900',
      )
      const unpublishedAfterRecords = unpublishedAfterPublish.items.filter(
        (item) => item.route_id === 'r-yuelu',
      )
      expect(unpublishedAfterRecords).toHaveLength(1)
      expect(unpublishedAfterRecords[0]?.id).toBe(unpublished.id)
      const allAfterPublish = await handleMock<{ items: Schemas['PublicationSummary'][] }>(
        'GET',
        '/publications',
        new URLSearchParams({ state: 'ALL' }),
        undefined,
        'mock-token:u-900',
      )
      expect(allAfterPublish.items.filter((item) => item.route_id === 'r-yuelu')).toHaveLength(2)
      const submissionAfterPublish = await handleMock<Schemas['SubmissionDetail']>(
        'GET',
        `/submissions/${submission.id}`,
        new URLSearchParams(),
        undefined,
        'mock-token:u-900',
      )
      expect(submissionAfterPublish.current_publication_id).toBe(published.id)

      // 旧 publication id 只操作自己的历史记录，不能下线当前 v2。
      await expect(
        handleMock(
          'POST',
          `/publications/${unpublished.id}/unpublish`,
          new URLSearchParams(),
          { reason: '旧历史记录不应影响当前版本' },
          'mock-token:u-900',
        ),
      ).rejects.toMatchObject({ status: 409, code: 'PUBLICATION_NOT_PUBLISHED' })
      const detailAfterOldAttempt = await handleMock<Schemas['RouteDetail']>(
        'GET',
        '/routes/r-yuelu',
        new URLSearchParams(),
        undefined,
        'mock-token:u-900',
      )
      expect(detailAfterOldAttempt.version_id).toBe(submission.version_id)
      expect(await allPublications()).toHaveLength(2)

      // 下线当前 v2 后再发布：每次发布新增唯一记录，不覆盖 v1/v2 历史。
      const unpublishedV2 = await handleMock<Schemas['Publication']>(
        'POST',
        `/publications/${published.id}/unpublish`,
        new URLSearchParams(),
        { reason: '再次下线第二版路线' },
        'mock-token:u-900',
      )
      expect(unpublishedV2.id).toBe(published.id)
      expect(unpublishedV2.state).toBe('UNPUBLISHED')
      await expect(
        handleMock('GET', '/routes/r-yuelu', new URLSearchParams(), undefined, 'mock-token:u-900'),
      ).rejects.toMatchObject({ status: 404, code: 'ROUTE_NOT_FOUND' })
      const republished = await publishSubmission(submission.id, 'mock-token:u-900')
      expect(republished.id).not.toBe(unpublished.id)
      expect(republished.id).not.toBe(published.id)
      expect(republished.state).toBe('PUBLISHED')
      const republishedDetail = await handleMock<Schemas['RouteDetail']>(
        'GET',
        '/routes/r-yuelu',
        new URLSearchParams(),
        undefined,
        'mock-token:u-900',
      )
      expect(republishedDetail.version_id).toBe(submission.version_id)
      expect(republishedDetail.published_at).toBe(republished.published_at)
      const historyAfterRepublish = await allPublications()
      expect(historyAfterRepublish).toHaveLength(3)
      expect(new Set(historyAfterRepublish.map((item) => item.id)).size).toBe(3)
      expect(historyAfterRepublish.filter((item) => item.state === 'PUBLISHED')).toHaveLength(1)
      expect(historyAfterRepublish.find((item) => item.state === 'PUBLISHED')?.id).toBe(republished.id)
      expect(historyAfterRepublish.filter((item) => item.state === 'UNPUBLISHED')).toHaveLength(2)
      const finalSubmission = await handleMock<Schemas['SubmissionDetail']>(
        'GET',
        `/submissions/${submission.id}`,
        new URLSearchParams(),
        undefined,
        'mock-token:u-900',
      )
      expect(finalSubmission.current_publication_id).toBe(republished.id)
    } finally {
      restore()
      if (createdId) clearMockRouteForkState({ draftIds: [createdId] })
    }
  })

  it('非作者返回严格 RouteDraft，发布为 channel=user 且封面清空，节点媒体清空但来源保留', async () => {
    const restore = installForkFixture()
    const draftIds: string[] = []
    let publishedRouteId: string | undefined
    try {
      const created = await handleMock<Schemas['RouteDraft']>(
        'POST',
        '/routes/r-yuelu/fork',
        new URLSearchParams(),
        undefined,
        'mock-token:u-001',
        { idempotencyKey: UUID_B },
      )
      expect(Object.keys(created).sort()).toEqual([
        'audience',
        'base_version_id',
        'cover_url',
        'duration_minutes',
        'id',
        'lock_version',
        'route_id',
        'state',
        'summary',
        'theme_tags',
        'title',
        'updated_at',
      ])
      draftIds.push(created.id)
      expect(created.route_id).toBeNull()
      expect(created.cover_url).toBeNull()
      expect(created.base_version_id).toBe('v-r-yuelu-3')

      const detail = await handleMock<Schemas['RouteDraftDetail']>(
        'GET',
        `/route-drafts/${created.id}`,
        new URLSearchParams(),
        undefined,
        'mock-token:u-001',
      )
      expect(detail.nodes?.[0]?.media_asset_ids).toEqual([])
      expect(detail.nodes?.[0]?.source_ids).toEqual(['source-a', 'source-b'])

      const routesBefore = await handleMock<{ items: Schemas['RouteSummary'][] }>(
        'GET',
        '/routes',
        new URLSearchParams(),
        undefined,
        'mock-token:u-001',
      )
      const { submittedRouteId, publication: published } = await publishForkedDraft(created.id, 'mock-token:u-001')
      publishedRouteId = published.route_id ?? undefined
      const routes = await handleMock<{ items: Schemas['RouteSummary'][] }>(
        'GET',
        '/routes',
        new URLSearchParams(),
        undefined,
        'mock-token:u-001',
      )
      const publishedRoute = routes.items.find((route) => route.id === published.route_id)
      expect(submittedRouteId).toBeNull()
      expect(typeof published.route_id).toBe('string')
      expect(published.route_id).not.toBe('r-yuelu')
      expect(routes.items).toHaveLength(routesBefore.items.length + 1)
      expect(routes.items.filter((route) => route.id === 'r-yuelu')).toHaveLength(1)
      expect(routes.items.filter((route) => route.id === published.route_id)).toHaveLength(1)
      expect(publishedRoute?.channel).toBe('user')
      expect(publishedRoute?.cover_url).toBeNull()
      const publishedDetail = await handleMock<Schemas['RouteDetail']>(
        'GET',
        `/routes/${published.route_id}`,
        new URLSearchParams(),
        undefined,
        'mock-token:u-001',
      )
      const sourcePlaceIds = ROUTE_NODES['r-yuelu']!.map((node) => node.placeId)
      expect(publishedDetail.title).toBe(publishedRoute?.title)
      expect(publishedDetail.version_id).toBe(published.version_id)
      expect(publishedDetail.content_hash).toBe(published.content_hash)
      expect(publishedDetail.days?.[0]?.items?.map((item) => item.place?.id)).toEqual(sourcePlaceIds)
      expect(publishedDetail.days?.[0]?.items?.[0]?.source_ids).toEqual(['source-a', 'source-b'])
      const dynamicFork = await handleMock<Schemas['RouteDraft']>(
        'POST',
        `/routes/${published.route_id}/fork`,
        new URLSearchParams(),
        undefined,
        'mock-token:u-001',
        { idempotencyKey: UUID_G },
      )
      draftIds.push(dynamicFork.id)
      expect(dynamicFork.route_id).toBe(published.route_id)
      const dynamicForkDetail = await handleMock<Schemas['RouteDraftDetail']>(
        'GET',
        `/route-drafts/${dynamicFork.id}`,
        new URLSearchParams(),
        undefined,
        'mock-token:u-001',
      )
      expect(dynamicForkDetail.nodes?.map((node) => node.place?.id)).toEqual(sourcePlaceIds)
      expect(dynamicForkDetail.nodes?.[0]?.source_ids).toEqual(['source-a', 'source-b'])
    } finally {
      clearMockRouteForkState({
        routeIds: publishedRouteId ? [publishedRouteId] : [],
        draftIds,
      })
      restore()
    }
  })

  it('同一 Idempotency-Key 用于另一条路线返回 409 IDEMPOTENCY_KEY_REUSED', async () => {
    await handleMock<Schemas['RouteDraft']>(
      'POST',
      '/routes/r-yuelu/fork',
      new URLSearchParams(),
      undefined,
      'mock-token:u-900',
      { idempotencyKey: UUID_C },
    )
    await expect(
      handleMock<Schemas['RouteDraft']>(
        'POST',
        '/routes/r-laocheng/fork',
        new URLSearchParams(),
        undefined,
        'mock-token:u-900',
        { idempotencyKey: UUID_C },
      ),
    ).rejects.toMatchObject({ status: 409, code: 'IDEMPOTENCY_KEY_REUSED' })
  })

  it('未登录、缺少或非 UUID key、路线不存在分别返回 401/422/404', async () => {
    await expect(
      handleMock('POST', '/routes/r-yuelu/fork', new URLSearchParams(), undefined, null, {
        idempotencyKey: UUID_D,
      }),
    ).rejects.toMatchObject({ status: 401, code: 'UNAUTHORIZED' })

    await expect(
      handleMock('POST', '/routes/r-yuelu/fork', new URLSearchParams(), undefined, 'mock-token:u-900', {}),
    ).rejects.toMatchObject({ status: 422, code: 'VALIDATION_FAILED' })

    await expect(
      handleMock('POST', '/routes/r-yuelu/fork', new URLSearchParams(), undefined, 'mock-token:u-900', {
        idempotencyKey: 'not-a-uuid',
      }),
    ).rejects.toMatchObject({ status: 422, code: 'VALIDATION_FAILED' })

    await expect(
      handleMock('POST', '/routes/r-missing/fork', new URLSearchParams(), undefined, 'mock-token:u-900', {
        idempotencyKey: UUID_E,
      }),
    ).rejects.toMatchObject({ status: 404, code: 'ROUTE_NOT_FOUND' })
  })
})

describe('mock 请求层幂等键开关', () => {
  afterEach(() => {
    vi.unstubAllEnvs()
  })

  it('idempotent:false 不自动生成 key，显式传入的 key 仍保留', async () => {
    vi.stubEnv('VITE_USE_MOCK', 'true')
    vi.resetModules()
    const apiMod = await import('@/shared/api')
    apiMod.setToken('mock-token:u-001')
    try {
      await expect(
        apiMod.request('/routes/r-laocheng/fork', { method: 'POST', idempotent: false }),
      ).rejects.toMatchObject({ status: 422, code: 'VALIDATION_FAILED' })

      const draft = await apiMod.request<Schemas['RouteDraft']>('/routes/r-laocheng/fork', {
        method: 'POST',
        idempotent: false,
        idempotencyKey: UUID_I,
      })
      expect(draft.route_id).toBeNull()
    } finally {
      apiMod.setToken(null)
    }
  })
})

describe('forkRoute 真实请求路径', () => {
  afterEach(() => {
    vi.unstubAllEnvs()
    vi.unstubAllGlobals()
  })

  it('POST /routes/{route_id}/fork，无请求体且携带显式 Idempotency-Key', async () => {
    const responseDraft = makeDraft({ id: 'd-real', route_id: null })
    const fetchMock = vi.fn(
      async (_url: string, _init: RequestInit) =>
        new Response(JSON.stringify(responseDraft), {
          status: 201,
          headers: { 'Content-Type': 'application/json' },
        }),
    )
    vi.stubGlobal('fetch', fetchMock)
    vi.stubEnv('VITE_USE_MOCK', 'false')
    vi.resetModules()

    const { forkRoute } = await import('@/api/endpoints')
    const result = await forkRoute('r-001', UUID_F)

    expect(result.id).toBe('d-real')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0]!
    expect(url).toBe('/api/v1/routes/r-001/fork')
    expect(init.method).toBe('POST')
    expect(init.body).toBeUndefined()
    expect((init.headers as Headers).get('Idempotency-Key')).toBe(UUID_F)
    expect((init.headers as Headers).get('Content-Type')).toBeNull()
  })
})
