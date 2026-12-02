import type { PDFDocumentProxy } from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import { assetRoot, loadZip } from './assets'
import { loadPrintFont, PRINT_FONT, withOfdText } from './fonts'
import { readOfd } from './ofd.js'
import { readInvoiceXml } from './xml'

export interface InvoicePrintSource {
  /** W-02 使用批内来源标识。同名文件也有独立 ID。 */
  id: string
  file: File
}

export interface InvoiceFace {
  sourceId: string
  /** PDF、图片与 OFD 的页序从 1 开始。XML 字段预览也按页编号。 */
  page: number
  kind: 'pdf' | 'ofd' | 'xml' | 'image'
  widthMm: number
  heightMm: number
}

export interface RenderableFace extends InvoiceFace {
  draw(scale: number, signal: AbortSignal): Promise<HTMLCanvasElement>
}

export function makeCanvas(width: number, height: number) {
  const canvas = document.createElement('canvas')
  canvas.width = Math.max(1, Math.round(width))
  canvas.height = Math.max(1, Math.round(height))
  const context = canvas.getContext('2d', { alpha: false })!
  context.fillStyle = 'white'
  context.fillRect(0, 0, canvas.width, canvas.height)
  return { canvas, context }
}

function limitScale(widthMm: number, heightMm: number, scale: number) {
  return Math.min(scale, 4096 / Math.max(widthMm, heightMm))
}

async function readPdf(file: File, signal: AbortSignal) {
  const [pdfjs, data] = await Promise.all([import('pdfjs-dist'), file.arrayBuffer()])
  signal.throwIfAborted()
  pdfjs.GlobalWorkerOptions.workerSrc = workerUrl
  const task = pdfjs.getDocument({
    data,
    cMapUrl: assetRoot + 'cmaps/',
    cMapPacked: true,
    standardFontDataUrl: assetRoot + 'standard_fonts/',
    wasmUrl: assetRoot + 'wasm/',
    iccUrl: assetRoot + 'iccs/',
    enableXfa: false,
    verbosity: pdfjs.VerbosityLevel.ERRORS,
  })
  const destroy = () => { void task.destroy().catch(() => {}) }
  signal.addEventListener('abort', destroy, { once: true })
  try {
    return await task.promise
  } catch (error) {
    signal.removeEventListener('abort', destroy)
    destroy()
    throw error
  }
}

async function pdfFaces(pdf: PDFDocumentProxy, sourceId: string, signal: AbortSignal) {
  const faces: RenderableFace[] = []
  for (let number = 1; number <= pdf.numPages; number++) {
    signal.throwIfAborted()
    const page = await pdf.getPage(number)
    const original = page.getViewport({ scale: 25.4 / 72 })
    const widthMm = original.width
    const heightMm = original.height
    faces.push({
      sourceId, kind: 'pdf', page: number, widthMm, heightMm,
      async draw(scale, drawSignal) {
        drawSignal.throwIfAborted()
        const viewport = page.getViewport({ scale: limitScale(widthMm, heightMm, scale) * 25.4 / 72 })
        const { canvas } = makeCanvas(viewport.width, viewport.height)
        const render = page.render({ viewport, canvas })
        const cancel = () => render.cancel()
        drawSignal.addEventListener('abort', cancel, { once: true })
        try {
          await render.promise
          return canvas
        } catch (error) {
          canvas.width = canvas.height = 0
          throw error
        } finally {
          drawSignal.removeEventListener('abort', cancel)
        }
      },
    })
  }
  return faces
}

async function imageFace(file: File, sourceId: string, signal: AbortSignal): Promise<RenderableFace> {
  const header = new Uint8Array(await file.slice(0, 8).arrayBuffer())
  const isJpeg = header[0] === 255 && header[1] === 216 && header[2] === 255
  const isPng = [137, 80, 78, 71, 13, 10, 26, 10].every((byte, i) => header[i] === byte)
  if (!isJpeg && !isPng) throw new Error('图片格式无法读取')
  signal.throwIfAborted()
  const bitmap = await createImageBitmap(file)
  const widthMm = bitmap.width * 25.4 / 300
  const heightMm = bitmap.height * 25.4 / 300
  const close = () => bitmap.close()
  if (signal.aborted) close()
  signal.throwIfAborted()
  signal.addEventListener('abort', close, { once: true })
  return {
    sourceId, kind: 'image', page: 1, widthMm, heightMm,
    async draw(scale, drawSignal) {
      drawSignal.throwIfAborted()
      scale = limitScale(widthMm, heightMm, scale)
      const { canvas, context } = makeCanvas(widthMm * scale, heightMm * scale)
      context.drawImage(bitmap, 0, 0, canvas.width, canvas.height)
      return canvas
    },
  }
}

