import type { InvoiceFace } from './faces'
import { arrangeInvoiceSheets, defaultPrintLayout, type PrintLayout, type PrintPlacement, type PrintSheet } from './layout'
import { faceKey } from './selection'

export const papers = {
  a4: { label: 'A4 纵向', width: 210, height: 297 },
  landscape: { label: 'A4 横向', width: 297, height: 210 },
  voucher: { label: '凭证纸', width: 240, height: 140 },
} as const
export const outputs = {
  ...papers,
  a5: { label: 'A5 纵向', width: 148, height: 210 },
  b5: { label: 'B5 纵向', width: 176, height: 250 },
  letter: { label: 'Letter 纵向', width: 216, height: 279 },
  legal: { label: 'Legal 纵向', width: 216, height: 356 },
}

export type Paper = keyof typeof papers
export type Output = keyof typeof outputs | 'custom'
export type PreviewPaper = Paper | 'pending'
export type Ticket = InvoiceFace & PrintPlacement
export const paperOptions = Object.keys(papers) as Paper[]
export const label = (paper: PreviewPaper) => paper === 'pending' ? '待确认' : papers[paper].label
export const formatPaperSize = (width: number, height: number) => `${width} × ${height} mm`

export function fullSheetLayout(width: number, height: number): PrintLayout {
  return {
    ...defaultPrintLayout, paperWidthMm: width, paperHeightMm: height,
    rows: 1, columns: 1, margins: { top: 0, right: 0, bottom: 0, left: 0 }, fit: 'shrink',
  }
}

export function defaultVoucherLayout(): PrintLayout {
  return {
    ...fullSheetLayout(papers.voucher.width, papers.voucher.height),
    margins: { top: 3, right: 5, bottom: 3, left: 15 },
  }
}

export function groupSettings(paper: Paper) {
  const { width, height } = papers[paper]
  return {
    output: paper as Output, copies: 1, cutLines: true,
    layout: paper === 'voucher' ? defaultVoucherLayout() : fullSheetLayout(width, height),
  }
}

export function suggestedPaper(face: InvoiceFace): Paper | undefined {
  // PDF 页的宽高已经包含原件旋转。图片的毫米数仅供预览估算。
  if (face.kind === 'image') return
  const matches = (w: number, h: number) => Math.abs(face.widthMm - w) <= 1 && Math.abs(face.heightMm - h) <= 1
  if (matches(210, 297)) return 'a4'
  if (matches(297, 210)) return 'landscape'
  if (matches(210, 140) || matches(215, 139) || matches(240, 140)) return 'voucher'
}

export interface PaperGroup {
  paper: Paper
  sheets: PrintSheet<Ticket>[]
  copies: number
  error: string
}

export interface PreviewPage {
  paper: PreviewPaper
  faces: Ticket[]
  sheet?: PrintSheet<Ticket>
}

/** 按首张票的导入位置插入纸页；同一张票可能独占多页，不能用票号覆盖前一页。 */
export function invoicePreviewPages(
  faces: readonly Ticket[], groups: readonly PaperGroup[], paperOf: (face: Ticket) => PreviewPaper,
): PreviewPage[] {
  const position = new Map(faces.map((f, i) => [faceKey(f), i]))
  const used = new Set<string>()
  const pages: PreviewPage[] = []
  for (const group of groups) {
    for (const sheet of group.sheets) {
      pages.push({ paper: group.paper, faces: sheet.placements, sheet })
      for (const face of sheet.placements) used.add(faceKey(face))
    }
  }
  for (const face of faces) {
    if (!used.has(faceKey(face))) pages.push({ paper: paperOf(face), faces: [face] })
  }
  return pages.sort((a, b) => position.get(faceKey(a.faces[0]))! - position.get(faceKey(b.faces[0]))!)
}

/** 源纸型决定分组。即便两组选了相同的输出尺寸，也不能合并打印或共用设置。 */
export function groupInvoicePages(
  selected: readonly Ticket[], paperOf: (face: Ticket) => PreviewPaper,
  settings: Record<Paper, ReturnType<typeof groupSettings>>,
) {
  const groups: PaperGroup[] = []
  for (const paper of paperOptions) {
    const faces = selected.filter(face => paperOf(face) === paper)
    if (!faces.length) continue
    const { layout, copies, cutLines, output } = settings[paper]
    try {
      const snapshot = { ...layout, margins: { ...layout.margins }, cutLines: cutLines && layout.rows * layout.columns > 1 }
      if (output === 'custom' && !(layout.paperWidthMm >= 10 && layout.paperHeightMm >= 10)) {
        throw new Error('自定义纸张宽高须在 10 到 1000 毫米之间')
      }
      const sheets = arrangeInvoiceSheets(faces, snapshot)
      groups.push({ paper, sheets, copies, error: '' })
    } catch (e) {
      groups.push({ paper, sheets: [], copies, error: e instanceof Error ? e.message : '请调整纸张设置' })
    }
  }
  return groups
}
