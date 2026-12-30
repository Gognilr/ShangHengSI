import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

const toolboxRoot = fileURLToPath(new URL('.', import.meta.url))
const frontendSrc = fileURLToPath(new URL('../../frontend/src', import.meta.url))
const toolboxSrc = fileURLToPath(new URL('./src', import.meta.url))

export default defineConfig({
  root: toolboxRoot,
  base: './',
  plugins: [vue()],
  resolve: {
    alias: [
      // 匿名工具箱自身别名
      { find: '@tb', replacement: toolboxSrc },
      // 解除复用发票组件时的主站桌面桥、保存工具与接口耦合，确保零主站代码进入匿名包
      { find: /^@\/platform$/, replacement: fileURLToPath(new URL('./src/shims/platform.ts', import.meta.url)) },
      { find: /^@\/utils\/save$/, replacement: fileURLToPath(new URL('./src/shims/save.ts', import.meta.url)) },
      { find: /^@\/api\/invoice$/, replacement: fileURLToPath(new URL('./src/shims/invoiceTypes.ts', import.meta.url)) },
      { find: /^@\/components\/ui\/SiNotice\.vue$/, replacement: fileURLToPath(new URL('../../frontend/src/components/ui/SiNotice.vue', import.meta.url)) },
      { find: '@', replacement: frontendSrc },
    ],
  },
  server: {
    port: 5174,
    fs: {
      allow: [toolboxRoot, fileURLToPath(new URL('../../frontend', import.meta.url))],
    },
    proxy: {
      '/api/toolbox/v1': {
        target: process.env.TOOLBOX_API_PROXY || 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
    chunkSizeWarningLimit: 2400,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes('@mlightcad') || id.includes('three')) return 'cad-engine'
          if (id.includes('pdfjs-dist')) return 'pdf-viewer'
          if (id.includes('element-plus')) return 'ui-ep'
          if (id.includes('node_modules')) return 'vendor'
          return undefined
        },
      },
    },
  },
  test: {
    environment: 'jsdom',
    globals: true,
    testTimeout: 30000,
    include: ['tests/**/*.test.ts'],
  },
})
