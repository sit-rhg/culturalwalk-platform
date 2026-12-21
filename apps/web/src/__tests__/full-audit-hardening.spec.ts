/**
 * 全项目白盒审计（Issue #265 / 台账 P-110）前端回归测试集。
 */
import { afterEach, describe, expect, it, vi } from 'vitest'

import { favoriteState } from '@/api/adapters'
import { canDeleteDraft, THEME_TAG_OPTIONS } from '@/pages/authoring/draft'
import { BASE_BROWSE_THEMES, rankThemes } from '@/pages/browse/filters'
import { buildMapPins } from '@/pages/route-detail/logic'
import { latestReviewNotice, latestReviewReason, replaceNotification } from '@/pages/submit/draft-state'
import submitPageSource from '@/pages/submit/index.vue?raw'
import { resolvePlacePhotos } from '@/shared/demo-photos'
import { readItem, removeItem, writeItem } from '@/shared/storage'

describe('全项目白盒审计前端 P0/P1/P2 修复回归测试（P-110）', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('FE-P0-1：访问 localStorage getter 抛出 SecurityError 时安全降级到内存，绝不启动白屏', () => {
    const desc = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
    Object.defineProperty(globalThis, 'localStorage', {
      configurable: true,
      get() {
        throw new DOMException('Access is denied for this document.', 'SecurityError')
      },
    })
    try {
      expect(() => writeItem('cw_audit_key', 'val-1')).not.toThrow()
      expect(readItem('cw_audit_key')).toBe('val-1')
      expect(() => removeItem('cw_audit_key')).not.toThrow()
      expect(readItem('cw_audit_key')).toBeNull()
    } finally {
      if (desc) Object.defineProperty(globalThis, 'localStorage', desc)
      else delete (globalThis as { localStorage?: Storage }).localStorage
    }
  })

  it('FE-P1-11：resolvePlacePhotos 不再做危险反向子串误配，未收录实景图的点位返回空而非随机张冠李戴', () => {
    expect(resolvePlacePhotos('博物馆')).toEqual([])
    expect(resolvePlacePhotos('故居')).toEqual([])
    expect(resolvePlacePhotos('谢子龙影像艺术馆')).toEqual([])
    expect(resolvePlacePhotos('李自健美术馆')).toEqual([])
    expect(resolvePlacePhotos('岳麓书院').length).toBeGreaterThanOrEqual(1)
  })

  it('FE-P1-7：rankThemes 传入基础兜底词表后，深链单主题筛选仍保留主流主题入口', () => {
    const tags = rankThemes(['非遗'], '非遗', 10, BASE_BROWSE_THEMES)
    expect(tags[0]).toBe('非遗')
    expect(tags).toHaveLength(10)
    expect(tags).toContain('历史')
    expect(tags).toContain('建筑')
  })

  it('FE-P1-9 + BE-P1-2：创作页主题词表补齐教育/近代史/工业/文学/宗教，且允许删除作者 Fork 零版本草稿', () => {
    for (const tag of ['教育', '近代史', '工业', '文学', '宗教']) {
      expect(THEME_TAG_OPTIONS).toContain(tag)
    }
    expect(
      canDeleteDraft({
        id: 'd-fork',
        title: 'Fork草稿',
        state: 'EDITING',
        route_id: 'r-1',
        base_version_id: 'v-1',
        lock_version: 1,
      }),
    ).toBe(true)
    expect(
      canDeleteDraft({
        id: 'd-pub',
        title: '已发布草稿',
        state: 'EDITING',
        route_id: 'r-1',
        base_version_id: null,
        lock_version: 2,
      }),
    ).toBe(false)
  })

  it('FE-P2-2：favoriteState 在存在 favorite_count 时同步增减，且不降成负数', () => {
    const liked = favoriteState(
      { id: 'r-1', title: '路线', is_favorited: false, favorite_count: 3 } as never,
      true,
    )
    expect(liked.is_favorited).toBe(true)
    expect(liked.favorite_count).toBe(4)

    const unliked = favoriteState(
      { id: 'r-1', title: '路线', is_favorited: true, favorite_count: 0 } as never,
      false,
    )
    expect(unliked.is_favorited).toBe(false)
    expect(unliked.favorite_count).toBe(0)
  })

  it('FE-P2-5：buildMapPins 过滤 NaN / 非有限坐标节点，避免单个脏坐标导致整图塌缩到中心', () => {
    const pins = buildMapPins([
      {
        position: 1,
        place: { id: 'p-1', name: '岳麓书院', lat: 28.1855, lon: 112.9513 },
      },
      {
        position: 2,
        place: { id: 'p-bad', name: '脏坐标点', lat: Number.NaN, lon: 112.97 },
      },
      {
        position: 3,
        place: { id: 'p-2', name: '天心阁', lat: 28.1916, lon: 112.9877 },
      },
    ] as never)
    expect(pins).toHaveLength(2)
    expect(pins[0].x).not.toBe(pins[1].x)
  })

  it('FE-P2-6：latestReviewReason 同时识别 review_rejected，且优先展示未读退回/拒绝理由', () => {
    expect(
      latestReviewReason([
        {
          id: 'n-old-read',
          type: 'review_request_changes',
          payload: { reason: '已读的较新退回' },
          read_at: '2026-06-03T00:00:00Z',
          created_at: '2026-06-03T00:00:00Z',
        },
        {
          id: 'n-unread-reject',
          type: 'review_rejected',
          payload: { reason: '地点信息缺失权威出处，已拒绝' },
          read_at: null,
          created_at: '2026-06-02T00:00:00Z',
        },
      ]),
    ).toBe('地点信息缺失权威出处，已拒绝')
  })

  it('FE-P1-1 + FE-P1-10：fetchAllPlaces / fetchMyDrafts / fetchReviewTasks 自动循 next_cursor 跨页拉齐并去重', async () => {
    vi.stubEnv('VITE_USE_MOCK', 'false')
    vi.resetModules()
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [
              { id: 'p-1', name: '岳麓书院' },
              { id: 'p-2', name: '橘子洲' },
            ],
            next_cursor: 'c-2',
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [
              { id: 'p-2', name: '橘子洲' },
              { id: 'p-3', name: '天心阁' },
            ],
            next_cursor: null,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      )
    vi.stubGlobal('fetch', fetchMock)

    const endpoints = await import('@/api/endpoints')
    const places = await endpoints.fetchAllPlaces()
    expect(places.map((p) => p.id)).toEqual(['p-1', 'p-2', 'p-3'])
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('FE-P2-6 尾项（P-111）：latestReviewNotice 仅展示未读退回/拒绝提醒、杜绝跨草稿串显，且投稿页点击「知道了」持久化标已读', () => {
    const editingDraft = {
      id: 'd-1',
      title: '岳麓书院古建线',
      state: 'EDITING' as const,
      route_id: 'r-1',
      lock_version: 2,
      updated_at: '2026-06-03T00:00:00Z',
    }
    const unrelatedEditingDraft = {
      id: 'd-2',
      title: '全新无关草稿 B',
      state: 'EDITING' as const,
      lock_version: 1,
      updated_at: '2026-06-04T00:00:00Z',
    }

    // 真实后端 payload 为 { submission_id, title, decision, route_id?, reason }（不含 draft_id）
    const unreadReject = latestReviewNotice(
      [
        {
          id: 'n-1',
          type: 'review_rejected',
          payload: {
            submission_id: 's-1',
            title: '岳麓书院古建线',
            decision: 'reject',
            reason: '缺少官方出处链接',
          },
          read_at: null,
          created_at: '2026-06-03T00:00:00Z',
        },
      ],
      [editingDraft],
    )
    expect(unreadReject).toEqual({
      notificationId: 'n-1',
      reason: '缺少官方出处链接',
      draftTitle: '岳麓书院古建线',
      isRejected: true,
      unread: true,
    })

    // 若 payload 省略 title 但带 route_id，可按 route_id 回填对应草稿标题
    const byRouteId = latestReviewNotice(
      [
        {
          id: 'n-route',
          type: 'review_request_changes',
          payload: { route_id: 'r-1', reason: '补充步行时长' },
          read_at: null,
          created_at: '2026-06-03T01:00:00Z',
        },
      ],
      [editingDraft],
    )
    expect(byRouteId).toMatchObject({
      notificationId: 'n-route',
      draftTitle: '岳麓书院古建线',
      isRejected: false,
      unread: true,
    })

    // 历史已读通知不得在新建无关 EDITING 草稿时跨草稿串显，且标已读后切页重进不再重现
    const readNotice = [
      {
        id: 'n-2',
        type: 'review_request_changes',
        payload: { submission_id: 's-0', title: '老城漫步', decision: 'request_changes', reason: '补充步行时长' },
        read_at: '2026-06-02T00:00:00Z',
        created_at: '2026-06-02T00:00:00Z',
      },
    ]
    expect(latestReviewNotice(readNotice, [unrelatedEditingDraft])).toBeNull()
    expect(latestReviewNotice(readNotice, [editingDraft])).toBeNull()

    // 标已读更新本地列表后，最新横幅应立即清零
    const unreadList = [
      {
        id: 'n-3',
        type: 'review_request_changes',
        payload: { title: '老城漫步', reason: '补充开放时间' },
        read_at: null,
        created_at: '2026-06-03T02:00:00Z',
      },
    ]
    const afterRead = replaceNotification(unreadList, {
      ...unreadList[0],
      read_at: '2026-06-03T03:00:00Z',
    })
    expect(latestReviewNotice(afterRead, [editingDraft])).toBeNull()
    expect(submitPageSource).toContain('markNotificationRead')
    expect(submitPageSource).toContain('@click="dismissReviewNotice"')
  })

  it('FE-P2-4 永久守护（P-111）：全站 apps/web/src 所有 .vue <template> 中的 <img> 均须绑定 @error 破图降级', () => {
    function extractVueTemplate(source: string): string {
      const openMatch = /<template\b(?:[^>"']|"[^"]*"|'[^']*')*>/i.exec(source)
      if (!openMatch) return ''
      let depth = 1
      const start = openMatch.index + openMatch[0].length
      const tokenRe = /<\/?template\b(?:[^>"']|"[^"]*"|'[^']*')*>/gi
      tokenRe.lastIndex = start
      let token: RegExpExecArray | null
      while ((token = tokenRe.exec(source)) !== null) {
        if (token[0].startsWith('</')) {
          depth -= 1
          if (depth === 0) return source.slice(start, token.index)
        } else if (!token[0].endsWith('/>')) {
          depth += 1
        }
      }
      return source.slice(start)
    }

    function findImgsMissingError(source: string): string[] {
      const template = extractVueTemplate(source).replace(/<!--[\s\S]*?-->/g, '')
      const hits: string[] = []
      const imgRe = /<img\b(?:[^>"']|"[^"]*"|'[^']*')*>/gs
      for (const match of template.matchAll(imgRe)) {
        if (!/(?:^|\s)(?:@error|v-on:error)(?:\.[\w-]+)*\s*=/.test(match[0])) {
          hits.push(match[0].replace(/\s+/g, ' '))
        }
      }
      return hits
    }

    // 自检守护解析器：引号内包含 > / =>、嵌套 <template> 与 <script> 示例均不误报，真裸 <img> 必报
    expect(
      findImgsMissingError(
        `<script setup>// <img src="comment-only" /></script>
         <template>
           <template v-if="list.length > 0">
             <img v-if="list.length > 0" :src="url" @error="(e) => onErr(e)" />
           </template>
           <img :src="bad" />
         </template>`,
      ),
    ).toEqual(['<img :src="bad" />'])

    const vueSources = import.meta.glob<string>('../**/*.vue', {
      query: '?raw',
      import: 'default',
      eager: true,
    })
    const entries = Object.entries(vueSources)
    expect(entries.length).toBeGreaterThan(10)
    const missing: string[] = []
    for (const [file, text] of entries) {
      for (const tag of findImgsMissingError(text)) {
        missing.push(`${file}: ${tag}`)
      }
    }
    expect(missing).toEqual([])
  })
})
