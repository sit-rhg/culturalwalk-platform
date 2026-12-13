import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
      // 契约生成的类型放在 packages/contracts，只读
      '@cw/contracts': fileURLToPath(
        new URL('../../packages/contracts/src/types.ts', import.meta.url),
      ),
    },
  },
  server: {
    port: 5173,
    proxy: {
      // 前端只调 /api，代理到后端；固定 127.0.0.1 避免 Linux Node 24 下 localhost 解析 IPv6 ::1 连接拒绝
      '/api': {
        target: `http://127.0.0.1:${process.env.API_PORT || 8000}`,
        changeOrigin: true,
      },
    },
  },
})
