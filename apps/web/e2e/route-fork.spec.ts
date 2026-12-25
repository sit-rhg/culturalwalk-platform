import { expect, test, type Page } from '@playwright/test'

/**
 * U-03：已发布路线 Fork 入口的浏览器验收。
 *
 * 页面 API 用 page.route 在浏览器网络层模拟，才能精确断言 Idempotency-Key 请求头与失败注入；
 * 另有一条用例在浏览器内调用 mock handlers，覆盖作者/非作者草稿继承与发布结果。
 */

const ROUTE_ID = 'r-yuelu'
const ROUTE_TITLE = '岳麓山文化漫步'
const AUTHOR_COPY =
  '将基于当前线上版本生成新草稿并关联原路线，修改提审发布后更新线上版本；审发前线上版本不受影响。'
const NON_AUTHOR_COPY =
  '将复制为你的独立新草稿（不含原路线评论、收藏、封面与原作者节点配图），原路线不受影响。'
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const FORK_PATH = `/routes/${ROUTE_ID}/fork`

type Role = 'user' | 'editor' | 'admin'

interface UserFixture {
  id: string
  username: string
  role: Role
}

interface RouteFixture {
  id: string
  title: string
  summary: string | null
  cover_url: string | null
  channel: 'official' | 'user'
  author: { id: string; username: string }
  theme_tags: string[]
  duration_minutes: number
  comment_count: number
  favorite_count: number
  days: unknown[]
  is_favorited: boolean
  version_id: string
}

interface DraftFixture {
  id: string
  route_id: string | null
  title: string
  summary: string | null
  theme_tags: string[]
  duration_minutes: number
  state: 'EDITING'
  lock_version: number
  base_version_id: string | null
  updated_at: string
  nodes: unknown[]
}

interface PublishedRouteFixture {
  id: string
  title: string
  summary: string | null
  cover_url: string | null
  channel: 'official' | 'user'
  author: { id: string; username: string }
  theme_tags: string[]
  duration_minutes: number
  comment_count: number
  favorite_count: number
}

interface ApiCall {
  method: string
  path: string
  search: string
  headers: Record<string, string>
  postData: string | null
}

interface ApiReply {
  status?: number
  body?: unknown
  abort?: 'failed' | 'connectionrefused' | 'timedout'
  wait?: Promise<void>
}

type ForkResponder = (call: ApiCall, index: number) => ApiReply | Promise<ApiReply>

const AUTHOR: UserFixture = { id: 'u-900', username: '审核编辑', role: 'admin' }
const VIEWER: UserFixture = { id: 'u-001', username: '文化漫步者', role: 'user' }

function routeDetail(author: UserFixture): RouteFixture {
  return {
    id: ROUTE_ID,
    title: ROUTE_TITLE,
    summary: '岳麓山文化漫步摘要',
    cover_url: null,
    channel: 'official',
    author: { id: author.id, username: author.username },
    theme_tags: [],
    duration_minutes: 120,
    comment_count: 0,
    favorite_count: 0,
    days: [],
    is_favorited: false,
    version_id: 'v-r-yuelu-e2e',
  }
}

function draftDetail(id: string, routeId: string | null): DraftFixture {
  return {
    id,
    route_id: routeId,
    title: `${ROUTE_TITLE}（E2E 草稿）`,
    summary: null,
    theme_tags: [],
    duration_minutes: 120,
    state: 'EDITING',
    lock_version: 1,
    base_version_id: 'v-r-yuelu-e2e',
    updated_at: '2026-12-25T00:00:00Z',
    nodes: [],
  }
}

function publishedRoute(): PublishedRouteFixture {
  return {
    id: ROUTE_ID,
    title: ROUTE_TITLE,
    summary: null,
    cover_url: null,
    channel: 'official',
    author: { id: AUTHOR.id, username: AUTHOR.username },
    theme_tags: [],
    duration_minutes: 120,
    comment_count: 0,
    favorite_count: 0,
  }
}

function errorBody(code: string, message: string): unknown {
  return { error: { code, message, request_id: 'e2e-request' } }
}

async function seedSession(page: Page, user: UserFixture): Promise<void> {
  await page.addInitScript((value) => {
    window.localStorage.setItem('cw_user', JSON.stringify(value))
    window.localStorage.setItem('cw_token', 'e2e-token')
    window.localStorage.removeItem('cw_refresh_token')
  }, user)
}

