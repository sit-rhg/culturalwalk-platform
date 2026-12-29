import { expect, test, type Page } from '@playwright/test'

/**
 * U-03：已发布路线 Fork 入口的浏览器验收。
 *
 * 前六条用例用 page.route 在浏览器网络层模拟，精确断言 Idempotency-Key 请求头与失败注入；
 * 最后一条直连真实 FastAPI 与种子库：自建唯一路线走通作者多版本发布（含单活约束），
 * 再由非作者复制为独立草稿，不改动种子路线。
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

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^$()|[\]\\{}]/g, '\\$&')
}

function navLink(page: Page, label: string) {
  return page.getByRole('navigation', { name: '主导航' }).getByRole('link', { name: label, exact: true })
}

async function loginWithDemoAccount(page: Page, username: string): Promise<void> {
  await page.goto('/login')
  const demoButton = page.getByRole('button', { name: new RegExp(escapeRegExp(username)) })
  await expect(demoButton).toBeVisible()
  await demoButton.click()
  await expect(page.getByLabel('用户名')).toHaveValue(username)
  await page.locator('form').getByRole('button', { name: '登录', exact: true }).click()
  await expect(page.getByRole('heading', { name: '发现', exact: true })).toBeVisible()
}

async function logoutFromMe(page: Page): Promise<void> {
  await navLink(page, '我的').click()
  await expect(page.getByRole('heading', { name: '我的主页', exact: true })).toBeVisible()
  await page.getByRole('button', { name: '退出登录', exact: true }).click()
  await expect(page).toHaveURL(/\/login$/)
}

const MAX_PUBLISHED_PAGES = 100

interface PublishedRecord {
  id: string
  route_id: string
  title?: string | null
}

type CleanupDraftOwner = 'editor' | 'demo'

interface CleanupDraft {
  owner: CleanupDraftOwner
  id: string
}

async function responseSummary(response: {
  status(): number
  text(): Promise<string>
}): Promise<string> {
  try {
    const text = (await response.text()).replace(/\s+/g, ' ').trim()
    const redacted = text
      .replace(/("(?:access_token|refresh_token|token)"\s*:\s*")[^"]*(")/gi, '$1[redacted]$2')
      .replace(/(Bearer\s+)[A-Za-z0-9._~+/=-]+/gi, '$1[redacted]')
      .replace(/eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+/g, '[redacted-jwt]')
    return redacted.length > 300 ? redacted.slice(0, 300) + '…' : redacted
  } catch {
    return '<响应体不可读>'
  }
}

async function cleanupRealBackendTest(
  page: Page,
  routeId: string,
  routeTitles: string[],
  drafts: CleanupDraft[],
) {
  try {
    const loginResponse = await page.request.post('/api/v1/auth/login', {
      data: { username: 'reviewer@demo.local', password: 'Demo12345!' },
    })
    if (!loginResponse.ok()) {
      console.warn(
        'A-10 E2E cleanup: reviewer 登录失败',
        loginResponse.status(),
        await responseSummary(loginResponse),
      )
    } else {
      const loginBody = (await loginResponse.json()) as { access_token?: string }
      const token = loginBody.access_token
      if (!token) {
        console.warn('A-10 E2E cleanup: reviewer 登录响应缺少 access_token')
      } else {
        const authHeaders = { Authorization: 'Bearer ' + token }
        const listPublished = async (): Promise<PublishedRecord[]> => {
          const matches = new Map<string, PublishedRecord>()
          const seenCursors = new Set<string>()
          let cursor: string | null = null
          for (let pageNumber = 0; pageNumber < MAX_PUBLISHED_PAGES; pageNumber += 1) {
            let url = '/api/v1/publications?state=PUBLISHED&limit=50'
            if (cursor) url += '&cursor=' + encodeURIComponent(cursor)
            const response = await page.request.get(url, { headers: authHeaders })
            if (!response.ok()) {
              console.warn(
                'A-10 E2E cleanup: 读取已发布路线失败',
                response.status(),
                await responseSummary(response),
              )
              return [...matches.values()]
            }
            const body = (await response.json()) as {
              items?: PublishedRecord[]
              next_cursor?: string | null
            }
            for (const item of body.items ?? []) {
              if (item.route_id === routeId || routeTitles.includes(item.title ?? '')) {
                matches.set(item.id, item)
              }
            }
            const nextCursor = body.next_cursor
            if (!nextCursor) return [...matches.values()]
            if (seenCursors.has(nextCursor)) {
              console.warn('A-10 E2E cleanup: 已发布路线分页游标重复，停止读取', nextCursor)
              return [...matches.values()]
            }
            seenCursors.add(nextCursor)
            cursor = nextCursor
          }
          console.warn(
            'A-10 E2E cleanup: 已发布路线分页超过页数上限，停止读取',
            MAX_PUBLISHED_PAGES,
          )
          return [...matches.values()]
        }

        const matches = await listPublished()
        if (matches.length === 0) {
          console.warn(
            'A-10 E2E cleanup: 未找到匹配的已发布路线（无匹配或查询可能失败）',
            routeId,
            routeTitles,
          )
        }
        for (const item of matches) {
          try {
            const unpublishResponse = await page.request.post(
              '/api/v1/publications/' + encodeURIComponent(item.id) + '/unpublish',
              {
                headers: { ...authHeaders, 'Idempotency-Key': crypto.randomUUID() },
                data: { reason: 'A-10 E2E cleanup：下线本次测试新建路线。' },
              },
            )
            if (!unpublishResponse.ok()) {
              console.warn(
                'A-10 E2E cleanup: 下线失败',
                item.id,
                unpublishResponse.status(),
                await responseSummary(unpublishResponse),
              )
            }
          } catch (error) {
            console.warn('A-10 E2E cleanup: 下线请求异常', item.id, error)
          }
        }
        if (matches.length > 0) {
          const remaining = await listPublished()
          if (remaining.length > 0) {
            console.warn(
              'A-10 E2E cleanup: 下线后仍存在本次测试的已发布路线',
              remaining.map((item) => item.id),
            )
          }
        }
      }
    }
  } catch (error) {
    console.warn('A-10 E2E cleanup: 发布记录清理异常', error)
  }

  try {
    const pendingDrafts = drafts.filter((draft) => draft.id)
    if (pendingDrafts.length === 0) return
    const accounts: Record<CleanupDraftOwner, { username: string; password: string }> = {
      editor: { username: 'editor@demo.local', password: 'Demo12345!' },
      demo: { username: 'demo@demo.local', password: 'Demo12345!' },
    }
    for (const owner of ['editor', 'demo'] as const) {
      const ownerDrafts = pendingDrafts.filter((draft) => draft.owner === owner)
      if (ownerDrafts.length === 0) continue
      const loginResponse = await page.request.post('/api/v1/auth/login', {
        data: accounts[owner],
      })
      if (!loginResponse.ok()) {
        console.warn(
          `A-10 E2E cleanup: ${owner} 登录失败`,
          loginResponse.status(),
          await responseSummary(loginResponse),
        )
        continue
      }
      const loginBody = (await loginResponse.json()) as { access_token?: string }
      const token = loginBody.access_token
      if (!token) {
        console.warn(`A-10 E2E cleanup: ${owner} 登录响应缺少 access_token`)
        continue
      }
      const headers = { Authorization: 'Bearer ' + token }
      for (const draft of ownerDrafts) {
        try {
          const deleteResponse = await page.request.delete(
            '/api/v1/route-drafts/' + encodeURIComponent(draft.id),
            { headers },
          )
          if (!deleteResponse.ok() && deleteResponse.status() !== 409) {
            console.warn(
              'A-10 E2E cleanup: 草稿未删除',
              owner,
              draft.id,
              deleteResponse.status(),
              await responseSummary(deleteResponse),
            )
          }
        } catch (error) {
          console.warn('A-10 E2E cleanup: 删除草稿请求异常', owner, draft.id, error)
        }
      }
    }
  } catch (error) {
    console.warn('A-10 E2E cleanup: 草稿清理异常', error)
  }
}

/** 直连真实 FastAPI + 种子库；自建唯一路线，不改动任何种子路线。 */
test('真实后端闭环：作者修订新版遵守单活发布，非作者复制为独立草稿', async ({ page }) => {
  const stamp = new Date().toISOString().replace(/[^0-9]/g, '').slice(0, 14)
  const v1Title = 'A10 Fork 闭环 ' + stamp
  const v2Title = 'A10 Fork 修订版 ' + stamp
  let routeHref = ''
  let routeId = ''
  let initialDraftId = ''
  let authorDraftId = ''
  let independentDraftId = ''

  try {
    await test.step('editor 新建路线并提交 v1 审核', async () => {
      await loginWithDemoAccount(page, 'editor@demo.local')
      await navLink(page, '创作').click()
      await expect(page.getByRole('heading', { name: '创作路线', exact: true })).toBeVisible()

      await page.getByRole('button', { name: '新建草稿', exact: true }).click()
      await page.getByPlaceholder('例如：城南旧事：第一师范与白沙井').fill(v1Title)
      const createResponsePromise = page.waitForResponse((response) => {
        if (response.request().method() !== 'POST') return false
        return new URL(response.url()).pathname === '/api/v1/route-drafts'
      })
      await page.getByRole('button', { name: '创建', exact: true }).click()
      const createResponse = await createResponsePromise
      expect(createResponse.status()).toBe(201)
      const createPayload = (await createResponse.json()) as { id?: string }
      initialDraftId = createPayload.id ?? ''
      expect(initialDraftId).not.toBe('')
      await expect(page.getByText(v1Title, { exact: true }).first()).toBeVisible()

      for (let count = 1; count <= 2; count += 1) {
        await page.getByRole('button', { name: '添加节点', exact: true }).click()
        const addCard = page.locator('.add-card')
        await expect(addCard).toBeVisible()
        await addCard.getByLabel('地点').selectOption({ index: count })
        await addCard.getByRole('button', { name: '加入末尾', exact: true }).click()
        await expect(addCard).toBeHidden()
        await expect(page.locator('ol.nodes').getByRole('listitem')).toHaveCount(count)
      }
      await page.getByRole('button', { name: '保存', exact: true }).click()
      await expect(page.getByText('已保存', { exact: true })).toBeVisible()

      await navLink(page, '投稿').click()
      await expect(page.getByRole('heading', { name: '我的路线', exact: true })).toBeVisible()
      const draftCard = page.locator('article.draft-card').filter({ hasText: v1Title })
      await expect(draftCard).toBeVisible()
      await draftCard.getByRole('button', { name: '提交审核', exact: true }).click()
      const dialog = page.getByRole('dialog')
      await expect(dialog).toBeVisible()
      await dialog.getByRole('button', { name: '确认提交', exact: true }).click()
      await expect(page.getByRole('status')).toContainText('已提交')
      await expect(draftCard.locator('.badge')).toHaveText('审核中')
    })

    await test.step('reviewer 审核通过并发布 v1，记录路线详情链接', async () => {
      await logoutFromMe(page)
      await loginWithDemoAccount(page, 'reviewer@demo.local')

      await page.goto('/admin')
      await expect(page.getByRole('heading', { name: '审核后台', exact: true })).toBeVisible()
      const taskRow = page.getByRole('button', { name: new RegExp(escapeRegExp(v1Title)) })
      await expect(taskRow).toBeVisible({ timeout: 20_000 })
      await expect(taskRow.getByText('待领取', { exact: true })).toBeVisible()
      await taskRow.getByRole('button', { name: '领取', exact: true }).click()
      await expect(taskRow.getByText('审核中', { exact: true })).toBeVisible()
      await taskRow.press('Enter')
      await expect(page.getByText('版本对照 · ' + v1Title, { exact: true })).toBeVisible()
      await page.getByRole('button', { name: '通过', exact: true }).click()
      const approveDialog = page.getByRole('dialog')
      await expect(approveDialog.getByText('通过后这次提交进入发布流程')).toBeVisible()
      await approveDialog.getByRole('button', { name: '确认通过', exact: true }).click()
      await expect(page.getByText(/已通过，任务/)).toBeVisible()
      await expect(taskRow.getByText('已完成', { exact: true })).toBeVisible()

      await taskRow.getByRole('button', { name: '发布上线', exact: true }).click()
      await expect(page.getByText('已发布上线，发现页现在能看到它', { exact: true })).toBeVisible()
      await expect(taskRow.getByRole('button', { name: '发布上线', exact: true })).toHaveCount(0)

      await page.getByRole('tab', { name: '已发布路线', exact: true }).click()
      const pubCard = page.locator('li.pub-card').filter({ hasText: v1Title }).first()
      await expect(pubCard).toBeVisible()
      const href = await pubCard.locator('a.pub-title').getAttribute('href')
      expect(href).toMatch(/^\/routes\/[0-9a-f-]{36}$/)
      routeHref = href ?? ''
      routeId = routeHref.replace('/routes/', '')
    })

    await test.step('editor 修订新版：克隆节点、改标题并提交 v2', async () => {
      await logoutFromMe(page)
      await loginWithDemoAccount(page, 'editor@demo.local')

      await page.goto(routeHref)
      await expect(page.getByRole('heading', { name: v1Title, exact: true })).toBeVisible()
      const forkButton = page.getByRole('button', { name: '修订新版：' + v1Title, exact: true })
      await expect(forkButton).toBeVisible()
      await forkButton.click()

      const dialog = page.getByRole('dialog')
      await expect(dialog).toBeVisible()
      await expect(dialog.getByText('修订新版', { exact: true })).toBeVisible()
      await expect(dialog.getByText(AUTHOR_COPY, { exact: true })).toBeVisible()

      const forkResponsePromise = page.waitForResponse((response) => {
        if (response.request().method() !== 'POST') return false
        return new URL(response.url()).pathname.endsWith('/routes/' + routeId + '/fork')
      })
      await dialog.getByRole('button', { name: '确认', exact: true }).click()
      const forkResponse = await forkResponsePromise
      expect(forkResponse.status()).toBe(201)
      const forkHeaders = forkResponse.request().headers()
      expect(forkHeaders['idempotency-key'] ?? forkHeaders['Idempotency-Key'] ?? '').toMatch(UUID_RE)
      const forkPayload = (await forkResponse.json()) as { id?: string; route_id?: string | null }
      expect(forkPayload.route_id).toBe(routeId)
      expect(forkPayload.id).toBeTruthy()
      authorDraftId = forkPayload.id ?? ''
      expect(authorDraftId).not.toBe('')

      await expect(page).toHaveURL(new RegExp('/authoring/' + escapeRegExp(authorDraftId) + '$'))
      expect(new URL(page.url()).search).toBe('')
      await expect(page.locator('.editor-head').getByText(v1Title, { exact: true })).toBeVisible()
      await expect(page.locator('ol.nodes').getByRole('listitem')).toHaveCount(2)
      await expect(page.getByLabel('路线标题')).toHaveValue(v1Title)

      await page.getByLabel('路线标题').fill(v2Title)
      await page.getByRole('button', { name: '保存基本信息', exact: true }).click()
      await expect(page.getByText('基本信息已保存', { exact: true })).toBeVisible()

      await navLink(page, '投稿').click()
      await expect(page.getByRole('heading', { name: '我的路线', exact: true })).toBeVisible()
      const draftCard = page.locator('article.draft-card').filter({ hasText: v2Title })
      await expect(draftCard).toBeVisible()
      await draftCard.getByRole('button', { name: '提交审核', exact: true }).click()
      const submitDialog = page.getByRole('dialog')
      await expect(submitDialog).toBeVisible()
      await submitDialog.getByRole('button', { name: '确认提交', exact: true }).click()
      await expect(page.getByRole('status')).toContainText('已提交')
      await expect(draftCard.locator('.badge')).toHaveText('审核中')
    })

    await test.step('reviewer 审核 v2：直接发布 409，下线 v1 后再发布 v2', async () => {
      await logoutFromMe(page)
      await loginWithDemoAccount(page, 'reviewer@demo.local')

      await page.goto('/admin')
      await expect(page.getByRole('heading', { name: '审核后台', exact: true })).toBeVisible()
      const taskRow = page.getByRole('button', { name: new RegExp(escapeRegExp(v2Title)) })
      await expect(taskRow).toBeVisible({ timeout: 20_000 })
      await expect(taskRow.getByText('待领取', { exact: true })).toBeVisible()
      await taskRow.getByRole('button', { name: '领取', exact: true }).click()
      await expect(taskRow.getByText('审核中', { exact: true })).toBeVisible()
      await taskRow.press('Enter')
      await expect(page.getByText('版本对照 · ' + v2Title, { exact: true })).toBeVisible()
      await page.getByRole('button', { name: '通过', exact: true }).click()
      const approveDialog = page.getByRole('dialog')
      await expect(approveDialog.getByText('通过后这次提交进入发布流程')).toBeVisible()
      await approveDialog.getByRole('button', { name: '确认通过', exact: true }).click()
      await expect(page.getByText(/已通过，任务/)).toBeVisible()
      await expect(taskRow.getByText('已完成', { exact: true })).toBeVisible()

      const publishButton = taskRow.getByRole('button', { name: '发布上线', exact: true })
      await expect(publishButton).toBeVisible()
      const conflictResponsePromise = page.waitForResponse((response) => {
        if (response.request().method() !== 'POST') return false
        return /\/submissions\/[^/]+\/publish$/.test(new URL(response.url()).pathname)
      })
      await publishButton.click()
      const conflictResponse = await conflictResponsePromise
      expect(conflictResponse.status()).toBe(409)
      const conflictPayload = (await conflictResponse.json()) as {
        error?: { code?: string }
      }
      expect(conflictPayload.error?.code).toBe('ROUTE_ALREADY_PUBLISHED')
      await expect(
        page.getByText('该路线已有处于发布状态的版本，请先下线', { exact: true }),
      ).toBeVisible()

      await page.getByRole('tab', { name: '已发布路线', exact: true }).click()
      const v1PubCard = page.locator('li.pub-card').filter({ hasText: v1Title }).first()
      await expect(v1PubCard).toBeVisible()
      await v1PubCard.getByRole('button', { name: '下线', exact: true }).click()
      const unpublishDialog = page.getByRole('dialog')
      await expect(unpublishDialog).toBeVisible()
      await unpublishDialog.locator('textarea').fill('A-10 E2E：先下线旧版，再发布修订版。')
      await unpublishDialog.getByRole('button', { name: '确认下线', exact: true }).click()
      await expect(page.getByText(/已下线路线/)).toBeVisible()

      await page.getByRole('tab', { name: '审核队列', exact: true }).click()
      const republishButton = taskRow.getByRole('button', { name: '发布上线', exact: true })
      await expect(republishButton).toBeVisible()
      const republishResponsePromise = page.waitForResponse((response) => {
        if (response.request().method() !== 'POST') return false
        return /\/submissions\/[^/]+\/publish$/.test(new URL(response.url()).pathname)
      })
      await republishButton.click()
      const republishResponse = await republishResponsePromise
      expect(republishResponse.ok()).toBe(true)
      await expect(page.getByText('已发布上线，发现页现在能看到它', { exact: true })).toBeVisible()
      await expect(taskRow.getByRole('button', { name: '发布上线', exact: true })).toHaveCount(0)

      await page.goto(routeHref)
      await expect(page.getByRole('heading', { name: v2Title, exact: true })).toBeVisible()
      await expect(page.getByRole('heading', { name: v1Title, exact: true })).toHaveCount(0)
    })

    await test.step('demo 非作者复制为独立草稿，不关联原 route_id', async () => {
      await logoutFromMe(page)
      await loginWithDemoAccount(page, 'demo@demo.local')

      await page.goto(routeHref)
      await expect(page.getByRole('heading', { name: v2Title, exact: true })).toBeVisible()
      const forkButton = page.getByRole('button', { name: '复制为草稿：' + v2Title, exact: true })
      await expect(forkButton).toBeVisible()
      await forkButton.click()

      const dialog = page.getByRole('dialog')
      await expect(dialog).toBeVisible()
      await expect(dialog.getByText('复制为草稿', { exact: true })).toBeVisible()
      await expect(dialog.getByText(NON_AUTHOR_COPY, { exact: true })).toBeVisible()

      const forkResponsePromise = page.waitForResponse((response) => {
        if (response.request().method() !== 'POST') return false
        return new URL(response.url()).pathname.endsWith('/routes/' + routeId + '/fork')
      })
      await dialog.getByRole('button', { name: '确认', exact: true }).click()
      const forkResponse = await forkResponsePromise
      expect(forkResponse.status()).toBe(201)
      const forkHeaders = forkResponse.request().headers()
      expect(forkHeaders['idempotency-key'] ?? forkHeaders['Idempotency-Key'] ?? '').toMatch(UUID_RE)
      const forkPayload = (await forkResponse.json()) as { id?: string; route_id?: string | null }
      expect(forkPayload.route_id).toBeNull()
      expect(forkPayload.id).toBeTruthy()
      independentDraftId = forkPayload.id ?? ''
      expect(independentDraftId).not.toBe(authorDraftId)

      await expect(page).toHaveURL(new RegExp('/authoring/' + escapeRegExp(independentDraftId) + '$'))
      expect(new URL(page.url()).search).toBe('')
      await expect(page.locator('.editor-head').getByText(v2Title, { exact: true })).toBeVisible()
      await expect(page.locator('ol.nodes').getByRole('listitem')).toHaveCount(2)

      await navLink(page, '投稿').click()
      await expect(page.getByRole('heading', { name: '我的路线', exact: true })).toBeVisible()
      const demoDraftCard = page.locator('article.draft-card').filter({ hasText: v2Title })
      await expect(demoDraftCard).toBeVisible()
      await expect(demoDraftCard.locator('.badge')).toHaveText('编辑中')
    })
  } finally {
    // editor 草稿必须用 editor 身份删；已送审/发布被锁定会返回 409，cleanup best-effort 忽略。
    await cleanupRealBackendTest(page, routeId, [v1Title, v2Title], [
      { owner: 'editor', id: initialDraftId },
      { owner: 'editor', id: authorDraftId },
      { owner: 'demo', id: independentDraftId },
    ])
  }
})
