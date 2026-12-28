#!/usr/bin/env node
/**
 * 地图 E2E 专用开发服务器：按端口启动 Vite，并显式指定高德 Key / 安全密钥。
 *
 * 为什么不直接在 package.json 里写环境变量：
 * npm script 在 Windows 上走 cmd，前缀式环境变量赋值不生效，也没装 cross-env。
 * 这里同时把 VITE_AMAP_KEY / VITE_AMAP_SECURITY_CODE 显式写成命令行传入值（可为空），
 * 避免继承开发者 shell 里的真实 Key，也覆盖本地 .env.local，保证 CI 与本地一致。
 */
import { spawn } from 'node:child_process'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'

const require = createRequire(import.meta.url)
// 只解析包位置再拼 bin：vite 5.4.21 的 exports 没有暴露 ./bin/vite.js。
const viteBin = join(dirname(require.resolve('vite/package.json')), 'bin', 'vite.js')

const args = process.argv.slice(2)

function valueAfter(flag) {
  const index = args.indexOf(flag)
  return index >= 0 ? (args[index + 1] ?? '') : ''
}

const port = valueAfter('--port') || '5173'
const amapKey = valueAfter('--amap-key')
const amapSecurityCode = valueAfter('--amap-security-code')

const child = spawn(process.execPath, [viteBin, '--port', port, '--strictPort'], {
  stdio: 'inherit',
  env: {
    ...process.env,
    VITE_USE_MOCK: 'false',
    VITE_AMAP_KEY: amapKey,
    VITE_AMAP_SECURITY_CODE: amapSecurityCode,
  },
})

// 把中断信号转给 vite：否则 Ctrl+C 只杀掉这层壳，子进程会继续占着端口
for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, () => child.kill(signal))
}

child.on('exit', (code, signal) => {
  // 被信号杀掉不是成功：按 signal 退出时如果把空 code 当 0，脚本会谎报通过
  process.exit(code ?? (signal ? 1 : 0))
})