async function installBackend(
  page: Page,
  options: {
    user: UserFixture
    routeAuthor?: UserFixture
    draft: DraftFixture
    publishedRoutes?: PublishedRouteFixture[]
    fork?: ForkResponder
  },
): Promise<ApiCall[]> {
  const calls: ApiCall[] = []
  let forkIndex = 0

  await page.route('**/api/v1/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname.replace(/^\/api\/v1/, '')
    const call: ApiCall = {
      method: request.method(),
      path,
      search: url.search,
      headers: request.headers(),
      postData: request.postData(),
    }
    calls.push(call)

    let reply: ApiReply
    if (call.method === 'POST' && path === FORK_PATH) {
      if (!options.fork) throw new Error('E2E fixture missing fork responder')
      reply = await options.fork(call, forkIndex)
      forkIndex += 1
    } else if (call.method === 'GET' && path === `/routes/${ROUTE_ID}`) {
      reply = { body: routeDetail(options.routeAuthor ?? AUTHOR) }
    } else if (call.method === 'GET' && path === `/routes/${ROUTE_ID}/comments`) {
      reply = { body: { items: [], next_cursor: null } }
    } else if (call.method === 'GET' && path === '/route-drafts') {
      reply = { body: { items: [options.draft], next_cursor: null } }
    } else if (call.method === 'GET' && path === `/route-drafts/${options.draft.id}`) {
      reply = { body: options.draft }
    } else if (call.method === 'GET' && path === '/users/me') {
      reply = { body: options.user }
    } else if (call.method === 'GET' && path === `/users/${options.user.id}/profile`) {
      reply = {
        body: {
          user: options.user,
          published_routes: options.publishedRoutes ?? [],
          comment_count: 0,
        },
      }
    } else if (call.method === 'GET' && path === '/notifications') {
      reply = { body: { items: [] } }
    } else if (call.method === 'GET' && path === '/plans') {
      reply = { body: { items: [], next_cursor: null } }
    } else {
      reply = {
        status: 404,
        body: errorBody('NOT_FOUND', `E2E fixture missing: ${call.method} ${path}`),
      }
    }

    if (reply.wait) await reply.wait
    if (reply.abort) {
      await route.abort(reply.abort)
      return
    }
    await route.fulfill({
      status: reply.status ?? 200,
      contentType: 'application/json',
      body: JSON.stringify(reply.body ?? null),
    })
  })

  return calls
}

function forkCalls(calls: ApiCall[]): ApiCall[] {
  return calls.filter((call) => call.method === 'POST' && call.path === FORK_PATH)
}

function idempotencyKey(call: ApiCall): string {
  return call.headers['idempotency-key'] ?? ''
}

function expectValidForkRequest(call: ApiCall): string {
  expect(call.postData).toBeNull()
  expect(call.headers['content-type']).toBeUndefined()
  const key = idempotencyKey(call)
  expect(key).toMatch(UUID_RE)
  return key
}

async function openRouteDetail(page: Page, forkLabel: string): Promise<void> {
  await page.goto(`/routes/${ROUTE_ID}`)
  await expect(
    page.getByRole('button', { name: `${forkLabel}：${ROUTE_TITLE}`, exact: true }),
  ).toBeVisible()
}

test('未登录点击详情页 Fork 入口会带着当前路径跳到登录页', async ({ page }) => {
  const calls = await installBackend(page, { user: VIEWER, draft: draftDetail('unused', null) })

  await openRouteDetail(page, '复制为草稿')
  await page.getByRole('button', { name: `复制为草稿：${ROUTE_TITLE}`, exact: true }).click()

  await expect(page).toHaveURL(/\/login/)
  const url = new URL(page.url())
  expect(url.pathname).toBe('/login')
  expect(url.searchParams.get('redirect')).toBe(`/routes/${ROUTE_ID}`)
  expect(forkCalls(calls)).toHaveLength(0)
  await expect(page.getByRole('dialog')).toHaveCount(0)
})

