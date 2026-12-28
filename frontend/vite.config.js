import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const backendTarget = env.VITE_API_BASE_URL || env.VITE_BACKEND_URL || 'http://localhost:8000'

  return {
    plugins: [react()],
    build: {
      rollupOptions: {
        output: {
          manualChunks(id) {
            if (!id.includes('node_modules')) return undefined
            if (id.includes('pdfjs-dist')) return 'pdf-vendor'
            if (id.includes('docx-preview') || id.includes('jszip')) return 'docx-vendor'
            if (id.includes('lucide-react')) return 'icons-vendor'
            if (id.includes('react-dom') || id.includes('/react/')) return 'react-vendor'
            return undefined
          },
        },
      },
    },
    server: {
      host: '0.0.0.0',
      port: 4000,
      ...(env.TRULIN_ALLOW_BS_LOCAL === '1' || process.env.TRULIN_ALLOW_BS_LOCAL === '1'
        ? { allowedHosts: ['bs-local.com'] }
        : {}),
      watch: {
        usePolling: true,
      },
      proxy: {
        '/v1': {
          target: backendTarget,
          changeOrigin: true,
          secure: false,
        },
        '/health': {
          target: backendTarget,
          changeOrigin: true,
          secure: false,
        },
        '/ready': {
          target: backendTarget,
          changeOrigin: true,
          secure: false,
        }
      }
    },
    preview: {
      host: '127.0.0.1',
      port: 4173,
      proxy: {
        '/v1': {
          target: backendTarget,
          changeOrigin: true,
          secure: false,
        },
        '/health': {
          target: backendTarget,
          changeOrigin: true,
          secure: false,
        },
        '/ready': {
          target: backendTarget,
          changeOrigin: true,
          secure: false,
        }
      }
    }
  }
})
