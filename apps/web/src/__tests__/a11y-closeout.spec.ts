/**
 * A-12 可访问性收口守护：
 * - 全站每个路由有且仅有一个 h1
 * - base.css 保留 UI-3 令牌并具备键盘焦点环与减少动效规则
 * - Modal 对话框具备 aria-labelledby 与唯一标题 id
 * - 登录/创作页错误提示使用 role="alert"
 */
import type { Component } from 'vue'
import { beforeEach, describe, expect, it } from 'vitest'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createMemoryHistory, createRouter } from 'vue-router'

import Modal from '@/shared/ui/Modal.vue'
import { updateCachedUser } from '@/shared/session'

import authoringSource from '../pages/authoring/index.vue?raw'
import loginSource from '../pages/login/index.vue?raw'
import routeDetailSource from '../pages/route-detail/index.vue?raw'
import baseCss from '../styles/base.css?raw'

const Blank: Component = { render: () => null }

async function renderPage(page: Component, path = '/'): Promise<string> {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      '/',
      '/routes/:id',
      '/planner',
      '/plans/shared/:token',
      '/authoring',
      '/authoring/:id',
      '/submit',
      '/me',
      '/users/:id',
      '/login',
      '/admin',
    ].map((route) => ({ path: route, component: Blank })),
  })
  await router.push(path)
  await router.isReady()
  const app = createSSRApp(page)
  app.use(router)
  return renderToString(app)
}

function h1Count(html: string): number {
  return (html.match(/<h1(?:\s|>)/gi) ?? []).length
}

function clearSession(): void {
  updateCachedUser(null as unknown as Parameters<typeof updateCachedUser>[0])
}

beforeEach(() => {
  clearSession()
})

describe('A-12 可访问性收口', () => {
  it('base.css 保留 UI-3 基础令牌并补齐间距/字号/动效/焦点 token', () => {
    const css = baseCss.replace(/\s+/g, ' ')

    expect(css).toContain('--brand: #2f5fd0')
    expect(css).toContain('--radius: 14px')
    expect(css).toContain('--radius-sm: 10px')
    expect(css).toContain('--font:')
    for (let step = 1; step <= 8; step += 1) {
      expect(css).toContain('--space-' + step + ':')
    }
    for (const token of ['--text-xs', '--text-sm', '--text-base', '--text-lg', '--text-xl', '--text-2xl']) {
      expect(css).toContain(token + ':')
    }
    expect(css).toContain('--duration-fast:')
    expect(css).toContain('--duration-base:')
    expect(css).toContain('--focus-ring:')
  })

  it('base.css 提供全站键盘焦点环且保留减少动效偏好', () => {
    const css = baseCss.replace(/\s+/g, ' ')

    expect(css).toContain(
      ':is(a, button, summary, input, select, textarea, [tabindex]:not([tabindex="-1"])):focus-visible',
    )
    expect(css).toContain('outline: 2px solid var(--brand)')
    expect(css).toContain('outline-offset: 2px')
    expect(css).toContain('prefers-reduced-motion: reduce')
  })

  it('全站页面路由有且仅有一个 h1', async () => {
    const cases: Array<{ name: string; path: string; load: () => Promise<{ default: Component }> }> = [
      { name: 'browse', path: '/', load: () => import('@/pages/browse/index.vue') },
      { name: 'planner', path: '/planner', load: () => import('@/pages/planner/index.vue') },
      {
        name: 'plan-shared',
        path: '/plans/shared/share-token',
        load: () => import('@/pages/plan-shared/index.vue'),
      },
      { name: 'submit', path: '/submit', load: () => import('@/pages/submit/index.vue') },
      { name: 'me', path: '/me', load: () => import('@/pages/me/index.vue') },
      { name: 'user-profile', path: '/users/u-1', load: () => import('@/pages/user-profile/index.vue') },
      { name: 'login', path: '/login', load: () => import('@/pages/login/index.vue') },
      { name: 'admin', path: '/admin', load: () => import('@/pages/admin/index.vue') },
    ]

    for (const item of cases) {
      const { default: page } = await item.load()
      const html = await renderPage(page, item.path)
      expect(h1Count(html), item.name + ' 首帧应有且仅有一个 h1').toBe(1)
    }
  })

  it('authoring 在未登录与登录分支都只渲染一个 h1', async () => {
    const { default: Authoring } = await import('@/pages/authoring/index.vue')

    const loggedOut = await renderPage(Authoring, '/authoring')
    expect(h1Count(loggedOut), '未登录分支应只有一个 h1').toBe(1)

    updateCachedUser({
      id: 'u-a11y',
      username: 'a11y-tester',
      role: 'admin',
    } as unknown as Parameters<typeof updateCachedUser>[0])
    const loggedIn = await renderPage(Authoring, '/authoring')
    expect(h1Count(loggedIn), '登录分支应只有一个 h1').toBe(1)
  })

  it('route-detail 模板只保留一个 h1 标题', () => {
    const source = routeDetailSource
    expect(source.match(/<h1\b/g) ?? []).toHaveLength(1)
    expect(source).toContain('<h1 class="title">')
  })
})

describe('A-12 交互与错误提示', () => {
  it('route-detail 收藏合并为单个按钮并带 aria-pressed 与登录回跳', () => {
    const source = routeDetailSource

    expect(source).toContain(':aria-pressed="Boolean(detail.is_favorited)"')
    expect(source).not.toContain('登录后收藏')
    expect(source).toContain('useRouter')
    expect(source).toContain("path: '/login'")
    expect(source).toContain('redirect: route.fullPath')
  })

  it('authoring 空态标题更新并提供新建草稿动作', () => {
    const source = authoringSource

    expect(source).toContain('title="选一个草稿继续编辑"')
    expect(source).not.toContain('从左边选一个草稿')
    expect(source).toContain('@click="createOpen = true"')
    expect(source).toContain('新建草稿')
  })

  it('Modal 对话框通过 aria-labelledby 关联唯一标题 id', async () => {
    const ctx: { teleports?: Record<string, string> } = {}
    const app = createSSRApp({
      render: () => h(Modal, { open: true, title: '确认收藏' }),
    })
    await renderToString(app, ctx)

    const teleported = ctx.teleports?.body ?? ''
    const dialog = teleported.match(/<div[^>]*role="dialog"[^>]*>/)?.[0] ?? ''
    expect(dialog).toContain('aria-labelledby="')
    const labelId = dialog.match(/aria-labelledby="([^"]+)"/)?.[1] ?? ''
    expect(labelId).not.toBe('')
    expect(teleported).toMatch(new RegExp('id="' + labelId + '"[^>]*>确认收藏<'))
  })

  it('登录与创作页的错误提示都使用 role="alert"', () => {
    const expectations: Array<[string, string, number]> = [
      ['login', loginSource, 4],
      ['authoring', authoringSource, 7],
    ]

    for (const [file, source, count] of expectations) {
      const openings = source.match(/<p\b[^>]*class="error-text"[^>]*>/g) ?? []
      expect(openings, file + ' error-text 数量').toHaveLength(count)
      for (const opening of openings) {
        expect(opening, file + ' 错误提示需 role=alert').toContain('role="alert"')
      }
    }
  })
})