test('作者从详情页修订新版：提交中锁定关闭与重复点击，成功进入草稿编辑页', async ({ page }) => {
  await seedSession(page, AUTHOR)
  let releaseFork!: () => void
  const gate = new Promise<void>((resolve) => {
    releaseFork = resolve
  })
  const draft = draftDetail('draft-author-e2e', ROUTE_ID)
  const calls = await installBackend(page, {
    user: AUTHOR,
    routeAuthor: AUTHOR,
    draft,
    fork: () => ({ status: 201, body: draft, wait: gate }),
  })

  await openRouteDetail(page, '修订新版')
  const forkButton = page.getByRole('button', { name: `修订新版：${ROUTE_TITLE}`, exact: true })
  await forkButton.click()

  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await expect(dialog.getByText('修订新版', { exact: true })).toBeVisible()
  await expect(dialog.getByText(AUTHOR_COPY, { exact: true })).toBeVisible()
  expect(forkCalls(calls)).toHaveLength(0)

  await dialog.getByRole('button', { name: '确认', exact: true }).click()
  await expect(dialog.getByRole('button', { name: '提交中…', exact: true })).toBeDisabled()
  await expect(dialog.getByRole('button', { name: '关闭', exact: true })).toBeDisabled()
  await expect(dialog.getByRole('button', { name: '取消', exact: true })).toBeDisabled()

  await page.keyboard.press('Escape')
  await expect(dialog).toBeVisible()
  await forkButton.evaluate((el) => (el as HTMLElement).click())
  expect(forkCalls(calls)).toHaveLength(1)

  await expect.poll(() => forkCalls(calls).length).toBe(1)
  expectValidForkRequest(forkCalls(calls)[0]!)
  releaseFork()

  await expect(page).toHaveURL(new RegExp(`/authoring/${draft.id}$`))
  expect(new URL(page.url()).search).toBe('')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(
    page.locator('.editor-head').getByText(draft.title, { exact: true }),
  ).toBeVisible()
  expect(forkCalls(calls)).toHaveLength(1)
})

