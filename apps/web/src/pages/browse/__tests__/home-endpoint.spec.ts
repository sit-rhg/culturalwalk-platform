import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Schemas } from '@/api/types'

type Endpoints = typeof import('@/api/endpoints')

const fetchMock = vi.fn()

async function loadEndpoints(useMock: 'true' | 'false'): Promise<Endpoints> {
  vi.stubEnv('VITE_USE_MOCK', useMock)
  vi.resetModules()
  return import('@/api/endpoints')
}

function makeHome(): Schemas['HomeResponse'] {
  return {
    featured_official: [{ id: 'o1', title: '官方精选', channel: 'official' }],
    trending_community: [{ id: 'u1', title: '社区热门', channel: 'user' }],
    themes: [{ tag: '历史', route_count: 2 }],
    topics: [
      {
        id: 'shuyuan',
        title: '书院与文脉',
        subtitle: '书院 · 历史 · 教育　共 2 条',
        theme: '书院',
        route_count: 2,
      },
    ],
  }
}

afterEach(() => {
  fetchMock.mockReset()
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
})

describe('fetchHome 真接口', () => {
  it('GET /api/v1/home 透传 city 与 If-None-Match，并解析 ETag 与生成类型响应', async () => {
    const endpoints = await loadEndpoints('false')
    vi.stubGlobal('fetch', fetchMock)
    const home = makeHome()
    fetchMock.mockResolvedValue(
      new Response(JSON.stringify(home), {
        status: 200,
        headers: { 'Content-Type': 'application/json', ETag: '"home-v1"' },
      }),
    )

    const result = await endpoints.fetchHome({ city: ' 长沙 ', ifNoneMatch: '"home-v0"' })

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    const parsed = new URL(url, 'http://localhost')
    expect(parsed.pathname).toBe('/api/v1/home')
    expect(parsed.searchParams.get('city')).toBe('长沙')
    expect(init.method).toBe('GET')
    expect(new Headers(init.headers).get('If-None-Match')).toBe('"home-v0"')
    expect(result).toEqual({ data: home, etag: '"home-v1"', notModified: false })
  })

  it('304 无响应体时返回 notModified 与 ETag，交给调用方复用缓存', async () => {
    const endpoints = await loadEndpoints('false')
    vi.stubGlobal('fetch', fetchMock)
    fetchMock.mockResolvedValue(
      new Response(null, { status: 304, headers: { ETag: '"home-v1"' } }),
    )

    const result = await endpoints.fetchHome({ city: '长沙', ifNoneMatch: '"home-v1"' })

    expect(result).toEqual({ data: null, etag: '"home-v1"', notModified: true })
  })

  it('401 复用 shared/api 刷新令牌并重试，保留 If-None-Match', async () => {
    const endpoints = await loadEndpoints('false')
    const shared = await import('@/shared/api')
    const storage = await import('@/shared/storage')
    vi.stubGlobal('fetch', fetchMock)
    shared.setToken('stale-token')
    storage.writeItem('cw_refresh_token', 'refresh-token')
    const home = makeHome()
    fetchMock
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ error: { code: 'UNAUTHORIZED', message: '过期' } }), {
          status: 401,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ access_token: 'fresh-token' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify(home), {
          status: 200,
          headers: { 'Content-Type': 'application/json', ETag: '"home-v2"' },
        }),
      )

    const result = await endpoints.fetchHome({ ifNoneMatch: '"home-v1"' })

    expect(result).toEqual({ data: home, etag: '"home-v2"', notModified: false })
    expect(fetchMock).toHaveBeenCalledTimes(3)
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain('/auth/refresh')
    const [retryUrl, retryInit] = fetchMock.mock.calls[2] as [string, RequestInit]
    expect(new URL(retryUrl, 'http://localhost').pathname).toBe('/api/v1/home')
    expect(new Headers(retryInit.headers).get('Authorization')).toBe('Bearer fresh-token')
    expect(new Headers(retryInit.headers).get('If-None-Match')).toBe('"home-v1"')
    shared.clearSessionTokens()
    storage.removeItem('cw_refresh_token')
  })

  it('错误信封转换为 ApiError，保留状态码与业务 code', async () => {
    const endpoints = await loadEndpoints('false')
    vi.stubGlobal('fetch', fetchMock)
    fetchMock.mockResolvedValue(
      new Response(
        JSON.stringify({ error: { code: 'VALIDATION_FAILED', message: 'city 不合法' } }),
        { status: 422, headers: { 'Content-Type': 'application/json' } },
      ),
    )

    await expect(endpoints.fetchHome({ city: '火星' })).rejects.toMatchObject({
      status: 422,
      code: 'VALIDATION_FAILED',
      message: 'city 不合法',
    })
  })
})

describe('fetchHome mock 模式', () => {
  it('走 mock GET /home 并返回与真接口相同结构，不调用 fetch', async () => {
    const endpoints = await loadEndpoints('true')
    vi.stubGlobal('fetch', fetchMock)

    const result = await endpoints.fetchHome({ city: '长沙' })

    expect(fetchMock).not.toHaveBeenCalled()
    expect(result.notModified).toBe(false)
    expect(result.data?.featured_official.length).toBeGreaterThan(0)
    expect(result.data?.trending_community.length).toBeGreaterThan(0)
    expect(result.data?.themes.length).toBeGreaterThan(0)
    expect(result.data?.topics.length).toBeGreaterThan(0)
  })

  it('mock 模式也按同一 city 口径返回空首页', async () => {
    const endpoints = await loadEndpoints('true')

    const result = await endpoints.fetchHome({ city: '武汉' })

    expect(result.data).toEqual({
      featured_official: [],
      trending_community: [],
      themes: [],
      topics: [],
    })
  })
})
