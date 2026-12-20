import { beforeAll, describe, expect, it } from 'vitest'
import { createSSRApp } from 'vue'
import type { Component } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createMemoryHistory, createRouter } from 'vue-router'

const Blank: Component = { render: () => null }
let SharedPlanPage: Component

beforeAll(async () => {
  SharedPlanPage = (await import('../index.vue')).default
})

describe('/plans/shared/:token 公开分享页', () => {
  it('未登录状态下正常渲染分享页骨架', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: Blank },
        { path: '/planner', component: Blank },
        { path: '/plans/shared/:token', component: SharedPlanPage },
      ],
    })
    await router.push('/plans/shared/demo-share-token-123456')
    await router.isReady()

    const app = createSSRApp(SharedPlanPage)
    app.use(router)
    const html = await renderToString(app)

    expect(html).toContain('分享行程')
    expect(html).toContain('通过公开链接只读查看行程安排与费用区间')
  })
})