test('非作者从详情页复制为草稿：错误重试与重复打开复用 key，关闭重开换 key 后成功', async ({
  page,
}) => {
  await seedSession(page, VIEWER)
  const draft = draftDetail('draft-viewer-e2e', null)
  const calls = await installBackend(page, {
    user: VIEWER,
    routeAuthor: AUTHOR,
    draft,
    fork: (_call, index) => {
      if (index === 0) {
        return { status: 404, body: errorBody('ROUTE_NOT_FOUND', '原路线已被作者下线') }
      }
      if (index === 1) return { abort: 'failed' }
      if (index === 2) return { status: 408, body: errorBody('TIMEOUT', '请求超时') }
      return { status: 201, body: draft }
    },
  })

  await openRouteDetail(page, '复制为草稿')
  const forkButton = page.getByRole('button', { name: `复制为草稿：${ROUTE_TITLE}`, exact: true })
  await forkButton.click()

  let dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await expect(dialog.getByText(NON_AUTHOR_COPY, { exact: true })).toBeVisible()
  await dialog.getByRole('button', { name: '确认', exact: true }).click()
  await expect(dialog.getByRole('alert')).toHaveText('原路线已被作者下线')
  await expect(dialog.getByRole('button', { name: '重试', exact: true })).toBeVisible()
  const firstKey = expectValidForkRequest(forkCalls(calls)[0]!)

  // 弹窗已打开时再次点击底层入口：不能换目标，也不能换 key
  await forkButton.evaluate((el) => (el as HTMLElement).click())
  expect(forkCalls(calls)).toHaveLength(1)

  await dialog.getByRole('button', { name: '重试', exact: true }).click()
  await expect(dialog.getByRole('alert')).toHaveText('网络异常，请检查网络后重试。')
  expect(forkCalls(calls)).toHaveLength(2)
  expect(expectValidForkRequest(forkCalls(calls)[1]!)).toBe(firstKey)

  await dialog.getByRole('button', { name: '重试', exact: true }).click()
  await expect(dialog.getByRole('alert')).toHaveText('请求超时，请稍后重试。')
  expect(forkCalls(calls)).toHaveLength(3)
  expect(expectValidForkRequest(forkCalls(calls)[2]!)).toBe(firstKey)

  await dialog.getByRole('button', { name: '取消', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await forkButton.click()
  dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('button', { name: '确认', exact: true })).toBeVisible()
  await expect(dialog.getByRole('alert')).toHaveCount(0)
  await dialog.getByRole('button', { name: '确认', exact: true }).click()

  await expect(page).toHaveURL(new RegExp(`/authoring/${draft.id}$`))
  expect(forkCalls(calls)).toHaveLength(4)
  const secondKey = expectValidForkRequest(forkCalls(calls)[3]!)
  expect(secondKey).not.toBe(firstKey)
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(
    page.locator('.editor-head').getByText(draft.title, { exact: true }),
  ).toBeVisible()
})

test('409 IDEMPOTENCY_KEY_REUSED 只允许关闭后重新发起，重开使用新 key 并成功跳转', async ({
  page,
}) => {
  await seedSession(page, VIEWER)
  const draft = draftDetail('draft-409-e2e', null)
  const calls = await installBackend(page, {
    user: VIEWER,
    routeAuthor: AUTHOR,
    draft,
    fork: (_call, index) =>
      index === 0
        ? { status: 409, body: errorBody('IDEMPOTENCY_KEY_REUSED', 'key reused') }
        : { status: 201, body: draft },
  })

  await openRouteDetail(page, '复制为草稿')
  const forkButton = page.getByRole('button', { name: `复制为草稿：${ROUTE_TITLE}`, exact: true })
  await forkButton.click()

  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: '确认', exact: true }).click()
  await expect(dialog.getByRole('alert')).toHaveText(
    '这次确认的 Idempotency-Key 已用于另一条路线，请关闭后重新发起确认。',
  )
  await expect(dialog.getByRole('button', { name: '重试', exact: true })).toHaveCount(0)
  await expect(dialog.getByRole('button', { name: '确认', exact: true })).toHaveCount(0)
  await expect(dialog.getByRole('button', { name: '取消', exact: true })).toHaveCount(0)
  const closeAndRestart = dialog.getByRole('button', {
    name: '关闭后重新发起',
    exact: true,
  })
  await expect(closeAndRestart).toBeVisible()
  await expect(closeAndRestart).toBeEnabled()
  const firstKey = expectValidForkRequest(forkCalls(calls)[0]!)

  await closeAndRestart.click()
  await expect(dialog).toHaveCount(0)
  expect(forkCalls(calls)).toHaveLength(1)

  await forkButton.click()
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('alert')).toHaveCount(0)
  await dialog.getByRole('button', { name: '确认', exact: true }).click()

  await expect(page).toHaveURL(new RegExp(`/authoring/${draft.id}$`))
  expect(forkCalls(calls)).toHaveLength(2)
  const secondKey = expectValidForkRequest(forkCalls(calls)[1]!)
  expect(secondKey).not.toBe(firstKey)
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(
    page.locator('.editor-head').getByText(draft.title, { exact: true }),
  ).toBeVisible()
})

test('401 登录失效：错误就地展示，重试仍复用同一 UUID key', async ({ page }) => {
  await seedSession(page, VIEWER)
  const calls = await installBackend(page, {
    user: VIEWER,
    routeAuthor: AUTHOR,
    draft: draftDetail('unused', null),
    fork: (_call, index) =>
      index === 0
        ? { status: 401, body: errorBody('UNAUTHORIZED', 'token expired') }
        : { status: 404, body: errorBody('ROUTE_NOT_FOUND', '原路线不存在或已下线') },
  })

  await openRouteDetail(page, '复制为草稿')
  await page.getByRole('button', { name: `复制为草稿：${ROUTE_TITLE}`, exact: true }).click()

  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: '确认', exact: true }).click()
  await expect(dialog.getByRole('alert')).toHaveText('登录已失效，请重新登录后再试。')
  const firstKey = expectValidForkRequest(forkCalls(calls)[0]!)
  await expect(dialog.getByRole('button', { name: '重试', exact: true })).toBeVisible()

  await dialog.getByRole('button', { name: '重试', exact: true }).click()
  await expect(dialog.getByRole('alert')).toHaveText('原路线不存在或已下线')
  expect(forkCalls(calls)).toHaveLength(2)
  expect(expectValidForkRequest(forkCalls(calls)[1]!)).toBe(firstKey)
  await expect(dialog).toBeVisible()
})

