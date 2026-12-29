/**
 * A-12 可访问性收口守护：
 * - 全站每个路由有且仅有一个 h1
 * - base.css 保留 UI-3 令牌并具备键盘焦点环与减少动效规则
 * - Modal 对话框具备 aria-labelledby 与唯一标题 id
 * - 登录、创作与后台等页面错误提示使用 role="alert"
 */
import type { Component } from 'vue'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createMemoryHistory, createRouter } from 'vue-router'

import type { Schemas } from '@/api/types'
import Modal from '@/shared/ui/Modal.vue'
import { logout, updateCachedUser } from '@/shared/session'

import adminSource from '../pages/admin/index.vue?raw'
import authoringSource from '../pages/authoring/index.vue?raw'
import loginSource from '../pages/login/index.vue?raw'
import meSource from '../pages/me/index.vue?raw'
import planSharedSource from '../pages/plan-shared/index.vue?raw'
import plannerSource from '../pages/planner/index.vue?raw'
import routeDetailSource from '../pages/route-detail/index.vue?raw'
import modalSource from '../shared/ui/Modal.vue?raw'
import submitSource from '../pages/submit/index.vue?raw'
import userProfileSource from '../pages/user-profile/index.vue?raw'

const Blank: Component = { render: () => null }

const testUser: Schemas['User'] = {
  id: 'u-a11y',
  username: 'a11y-tester',
  role: 'admin',
}

// 测试环境没有 Node 类型声明；动态拼接模块名避免 TypeScript 解析 node:fs。
async function readBaseCss(): Promise<string> {
  const fs = (await import(/* @vite-ignore */ 'node:' + 'fs')) as {
    readFileSync(path: URL, encoding: 'utf8'): string
  }
  return fs.readFileSync(new URL('../styles/base.css', import.meta.url), 'utf8')
}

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

async function clearSession(): Promise<void> {
  await logout()
}

beforeEach(clearSession)
afterEach(clearSession)

describe('A-12 可访问性收口', () => {
  it('base.css 保留 UI-3 基础令牌并补齐间距/字号/动效/焦点 token', async () => {
    const css = (await readBaseCss()).replace(/\s+/g, ' ')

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

  it('base.css 提供全站键盘焦点环且保留减少动效偏好', async () => {
    const css = (await readBaseCss()).replace(/\s+/g, ' ')

    expect(css).toContain(
      ':where(a, button, summary, input, select, textarea, [tabindex]:not([tabindex="-1"])):focus-visible',
    )
    expect(css).toContain('outline: 2px solid var(--brand)')
    expect(css).toContain('outline-offset: 2px')
    expect(css).toContain('.btn:focus-visible { outline: none;')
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

    updateCachedUser(testUser)
    const loggedIn = await renderPage(Authoring, '/authoring')
    expect(h1Count(loggedIn), '登录分支应只有一个 h1').toBe(1)
  })

  it('route-detail 模板只保留一个 h1 标题', () => {
    const source = routeDetailSource
    expect(source.match(/<h1\b/g) ?? []).toHaveLength(1)
    expect(source).toContain('<h1 class="title">')
  })

  it('8 个升级为 h1 的页面主标题保持 19px 视觉字号', () => {
    const sources = [
      adminSource,
      authoringSource,
      loginSource,
      meSource,
      planSharedSource,
      plannerSource,
      submitSource,
      userProfileSource,
    ]
    for (const source of sources) {
      expect(source).toMatch(/<style scoped>\s*h1\s*\{\s*font-size:\s*19px;/)
    }
    expect(routeDetailSource).toMatch(/\.title\s*\{[^}]*font-size:\s*22px;/)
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

  it('authoring 有草稿但未选中时全页只有一个「新建草稿」按钮', async () => {
    const source = authoringSource

    expect(source).toMatch(
      /const showHeaderCreate = computed\([\s\S]*?drafts\.value\.length === 0[\s\S]*?detail\.value !== null[\s\S]*?createOpen\.value[\s\S]*?\)/,
    )
    expect(source).toMatch(
      /<button\s+v-if="showHeaderCreate"\s+class="btn small"\s+type="button"\s+@click="toggleCreate"\s*>\s*\{\{\s*createOpen \? '收起' : '新建草稿'\s*\}\}\s*<\/button>/,
    )
    expect(source).toMatch(
      /<button\s+v-if="drafts\.length > 0"\s+class="btn ghost small"\s+type="button"\s+@click="createOpen = true"\s*>\s*新建草稿\s*<\/button>/,
    )

    updateCachedUser(testUser)
    const { default: Authoring } = await import('@/pages/authoring/index.vue')
    const html = await renderPage(Authoring, '/authoring')
    const createButtons = html.match(/<button\b[^>]*>[^<]*新建草稿[^<]*<\/button>/g) ?? []
    expect(createButtons, '无草稿首帧仅头部保留新建草稿入口').toHaveLength(1)
  })

  it('Modal 的 Escape 快捷键忽略输入法组合态', () => {
    expect(modalSource).toMatch(
      /if \(event\.isComposing \|\| event\.keyCode === 229\) return\s+if \(event\.key === 'Escape'\) requestClose\(\)/,
    )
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

  it('登录、创作与后台等页面的错误提示都使用 role="alert"', () => {
    const minimums: Array<[string, string, number]> = [
      ['login', loginSource, 4],
      ['authoring', authoringSource, 8],
      ['admin', adminSource, 15],
      ['submit', submitSource, 4],
      ['me', meSource, 3],
      ['planner', plannerSource, 4],
    ]

    for (const [file, source, minCount] of minimums) {
      const openings = source.match(/<p\b[^>]*class="error-text"[^>]*>/g) ?? []
      expect(
        openings.length,
        file + ' error-text 数量不得少于 ' + minCount,
      ).toBeGreaterThanOrEqual(minCount)
      for (const opening of openings) {
        expect(opening, file + ' 错误提示需 role=alert').toContain('role="alert"')
      }
    }
  })

  it('错误态 EmptyState 与收藏失败提示同样可被读屏播报', () => {
    expect(authoringSource).toMatch(/<EmptyState\s+role="alert"\s+v-else-if="!detail && detailError"/)
    expect(planSharedSource).toMatch(/<EmptyState\s+role="alert"\s+:title=/)
    expect(userProfileSource).toContain('<EmptyState role="alert" :title="notFound ? \'用户不存在\' : \'加载失败\'"')
    expect(routeDetailSource).toContain(
      '<EmptyState role="alert" :title="errorTitle" :hint="loadError">',
    )
    expect(routeDetailSource).toContain(':role="favoriteOk ? \'status\' : \'alert\'"')
  })
})
