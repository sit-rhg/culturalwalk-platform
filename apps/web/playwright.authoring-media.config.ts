import { defineConfig, devices } from '@playwright/test'

/**
 * 作者端媒体浏览器专用配置：真实浏览器 UI + 上传 input，不依赖真实后端。
 * 页面以 VITE_USE_MOCK=false 启动，所有 /api/v1 请求由用例里的 page.route
 * 提供确定性扫描状态、412 与请求记录；端口与默认 E2E 分开，避免误复用。
 */
const PORT = 5182
const BASE_URL = 'http://localhost:' + PORT

// 本机默认用系统 Chrome（免 playwright install）；CI 里没有 Chrome，走自带 Chromium。
const CHANNEL = process.env.E2E_CHANNEL ?? 'chrome'
const browserUse = CHANNEL === 'chromium' ? {} : { channel: CHANNEL }

export default defineConfig({
  testDir: './e2e-authoring-media',
  testMatch: /.*\.e2e\.ts$/,
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: [['list']],
  use: {
    ...devices['Desktop Chrome'],
    ...browserUse,
    baseURL: BASE_URL,
    locale: 'zh-CN',
    timezoneId: 'Asia/Shanghai',
    reducedMotion: 'reduce',
    viewport: { width: 1280, height: 1000 },
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'off',
  },
  webServer: {
    command: 'node ./scripts/dev-e2e-authoring-media.mjs --port ' + PORT,
    url: BASE_URL,
    reuseExistingServer: false,
    timeout: 120_000,
    stdout: 'ignore',
    stderr: 'pipe',
  },
})