test('me 页已发布卡片修订新版：按钮在 RouterLink 外，确认后按草稿 id 跳转', async ({ page }) => {
  await seedSession(page, AUTHOR)
  const draft = draftDetail('draft-me-e2e', ROUTE_ID)
  const calls = await installBackend(page, {
    user: AUTHOR,
    routeAuthor: AUTHOR,
    draft,
    publishedRoutes: [publishedRoute()],
    fork: () => ({ status: 201, body: draft }),
  })

  await page.goto('/me')
  await expect(page.getByRole('heading', { name: '我的主页', exact: true })).toBeVisible()
  const card = page.locator('li.route-card').filter({ hasText: ROUTE_TITLE })
  await expect(card).toBeVisible()
  const button = card.getByRole('button', { name: `修订新版：${ROUTE_TITLE}`, exact: true })
  await expect(button).toBeVisible()
  expect(await button.evaluate((el) => el.closest('a') !== null)).toBe(false)
  await expect(card.locator('a button')).toHaveCount(0)

  await button.click()
  await expect(page).toHaveURL(/\/me$/)
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await expect(dialog.getByText(AUTHOR_COPY, { exact: true })).toBeVisible()
  await dialog.getByRole('button', { name: '确认', exact: true }).click()

  await expect(page).toHaveURL(new RegExp(`/authoring/${draft.id}$`))
  expect(forkCalls(calls)).toHaveLength(1)
  expectValidForkRequest(forkCalls(calls)[0]!)
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(
    page.locator('.editor-head').getByText(draft.title, { exact: true }),
  ).toBeVisible()
})

interface MockDraft {
  id: string
  route_id?: string | null
  state?: string
  [key: string]: unknown
}

interface MockDraftDetail extends MockDraft {
  nodes?: Array<{ media_asset_ids?: string[]; source_ids?: string[] }>
}

interface MockRouteSummary {
  id: string
  channel?: string
  cover_url?: string | null
}

