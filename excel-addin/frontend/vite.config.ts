import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'
import { fileURLToPath } from 'node:url'

export default defineConfig(({ mode }) => ({
  define: {
    'import.meta.env.VITE_BACKEND_PORT': JSON.stringify(
      loadEnv(mode, fileURLToPath(new URL('../../', import.meta.url)), 'BACKEND_PORT').BACKEND_PORT || '38471',
    ),
  },
  // 相对路径：ExcelAddin 用本机 HTTP 服务发布 dist 目录给 WebView2 加载，需要相对路径引用资源
  base: './',
  plugins: [react()],
  server: {
    port: 3100,
  },
}))
