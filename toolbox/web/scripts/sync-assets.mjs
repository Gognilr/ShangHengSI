import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const webRoot = path.resolve(__dirname, '..')
const repoRoot = path.resolve(webRoot, '../..')

function copyDir(src, dest) {
  if (!fs.existsSync(src)) {
    throw new Error(`缺少源目录：${src}`)
  }
  fs.mkdirSync(dest, { recursive: true })
  for (const entry of fs.readdirSync(src, { withFileTypes: true })) {
    const srcPath = path.join(src, entry.name)
    const destPath = path.join(dest, entry.name)
    if (entry.isDirectory()) {
      copyDir(srcPath, destPath)
    } else if (entry.isFile()) {
      fs.copyFileSync(srcPath, destPath)
    }
  }
}

function copyFileIfExists(src, dest) {
  if (!fs.existsSync(src)) {
    throw new Error(`缺少必需文件：${src}`)
  }
  fs.mkdirSync(path.dirname(dest), { recursive: true })
  fs.copyFileSync(src, dest)
}

// 1. 复用商衡主站发票离线资源（PDF.js cmaps / standard_fonts / wasm / pdf-lib / jszip）
const invoiceSrc = path.join(repoRoot, 'frontend', 'public', 'invoice-print')
const invoiceDest = path.join(webRoot, 'public', 'invoice-print')
copyDir(invoiceSrc, invoiceDest)

// 2. 同步 MLightCAD 本地 Worker 与 WASM（零外联）
const workersDest = path.join(webRoot, 'public', 'cad-assets', 'workers')
const nm = path.join(webRoot, 'node_modules', '@mlightcad')

copyFileIfExists(
  path.join(nm, 'cad-simple-viewer', 'dist', 'mtext-renderer-worker.js'),
  path.join(workersDest, 'mtext-renderer-worker.js'),
)
copyFileIfExists(
  path.join(nm, 'libredwg-converter', 'dist', 'libredwg-parser-worker.js'),
  path.join(workersDest, 'libredwg-parser-worker.js'),
)
copyFileIfExists(
  path.join(nm, 'libredwg-converter', 'dist', 'libredwg-web.wasm'),
  path.join(workersDest, 'libredwg-web.wasm'),
)

console.log('[toolbox/web] 离线资源同步完成：invoice-print 与 cad-assets/workers 已就绪。')
