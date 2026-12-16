import type { InvoicePrintSource } from './print/faces'

const types = ['pdf', 'ofd', 'xml', 'jpg', 'jpeg', 'png']
const MAX_FILES = 100
const MAX_FILE_BYTES = 20 * 1024 * 1024
const MAX_TOTAL_BYTES = 200 * 1024 * 1024
const MAX_ZIP_ENTRIES = 200
const ext = (name: string) => name.includes('.') ? name.split('.').pop()!.toLowerCase() : ''

export function precheck(files: File[]) {
  if (!files.length) return '没有可读取的文件'
  const bad = files.find(file => ![...types, 'zip'].includes(ext(file.name)))
  if (bad) return `“${bad.name}”不是支持的格式，只收 PDF、OFD、XML、JPG、PNG 和 ZIP`
  if (files.length > MAX_FILES) return `每批不超过 ${MAX_FILES} 个文件`
  const big = files.find(file => file.size > MAX_FILE_BYTES)
  if (big) return `“${big.name}”超过 20 MB，请压缩或拆开后重选`
  if (files.reduce((sum, file) => sum + file.size, 0) > MAX_TOTAL_BYTES) return '每批合计不超过 200 MB，请分批整理'
  return ''
}

const utf8 = new TextDecoder('utf-8')
const gbk = new TextDecoder('gbk', { fatal: true })
// 无 UTF-8 标记时，沿用识别端的 GBK 优先、CP437 回退。
const cp437 = 'ÇüéâäàåçêëèïîìÄÅÉæÆôöòûùÿÖÜ¢£¥₧ƒáíóúñÑªº¿⌐¬½¼¡«»░▒▓│┤╡╢╖╕╣║╗╝╜╛┐└┴┬├─┼╞╟╚╔╩╦╠═╬╧╨╤╥╙╘╒╓╫╪┘┌█▄▌▐▀αßΓπΣσµτΦΘΩδ∞φε∩≡±≥≤⌠⌡÷≈°∙·√ⁿ²■ '

function entryName(bytes: Uint8Array, flags: number) {
  if (flags & 0x800) return utf8.decode(bytes)
  try { return gbk.decode(bytes) } catch {
    return Array.from(bytes, byte => byte < 128 ? String.fromCharCode(byte) : cp437[byte - 128]).join('')
  }
}

function zipEntries(bytes: ArrayBuffer, name: string) {
  const data = new DataView(bytes)
  const u16 = (i: number) => data.getUint16(i, true)
  const u32 = (i: number) => data.getUint32(i, true)
  const invalid = () => new Error(`压缩包无法读取：${name}`)
  if (data.byteLength < 22 || u32(0) !== 0x04034b50) throw invalid()
  let end = data.byteLength - 22
  const first = Math.max(0, end - 65535)
  while (end >= first && (u32(end) !== 0x06054b50 || end + 22 + u16(end + 20) !== data.byteLength)) end--
  if (end < first || u16(end + 4) || u16(end + 6)) throw invalid()
  const count = u16(end + 10)
  if (count > MAX_ZIP_ENTRIES) throw new Error(`压缩包内的条目超过 ${MAX_ZIP_ENTRIES} 个：${name}`)
  let offset = u32(end + 16)
  const limit = offset + u32(end + 12)
  if (limit > end) throw invalid()
  return Array.from({ length: count }, (_, index) => {
    if (offset + 46 > limit || u32(offset) !== 0x02014b50) throw invalid()
    const flags = u16(offset + 8)
    if (flags & 1) throw new Error(`压缩包已加密，请解压后重选：${name}`)
    const length = u16(offset + 28)
    const next = offset + 46 + length + u16(offset + 30) + u16(offset + 32)
    if (next > limit) throw invalid()
    const entry = {
      index: index + 1,
      path: entryName(new Uint8Array(bytes, offset + 46, length), flags),
      method: u16(offset + 10),
      packed: u32(offset + 20),
      size: u32(offset + 24),
      local: u32(offset + 42),
    }
    offset = next
    return entry
  })
}

async function unpack(zip: File, header: DataView, entry: ReturnType<typeof zipEntries>[number], limit: number, signal: AbortSignal) {
  const { local, packed, size, method } = entry
  if (local + 30 > header.byteLength || header.getUint32(local, true) !== 0x04034b50) throw new Error('压缩包条目无法读取')
  const start = local + 30 + header.getUint16(local + 26, true) + header.getUint16(local + 28, true)
  if (start + packed > header.byteLength) throw new Error('压缩包条目无法读取')
  const body = zip.slice(start, start + packed)
  if (method === 0) {
    if (packed !== size) throw new Error('压缩包条目大小与目录不符')
    return [body]
  }
  const reader = body.stream().pipeThrough(new DecompressionStream('deflate-raw')).getReader()
  const abort = () => { void reader.cancel().catch(() => {}) }
  signal.addEventListener('abort', abort, { once: true })
  const chunks: BlobPart[] = []
  let total = 0
  try {
    for (;;) {
      signal.throwIfAborted()
      const part = await reader.read()
      if (part.done) break
      total += part.value.byteLength
      if (total > limit || total > size) throw new Error('压缩包条目解包大小超过限制或与目录不符')
      chunks.push(part.value)
    }
    signal.throwIfAborted()
    if (total !== size) throw new Error('压缩包条目解包大小与目录不符')
    return chunks
  } finally {
    signal.removeEventListener('abort', abort)
    await reader.cancel().catch(() => {})
  }
}

export async function localSources(files: readonly File[], signal: AbortSignal, offset = 0, prefix = '') {
  const sources: InvoicePrintSource[] = []
  let needsExtract = 0
  let count = 0
  let total = 0
  function addEntry(size: number, name: string) {
    if (++count > MAX_FILES) throw new Error(`每批不超过 ${MAX_FILES} 个文件（压缩包按解开后计算）`)
    if (size > MAX_FILE_BYTES) throw new Error(`单个文件不超过 20 MB：${name}`)
  }
  function addSize(size: number) {
    total += size
    if (total > MAX_TOTAL_BYTES) throw new Error('每批合计不超过 200 MB（压缩包按解开后计算）')
  }
  for (const [index, file] of files.entries()) {
    signal.throwIfAborted()
    const id = prefix + String(offset + index + 1)
    if (ext(file.name) !== 'zip') {
      addEntry(file.size, file.name)
      addSize(file.size)
      sources.push({ id, file })
      continue
    }
    const bytes = await file.arrayBuffer()
    signal.throwIfAborted()
    for (const entry of zipEntries(bytes, file.name)) {
      const path = entry.path.split('\0', 1)[0]
      const parts = path.replaceAll('\\', '/').split('/')
      const name = parts[parts.length - 1].replace(/[\u0000-\u001f\u007f]/g, '').trim()
      if (path.endsWith('/') || !name || parts[0] === '__MACOSX' || name.startsWith('.')) continue
      addEntry(entry.size, name)
      if (!types.includes(ext(name))) continue
      const limit = Math.min(MAX_FILE_BYTES, MAX_TOTAL_BYTES - total)
      addSize(entry.size)
      if (entry.method !== 0 && entry.method !== 8) {
        needsExtract++
        continue
      }
      const partsOfFile = await unpack(file, new DataView(bytes), entry, limit, signal)
      sources.push({ id: `${id}:${entry.index}`, file: new File(partsOfFile, name) })
    }
  }
  if (!count) throw new Error('压缩包内没有可读取的文件')
  return { sources, needsExtract }
}
