import { onScopeDispose, readonly, shallowRef } from 'vue'
import { platform, type PdfPrintResult } from '@/platform'
import { saveBlob } from '@/utils/save'
import { canvasBlob, loadPdfLib } from './assets'
import { readInvoiceSource, type InvoiceFace, type InvoicePrintSource, type RenderableFace } from './faces'
import { renderSheet, type PrintPlacement, type PrintSheet } from './layout'

type SourceError = { sourceId: string; message: string }

export interface InvoicePrintJobOptions {
  copies?: number
  printerName?: string | null
  duplex?: boolean
  collate?: boolean
  colorMode?: 'color' | 'grayscale' | 'bw'
  compatFlat?: boolean
  strictPaper?: boolean
  forceCustom?: boolean
  printMode?: 'pdfium' | 'system'
}

/** 放在发票工作页的 setup 中，清单与排版切换时复用同一实例。 */
export function useInvoicePrint() {
  const faces = shallowRef<InvoiceFace[]>([])
  const errors = shallowRef<SourceError[]>([])
  const reading = shallowRef(false)
  const loaded = new Map<string, Map<number, RenderableFace>>()
  const operations = new Set<AbortController>()
  const urls = new Set<string>()
  let session = new AbortController()
  let disposePrint: (() => void) | undefined
  let disposed = false

  function releaseUrl(url: string) {
    if (urls.delete(url)) URL.revokeObjectURL(url)
  }

  function holdUrl(blob: Blob) {
    const url = URL.createObjectURL(blob)
    urls.add(url)
    return url
  }

  function clear() {
    session.abort()
    session = new AbortController()
    operations.forEach(operation => operation.abort())
    operations.clear()
    disposePrint?.()
    urls.forEach(releaseUrl)
    loaded.clear()
    faces.value = []
    errors.value = []
    reading.value = false
  }

  onScopeDispose(() => {
    disposed = true
    clear()
  })

  function setSources(sources: readonly InvoicePrintSource[]) {
    clear()
    return appendSources(sources)
  }

  // 继续收票时保留旧票面及其本机预览缓存；清空批次才释放。
  async function appendSources(sources: readonly InvoicePrintSource[]) {
    if (disposed) throw new Error('发票工作页已关闭')
    const owner = session
    reading.value = true
    const found: InvoiceFace[] = [...faces.value]
    const failed: SourceError[] = [...errors.value]
    try {
      for (const source of sources) {
        if (loaded.has(source.id)) continue
        const controller = new AbortController()
        const abort = () => controller.abort()
        owner.signal.addEventListener('abort', abort, { once: true })
        try {
          const pages = await readInvoiceSource(source, controller.signal)
          owner.signal.throwIfAborted()
          loaded.set(source.id, new Map(pages.map(page => [page.page, page])))
          for (const page of pages) {
            found.push({
              sourceId: page.sourceId, page: page.page, kind: page.kind,
              widthMm: page.widthMm, heightMm: page.heightMm,
            })
          }
        } catch (error) {
          owner.signal.removeEventListener('abort', abort)
          controller.abort()
          if (owner.signal.aborted) return
          // PDF 解析错误可能包含原件片段，界面仅使用统一的处理提示。
          failed.push({ sourceId: source.id, message: '无法读取票面，请检查文件格式或密码' })
        }
      }
      faces.value = found
      errors.value = failed
    } finally {
      if (!owner.signal.aborted) reading.value = false
    }
  }

  async function run<T>(work: (signal: AbortSignal) => Promise<T>, caller?: AbortSignal): Promise<T> {
    if (disposed) throw new DOMException('发票工作页已关闭', 'AbortError')
    caller?.throwIfAborted()
    const operation = new AbortController()
    const abort = () => operation.abort()
    operations.add(operation)
    caller?.addEventListener('abort', abort, { once: true })
    try {
      return await work(operation.signal)
    } finally {
      caller?.removeEventListener('abort', abort)
      operations.delete(operation)
    }
  }

  function getFace(item: PrintPlacement) {
    const face = loaded.get(item.sourceId)?.get(item.page)
    if (!face) throw new Error('票面已清除或无法读取，请重新选择')
    return face
  }

  async function imageBlob(canvas: HTMLCanvasElement, signal: AbortSignal) {
    try {
      const blob = await canvasBlob(canvas)
      signal.throwIfAborted()
      return blob
    } finally {
      canvas.width = canvas.height = 0
    }
  }

  function preview(item: { sheet: PrintSheet } | { face: InvoiceFace }, caller?: AbortSignal) {
    return run(async signal => {
      const canvas = 'sheet' in item
        ? await renderSheet(item.sheet, getFace, 126, signal)
        : await getFace(item.face).draw(126 / 25.4, signal)
      return holdUrl(await imageBlob(canvas, signal))
    }, caller)
  }

  async function composePdf(
    sheets: readonly PrintSheet[],
    signal: AbortSignal,
    repeatCopies = 1,
    collate = true,
  ) {
    if (!sheets.length) throw new Error('请先选择要导出的票面')
    const { default: pdfLib } = await loadPdfLib()
    signal.throwIfAborted()
    const pdf = await pdfLib.PDFDocument.create()
    const embedded: Array<{ image: Awaited<ReturnType<typeof pdf.embedPng>>; width: number; height: number }> = []
    for (const sheet of sheets) {
      const width = sheet.layout.paperWidthMm * 72 / 25.4
      const height = sheet.layout.paperHeightMm * 72 / 25.4
      const blob = await imageBlob(await renderSheet(sheet, getFace, 300, signal), signal)
      const image = await pdf.embedPng(await blob.arrayBuffer())
      signal.throwIfAborted()
      embedded.push({ image, width, height })
    }
    const copies = Math.max(1, Math.min(100, Math.round(repeatCopies)))
    if (collate) {
      for (let c = 0; c < copies; c++) {
        for (const item of embedded) {
          pdf.addPage([item.width, item.height]).drawImage(item.image, { x: 0, y: 0, width: item.width, height: item.height })
        }
      }
    } else {
      for (const item of embedded) {
        for (let c = 0; c < copies; c++) {
          pdf.addPage([item.width, item.height]).drawImage(item.image, { x: 0, y: 0, width: item.width, height: item.height })
        }
      }
    }
    const bytes = await pdf.save()
    signal.throwIfAborted()
    return new Blob([bytes], { type: 'application/pdf' })
  }

  function exportPdf(sheets: readonly PrintSheet[]) {
    return run(signal => composePdf(sheets, signal))
  }

  function savePdf(sheets: readonly PrintSheet[], filename = '发票排版.pdf') {
    return run(async signal => {
      const blob = await composePdf(sheets, signal)
      signal.throwIfAborted()
      return saveBlob(blob, filename)
    })
  }

  async function printPdfInIframe(blob: Blob, signal: AbortSignal) {
    const url = holdUrl(blob)
    const iframe = document.createElement('iframe')
    iframe.style.cssText = 'position:fixed;right:-9999px;bottom:0;width:1px;height:1px;border:0;'
    const cleanup = () => {
      iframe.remove()
      releaseUrl(url)
      if (disposePrint === cleanup) disposePrint = undefined
    }
    disposePrint = cleanup
    try {
      await new Promise<void>((resolve, reject) => {
        const onAbort = () => {
          cleanup()
          reject(new DOMException('打印已取消', 'AbortError'))
        }
        signal.addEventListener('abort', onAbort, { once: true })
        iframe.onload = () => {
          setTimeout(() => {
            signal.removeEventListener('abort', onAbort)
            if (signal.aborted) { cleanup(); reject(new DOMException('打印已取消', 'AbortError')); return }
            try {
              iframe.contentWindow?.focus()
              iframe.contentWindow?.print()
              resolve()
            } catch (err) {
              cleanup()
              reject(err instanceof Error ? err : new Error('未能调起 PDF 打印对话框'))
            }
          }, 200)
        }
        iframe.onerror = () => {
          signal.removeEventListener('abort', onAbort)
          cleanup()
          reject(new Error('无法加载待打印 PDF'))
        }
        iframe.src = url
        document.body.appendChild(iframe)
      })
      setTimeout(cleanup, 120_000)
    } catch (err) {
      cleanup()
      throw err
    }
  }

  function print(sheets: readonly PrintSheet[], copiesOrOptions: number | InvoicePrintJobOptions = 1): Promise<PdfPrintResult> {
    return run(async signal => {
      if (disposePrint) throw new Error('请先关闭当前打印窗口')
      const opts: InvoicePrintJobOptions = typeof copiesOrOptions === 'number'
        ? { copies: copiesOrOptions }
        : copiesOrOptions
      const copies = opts.copies ?? 1
      if (!Number.isInteger(copies) || copies < 1 || copies > 100) throw new Error('打印份数必须在 1 到 100 之间')
      if (!sheets.length) throw new Error('请先选择要打印的票面')
      const { paperWidthMm: width, paperHeightMm: height } = sheets[0].layout
      if (sheets.some(({ layout }) => layout.paperWidthMm !== width || layout.paperHeightMm !== height)) {
        throw new Error('请分组打印不同纸幅或方向的纸页')
      }

      const useNativePdfium = platform.isDesktop && opts.printMode !== 'system'
      if (useNativePdfium) {
        // 桌面端 PDFium 原生打印：份数与逐份直接下发给 Windows 驱动，无需膨胀 PDF 页数
        const blob = await composePdf(sheets, signal, 1, true)
        signal.throwIfAborted()
        return await platform.print.printPdf(blob, {
          printerName: opts.printerName ?? null,
          copies,
          duplex: opts.duplex ?? false,
          collate: opts.collate ?? true,
          colorMode: opts.colorMode ?? sheets[0].layout.colorMode ?? 'color',
          paperWidthMm: width,
          paperHeightMm: height,
          strictPaper: opts.strictPaper ?? false,
          forceCustom: opts.forceCustom ?? false,
          compatFlat: opts.compatFlat ?? false,
        })
      }

      // Web 端与系统打印框模式：合成真实 PDF Blob 通过隐藏 iframe 调起内置 PDF 打印，消除 HTML <img> 硬裁切
      const blob = await composePdf(sheets, signal, copies, opts.collate ?? true)
      signal.throwIfAborted()
      await printPdfInIframe(blob, signal)
      return { success: true, message: '已调起打印对话框' }
    })
  }

  return {
    faces: readonly(faces), errors: readonly(errors), reading: readonly(reading),
    setSources,
    appendSources, clear, preview, releaseUrl, exportPdf, savePdf, print,
  }
}

export type InvoicePrint = ReturnType<typeof useInvoicePrint>
