import { defineConfig, devices } from '@playwright/test'

/**
 * RouteMap 运行态测试专用配置：不依赖真实后端和真实高德网络。
 * - map-no-key：VITE_AMAP_KEY 为空，验证零请求直接走 SVG；
 * - map-key：注入假 AMap / 拦截脚本请求，验证在线模式与失败回退。
 * API 请求全部在用例里用 page.route 拦截，端口与默认 E2E 分开，避免误复用。
 */
const NO_KEY_PORT = 5180
const KEY_PORT = 5181
const NO_KEY_URL = 'http://localhost:' + NO_KEY_PORT
const KEY_URL = 'http://localhost:' + KEY_PORT

// 本机默认用系统 Chrome（免 playwright install）；CI 里没有 Chrome，走自带 Chromium。
const CHANNEL = process.env.E2E_CHANNEL ?? 'chrome'
const browserUse = CHANNEL === 'chromium' ? {} : { channel: CHANNEL }

export default defineConfig({
  testDir: './e2e-map',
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
    locale: 'zh-CN',
    timezoneId: 'Asia/Shanghai',
    // focusStop 在 reduced-motion 下跳转而不是平滑滚动，避免点击前的滚动时序抖动
    reducedMotion: 'reduce',
    viewport: { width: 1280, height: 1000 },
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'off',
  },
  projects: [
    {
      name: 'map-no-key',
      testMatch: /no-key\.e2e\.ts$/,
      use: { baseURL: NO_KEY_URL },
    },
    {
      name: 'map-key',
      testMatch: /key-.*\.e2e\.ts$/,
      use: { baseURL: KEY_URL },
    },
  ],
  webServer: [
    {
      command: 'node ./scripts/dev-e2e-map.mjs --port ' + NO_KEY_PORT,
      url: NO_KEY_URL,
      reuseExistingServer: false,
      timeout: 120_000,
      stdout: 'ignore',
      stderr: 'pipe',
    },
    {
      command:
        'node ./scripts/dev-e2e-map.mjs --port ' +
        KEY_PORT +
        ' --amap-key e2e-test-key --amap-security-code e2e-test-security',
      url: KEY_URL,
      reuseExistingServer: false,
      timeout: 120_000,
      stdout: 'ignore',
      stderr: 'pipe',
    },
  ],
})
