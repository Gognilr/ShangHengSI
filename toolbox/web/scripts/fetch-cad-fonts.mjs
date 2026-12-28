/**
 * 从 mlightcad/cad-data 拉取精简中文与工程离线字库至 public/cad-assets/fonts/。
 * 仅在获准联网的离线构建机执行一次；生产与运行期严禁联网。
 */
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const fontsDir = path.resolve(__dirname, '..', 'public', 'cad-assets', 'fonts')
const manifestPath = path.join(fontsDir, 'fonts.json')
const BASE_URL = 'https://raw.githubusercontent.com/mlightcad/cad-data/main/fonts/'

async function main() {
  if (!fs.existsSync(manifestPath)) {
    throw new Error(`缺少字体清单：${manifestPath}`)
  }
  const list = JSON.parse(fs.readFileSync(manifestPath, 'utf-8'))
  for (const item of list) {
    const dest = path.join(fontsDir, item.file)
    if (fs.existsSync(dest)) continue
    const res = await fetch(`${BASE_URL}${item.file}`)
    if (!res.ok) throw new Error(`下载字体失败：${item.file} (${res.status})`)
    const buf = Buffer.from(await res.arrayBuffer())
    fs.writeFileSync(dest, buf)
    console.log(`已下载 ${item.file} (${(buf.length / 1024).toFixed(1)} KB)`)
  }
  console.log(`离线字库就绪：共 ${list.length} 个字体文件。`)
}

main().catch(err => {
  console.error(err)
  process.exit(1)
})
