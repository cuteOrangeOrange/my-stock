import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// 开发期把 /api 与 /health 代理到本地 FastAPI，前端一律用相对路径请求，
// 既不用配 CORS，也避免把 127.0.0.1 写死在代码里
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    // 显式绑 IPv4：Node 默认只监听 [::1]，会让 http://127.0.0.1:5173 打不开
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8000', changeOrigin: true },
      '/health': { target: 'http://127.0.0.1:8000', changeOrigin: true },
    },
  },
})