async function svgCanvas(svg: string, width: number, height: number, scale: number, signal: AbortSignal) {
  const localSvg = await withOfdText(svg, scale / 3.5, signal)
  signal.throwIfAborted()
  const url = URL.createObjectURL(new Blob([localSvg], { type: 'image/svg+xml' }))
  const image = new Image()
  const clear = () => {
    image.removeAttribute('src')
    URL.revokeObjectURL(url)
  }
  signal.addEventListener('abort', clear, { once: true })
  try {
    image.src = url
    await image.decode()
    signal.throwIfAborted()
    const { canvas, context } = makeCanvas(width, height)
    context.drawImage(image, 0, 0, canvas.width, canvas.height)
    return canvas
  } finally {
    signal.removeEventListener('abort', clear)
    clear()
  }
}

async function xmlFaces(file: File, sourceId: string, signal: AbortSignal): Promise<RenderableFace[]> {
  const bytes = new Uint8Array(await file.arrayBuffer())
  signal.throwIfAborted()
  const header = new TextDecoder().decode(bytes.slice(0, 256))
  const encoding = bytes[0] === 255 && bytes[1] === 254 ? 'utf-16le'
    : bytes[0] === 254 && bytes[1] === 255 ? 'utf-16be'
      : /encoding\s*=\s*['"](?:gbk|gb2312|gb18030)['"]/i.test(header) ? 'gb18030' : 'utf-8'
  const fields = readInvoiceXml(new TextDecoder(encoding, { fatal: true }).decode(bytes))
  const title = '数电票 XML 字段预览'
  const widthMm = 210
  await loadPrintFont(title + fields.flat().join(''))
  signal.throwIfAborted()
  const measure = makeCanvas(1, 1).context
  measure.font = `4px ${PRINT_FONT}`
  const rows = fields.flatMap(([label, value]) => {
    const lines: [string, string][] = []
    let line = ''
    for (const char of value.replace(/\s+/g, ' ')) {
      if (measure.measureText(line + char).width > 145) {
        lines.push([lines.length ? '' : label, line])
        line = ''
      }
      line += char
    }
    lines.push([lines.length ? '' : label, line || '—'])
    return lines
  })
  const rowsPerPage = 15
  return Array.from({ length: Math.ceil(rows.length / rowsPerPage) }, (_, index) => ({
    sourceId, kind: 'xml', page: index + 1, widthMm, heightMm: 140,
    async draw(scale, drawSignal) {
      drawSignal.throwIfAborted()
      const { canvas, context } = makeCanvas(widthMm * scale, 140 * scale)
      context.scale(scale, scale)
      context.fillStyle = 'black'
      context.font = `600 6px ${PRINT_FONT}`
      context.fillText(title, 12, 17)
      context.font = `4px ${PRINT_FONT}`
      rows.slice(index * rowsPerPage, (index + 1) * rowsPerPage).forEach(([label, value], row) => {
        const y = 29 + row * 7
        context.fillText(label, 12, y)
        context.fillText(value, 52, y, 145)
      })
      return canvas
    },
  }))
}

export async function readInvoiceSource({ file, id }: InvoicePrintSource, signal: AbortSignal): Promise<RenderableFace[]> {
  signal.throwIfAborted()
  if (file.size > 20 * 1024 * 1024) throw new Error('单个票据文件超过 20 MB')
  const ext = file.name.split('.').pop()?.toLowerCase()
  switch (ext) {
    case 'pdf': return pdfFaces(await readPdf(file, signal), id, signal)
    case 'png':
    case 'jpg':
    case 'jpeg': return [await imageFace(file, id, signal)]
    case 'ofd': {
      const [{ default: zip }, bytes] = await Promise.all([loadZip(), file.arrayBuffer()])
      signal.throwIfAborted()
      const pages = await readOfd(await zip.loadAsync(bytes), signal)
      return pages.map(({ svg, widthMm, heightMm }, index) => ({
        sourceId: id, kind: 'ofd', page: index + 1, widthMm, heightMm,
        draw(scale, drawSignal) {
          const limited = limitScale(widthMm, heightMm, scale)
          return svgCanvas(svg, widthMm * limited, heightMm * limited, limited, drawSignal)
        },
      }))
    }
    case 'xml': return xmlFaces(file, id, signal)
    default: throw new Error('此文件类型无法预览')
  }
}
