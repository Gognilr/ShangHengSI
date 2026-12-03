import type { InvoiceFace } from './faces'
import { arrangeInvoiceSheets, defaultPrintLayout, type PrintLayout, type PrintSheet } from './layout'
import { faceKey } from './selection'

export const papers = {
  a4: { label: 'A4', width: 210, height: 297 },
  voucher: { label: '凭证纸', width: 240, height: 140 },
} as const

export type Paper = keyof typeof papers
export type PaperOrientation = 'auto' | 'portrait' | 'landscape'
export const paperOptions = Object.keys(papers) as Paper[]
export const formatPaperSize = (width: number, height: number) => `${width} × ${height} mm`
export const paperSize = (paper: Paper) => formatPaperSize(papers[paper].width, papers[paper].height)
export const isLandscape = (layout: PrintLayout) => layout.paperWidthMm > layout.paperHeightMm

export function fullSheetLayout(width: number, height: number): PrintLayout {
  return {
    ...defaultPrintLayout,
    paperWidthMm: width, paperHeightMm: height,
    rows: 1, columns: 1, margins: { top: 0, right: 0, bottom: 0, left: 0 }, fit: 'shrink',
  }
}

export function defaultVoucherLayout(): PrintLayout {
  return {
    ...fullSheetLayout(papers.voucher.width, papers.voucher.height),
    margins: { top: 3, right: 5, bottom: 3, left: 15 },
  }
}

export function suggestedPaper(face: InvoiceFace): Paper | undefined {
  // PDF 页的宽高已经包含原件旋转。图片的毫米数仅供预览估算。
  if (face.kind === 'image') return
  const { widthMm, heightMm } = face
  const matches = (width: number, height: number) =>
    Math.abs(widthMm - width) <= 1 && Math.abs(heightMm - height) <= 1
  if (matches(210, 297) || matches(297, 210)) return 'a4'
  if (matches(210, 140) || matches(215, 139) || matches(240, 140)) return 'voucher'
}

export interface PaperGroup {
  paper: Paper
  sheets: PrintSheet<InvoiceFace>[]
  copies: number
  error: string
}

export type PreviewPaper = Paper | 'pending'

interface InvoicePreviewPage {
  paper: PreviewPaper
  faces: readonly InvoiceFace[]
  sheet?: PrintSheet<InvoiceFace>
}

/** 从导入顺序定位每张排版纸页，其余票面仍可单独查看原页。 */
export function invoicePreviewPages(
  faces: readonly InvoiceFace[], groups: readonly PaperGroup[], overrides: ReadonlyMap<string, Paper>,
): InvoicePreviewPage[] {
  const byFace = new Map<string, InvoicePreviewPage>()
  for (const group of groups) {
    for (const sheet of group.sheets) {
      const page = { paper: group.paper, faces: sheet.placements, sheet }
      for (const face of page.faces) byFace.set(faceKey(face), page)
    }
  }
  const pages = faces.map<InvoicePreviewPage>(face => byFace.get(faceKey(face)) ?? {
    paper: overrides.get(faceKey(face)) ?? suggestedPaper(face) ?? 'pending',
    faces: [face],
  })
  return [...new Set(pages)]
}

export function groupInvoicePages(
  selected: readonly InvoiceFace[], overrides: ReadonlyMap<string, Paper>, a4: PrintLayout,
  orientation: PaperOrientation, voucher: PrintLayout, copies: Readonly<Record<Paper, number>>,
) {
  const pending: InvoiceFace[] = []
  const facesByPaper = new Map<Paper, InvoiceFace[]>()
  for (const face of selected) {
    const paper = overrides.get(faceKey(face)) ?? suggestedPaper(face)
    if (!paper) {
      pending.push(face)
      continue
    }
    const faces = facesByPaper.get(paper) ?? []
    faces.push(face)
    facesByPaper.set(paper, faces)
  }
  const groups = Array.from(facesByPaper, ([paper, faces]): PaperGroup => {
    try {
      const runs: { layout: PrintLayout; faces: InvoiceFace[] }[] = []
      for (const face of faces) {
        const landscape = paper === 'a4' && (orientation === 'landscape'
          || (orientation === 'auto' && face.widthMm > face.heightMm))
        const last = runs.at(-1)
        if (last && isLandscape(last.layout) === (paper === 'voucher' || landscape)) {
          last.faces.push(face)
          continue
        }
        const base = paper === 'voucher' ? voucher : a4
        const layout = { ...base, margins: { ...base.margins } }
        if (landscape) [layout.paperWidthMm, layout.paperHeightMm] = [papers.a4.height, papers.a4.width]
        runs.push({ layout, faces: [face] })
      }
      const sheets = runs.flatMap(run => arrangeInvoiceSheets(run.faces, run.layout))
      sheets.forEach((sheet, index) => {
        sheet.index = index
        sheet.total = sheets.length
      })
      return { paper, sheets, copies: copies[paper], error: '' }
    } catch (error) {
      return {
        paper, sheets: [], copies: copies[paper],
        error: error instanceof Error ? error.message : '无法计算排版，请调整纸张设置',
      }
    }
  })
  return { groups, pending }
}

/** 驱动每次只接收一种方向，保持纸页顺序并在换方向时另开窗口。 */
export function printRuns(group: PaperGroup): PaperGroup[] {
  const runs: PaperGroup[] = []
  for (const sheet of group.sheets) {
    const last = runs.at(-1)
    if (last && isLandscape(last.sheets[0].layout) === isLandscape(sheet.layout)) last.sheets.push(sheet)
    else runs.push({ ...group, sheets: [sheet] })
  }
  return runs
}
