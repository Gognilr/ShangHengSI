import { onScopeDispose, readonly, shallowRef } from 'vue'
import { saveBlob } from '@/utils/save'
import { canvasBlob, loadPdfLib } from './assets'
import { readInvoiceSource, type InvoiceFace, type InvoicePrintSource, type RenderableFace } from './faces'
import { arrangeInvoiceSheets, renderSheet, type PrintLayout, type PrintPlacement } from './layout'

type SourceError = { sourceId: string; message: string }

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

  async function setSources(sources: readonly InvoicePrintSource[]) {
    if (disposed) throw new Error('发票工作页已关闭')
    clear()
    const owner = session
    reading.value = true
    const found: InvoiceFace[] = []
    const failed: SourceError[] = []
    try {
      for (const source of sources) {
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

  async function sheetImage(
    sheet: ReturnType<typeof arrangeInvoiceSheets>[number], layout: PrintLayout, dpi: number, signal: AbortSignal,
  ) {
    const canvas = await renderSheet(sheet, layout, getFace, dpi, signal)
    try {
      const blob = await canvasBlob(canvas)
      signal.throwIfAborted()
      return blob
    } finally {
      canvas.width = canvas.height = 0
    }
  }

  function preview(placements: readonly PrintPlacement[], layout: PrintLayout, index = 0, caller?: AbortSignal) {
    return run(async signal => {
      const sheet = arrangeInvoiceSheets(placements, layout)[index]
      if (!sheet) return null
      const blob = await sheetImage(sheet, layout, 126, signal)
      signal.throwIfAborted()
      return holdUrl(blob)
    }, caller)
  }

  async function composePdf(placements: readonly PrintPlacement[], layout: PrintLayout, signal: AbortSignal) {
    const options = { ...layout, margins: { ...layout.margins } }
    const sheets = arrangeInvoiceSheets(placements, options)
    if (!sheets.length) throw new Error('请先选择要导出的票面')
    const { default: pdfLib } = await loadPdfLib()
    signal.throwIfAborted()
    const pdf = await pdfLib.PDFDocument.create()
    const width = options.paperWidthMm * 72 / 25.4
    const height = options.paperHeightMm * 72 / 25.4
    for (const sheet of sheets) {
      const blob = await sheetImage(sheet, options, 300, signal)
      const image = await pdf.embedPng(await blob.arrayBuffer())
      signal.throwIfAborted()
      pdf.addPage([width, height]).drawImage(image, { x: 0, y: 0, width, height })
    }
    const bytes = await pdf.save()
    signal.throwIfAborted()
    return new Blob([bytes], { type: 'application/pdf' })
  }

  function exportPdf(placements: readonly PrintPlacement[], layout: PrintLayout) {
    return run(signal => composePdf(placements, layout, signal))
  }

  function savePdf(placements: readonly PrintPlacement[], layout: PrintLayout, filename = '发票排版.pdf') {
    return run(async signal => {
      const blob = await composePdf(placements, layout, signal)
      signal.throwIfAborted()
      return saveBlob(blob, filename)
    })
  }

  function print(placements: readonly PrintPlacement[], layout: PrintLayout, copies = 1) {
    return run(async signal => {
      if (disposePrint) throw new Error('请先关闭当前打印窗口')
      if (!Number.isInteger(copies) || copies < 1 || copies > 100) throw new Error('打印份数必须在 1 到 100 之间')
      const options = { ...layout, margins: { ...layout.margins } }
      const sheets = arrangeInvoiceSheets(placements, options)
      if (!sheets.length) throw new Error('请先选择要打印的票面')
      const area = document.createElement('div')
      area.dataset.siInvoicePrint = ''
      const style = document.createElement('style')
      const width = options.paperWidthMm
      const height = options.paperHeightMm
      style.textContent = `
        @media screen { [data-si-invoice-print] { display: none; } }
        @media print {
          @page { size: ${width}mm ${height}mm; margin: 0; }
          html, body { margin: 0 !important; padding: 0 !important; height: auto !important; min-width: 0 !important; overflow: visible !important; color-scheme: light; }
          body > :not([data-si-invoice-print]) { display: none !important; }
          [data-si-invoice-print] img { display: block; width: ${width}mm; height: ${height}mm; break-inside: avoid; }
          [data-si-invoice-print] img + img { break-before: page; }
        }
      `
      const printUrls: string[] = []
      const cleanup = () => {
        area.remove()
        printUrls.forEach(releaseUrl)
        window.removeEventListener('afterprint', cleanup)
        if (disposePrint === cleanup) disposePrint = undefined
      }
      disposePrint = cleanup
      try {
        area.appendChild(style)
        document.body.appendChild(area)
        for (const sheet of sheets) {
          const blob = await sheetImage(sheet, options, 300, signal)
          signal.throwIfAborted()
          const url = holdUrl(blob)
          printUrls.push(url)
          const img = new Image()
          area.appendChild(img)
          img.src = url
          await img.decode()
          signal.throwIfAborted()
        }
        // 逐份重复整组页序。通过复用已解码的票面避免重复渲染。
        const images = [...area.querySelectorAll('img')]
        for (let copy = 1; copy < copies; copy++) {
          for (const img of images) area.appendChild(img.cloneNode())
        }
        window.addEventListener('afterprint', cleanup, { once: true })
        window.print()
      } catch (error) {
        cleanup()
        throw error
      }
    })
  }

  return {
    faces: readonly(faces), errors: readonly(errors), reading: readonly(reading),
    setSources, clear, preview, releaseUrl, exportPdf, savePdf, print,
  }
}

export type InvoicePrint = ReturnType<typeof useInvoicePrint>
