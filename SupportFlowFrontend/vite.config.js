import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

const target = process.env.VITE_PYTHON_API_URL || 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [vue()],
  server: {
    port: 5173,
    proxy: {
      '/api/python': { target, changeOrigin: true, rewrite: path => path.replace(/^\/api\/python/, '') },
      '/openapi.json': { target, changeOrigin: true }
    }
  }
})