test('mock handlers 浏览器验证作者/非作者 Fork 的草稿继承与发布结果', async ({ page }) => {
  await page.goto('/login')

  const result = await page.evaluate(async () => {
    const handlersPath: string = '/src/shared/mock/handlers.ts'
    const placesPath: string = '/src/shared/mock/places.ts'
    const routesPath: string = '/src/shared/mock/routes.ts'
    const handlers = (await import(/* @vite-ignore */ handlersPath)) as {
      handleMock: (
        method: string,
        path: string,
        query: URLSearchParams,
        body: unknown,
        token: string | null,
        options?: { idempotencyKey?: string },
      ) => Promise<any>
    }
    const places = (await import(/* @vite-ignore */ placesPath)) as {
      ROUTE_NODES: Record<string, Array<{ media_asset_ids?: string[]; source_ids?: string[] }>>
    }
    const routes = (await import(/* @vite-ignore */ routesPath)) as {
      ROUTES: MockRouteSummary[]
    }

    const sourceRoute = routes.ROUTES.find((item: MockRouteSummary) => item.id === 'r-yuelu')
    const sourceNodes = places.ROUTE_NODES['r-yuelu']
    const firstNode = sourceNodes?.[0]
    if (!sourceRoute || !firstNode) throw new Error('mock fork fixture missing')

    sourceRoute.cover_url = 'https://example.test/r-yuelu-e2e.jpg'
    firstNode.media_asset_ids = ['asset-e2e-1', 'asset-e2e-2']
    firstNode.source_ids = ['source-e2e-1']

    const params = new URLSearchParams()
    const tokenFor = (userId: string): string => `mock-token:${userId}`
    const publish = async (draftId: string, token: string): Promise<{ route_id?: string }> => {
      const submission = (await handlers.handleMock(
        'POST',
        `/route-drafts/${draftId}/submit`,
        params,
        {},
        token,
      )) as { id: string }
      const tasks = (await handlers.handleMock(
        'GET',
        '/review/tasks',
        new URLSearchParams({ state: 'OPEN' }),
        undefined,
        'mock-token:u-900',
      )) as { items: Array<{ id?: string; submission_id?: string }> }
      const task = tasks.items.find(
        (item: { id?: string; submission_id?: string }) =>
          item.submission_id === submission.id,
      )
      if (!task?.id) throw new Error('review task missing')
      await handlers.handleMock(
        'POST',
        `/review/tasks/${task.id}/decision`,
        params,
        { action: 'approve' },
        'mock-token:u-900',
      )
      return (await handlers.handleMock(
        'POST',
        `/submissions/${submission.id}/publish`,
        params,
        undefined,
        token,
      )) as { route_id?: string }
    }

    const authorKey = crypto.randomUUID()
    const authorDraft = (await handlers.handleMock(
      'POST',
      '/routes/r-yuelu/fork',
      params,
      undefined,
      tokenFor('u-900'),
      { idempotencyKey: authorKey },
    )) as MockDraft
    const authorDetail = (await handlers.handleMock(
      'GET',
      `/route-drafts/${authorDraft.id}`,
      params,
      undefined,
      tokenFor('u-900'),
    )) as MockDraftDetail
    const authorReplay = (await handlers.handleMock(
      'POST',
      '/routes/r-yuelu/fork',
      params,
      undefined,
      tokenFor('u-900'),
      { idempotencyKey: authorKey },
    )) as MockDraft

    const beforeAuthorPublish = (await handlers.handleMock(
      'GET',
      '/routes',
      params,
      undefined,
      tokenFor('u-900'),
    )) as { items: MockRouteSummary[] }
    const authorPublished = await publish(authorDraft.id, tokenFor('u-900'))
    const afterAuthorPublish = (await handlers.handleMock(
      'GET',
      '/routes',
      params,
      undefined,
      tokenFor('u-900'),
    )) as { items: MockRouteSummary[] }
    const authorPublishedRoute = afterAuthorPublish.items.find(
      (item: MockRouteSummary) => item.id === authorPublished.route_id,
    )

    const viewerKey = crypto.randomUUID()
    const viewerDraft = (await handlers.handleMock(
      'POST',
      '/routes/r-yuelu/fork',
      params,
      undefined,
      tokenFor('u-001'),
      { idempotencyKey: viewerKey },
    )) as MockDraft
    const viewerDetail = (await handlers.handleMock(
      'GET',
      `/route-drafts/${viewerDraft.id}`,
      params,
      undefined,
      tokenFor('u-001'),
    )) as MockDraftDetail

    const viewerPublished = await publish(viewerDraft.id, tokenFor('u-001'))
    const afterViewerPublish = (await handlers.handleMock(
      'GET',
      '/routes',
      params,
      undefined,
      tokenFor('u-001'),
    )) as { items: MockRouteSummary[] }
    const viewerPublishedRoute = afterViewerPublish.items.find(
      (item: MockRouteSummary) => item.id === viewerPublished.route_id,
    )

    return {
      authorDraft,
      authorDetail,
      authorReplay,
      authorPublished,
      authorPublishedRoute,
      authorRouteCountBeforePublish: beforeAuthorPublish.items.length,
      authorRoutes: afterAuthorPublish.items,
      viewerDraft,
      viewerDetail,
      viewerPublished,
      viewerPublishedRoute,
      sourceRoute,
    }
  })

  expect(Object.keys(result.authorDraft).sort()).toEqual([
    'audience',
    'base_version_id',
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
  expect(result.authorDraft.route_id).toBe(ROUTE_ID)
  expect(result.authorDraft.state).toBe('EDITING')
  expect(result.authorDetail.nodes?.[0]?.media_asset_ids).toEqual(['asset-e2e-1', 'asset-e2e-2'])
  expect(result.authorDetail.nodes?.[0]?.source_ids).toEqual(['source-e2e-1'])
  expect(result.authorReplay.id).toBe(result.authorDraft.id)
  expect(result.authorPublished.route_id).toBe(ROUTE_ID)
  expect(result.authorRoutes).toHaveLength(result.authorRouteCountBeforePublish)
  expect(result.authorRoutes.filter((item: MockRouteSummary) => item.id === ROUTE_ID)).toHaveLength(1)
  expect(result.authorPublishedRoute?.channel).toBe('official')
  expect(result.authorPublishedRoute?.cover_url).toBe('https://example.test/r-yuelu-e2e.jpg')

  expect(result.viewerDraft.route_id).toBeNull()
  expect(result.viewerDetail.nodes?.[0]?.media_asset_ids).toEqual([])
  expect(result.viewerDetail.nodes?.[0]?.source_ids).toEqual(['source-e2e-1'])
  expect(result.viewerPublished.route_id).not.toBe(ROUTE_ID)
  expect(result.viewerPublishedRoute?.channel).toBe('user')
  expect(result.viewerPublishedRoute?.cover_url).toBeNull()
  expect(result.sourceRoute.channel).toBe('official')
})
