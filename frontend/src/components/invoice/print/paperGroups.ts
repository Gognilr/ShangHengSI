import type { InvoiceFace } from './faces'
import { arrangeInvoiceSheets, defaultPrintLayout, type PrintLayout, type PrintPlacement, type PrintSheet } from './layout'
import { faceKey } from './selection'

export const presetPapers = {
  a4: { label: 'A4 纵向', width: 210, height: 297 },
  landscape: { label: 'A4 横向', width: 297, height: 210 },
  voucher210: { label: '凭证纸 (210×140)', width: 210, height: 140 },
  voucher: { label: '凭证纸 (240×140)', width: 240, height: 140 },
  a5: { label: 'A5 纵向', width: 148, height: 210 },
  b5: { label: 'B5 纵向', width: 176, height: 250 },
  letter: { label: 'Letter 纵向', width: 216, height: 279 },
  legal: { label: 'Legal 纵向', width: 216, height: 356 },
} as const

export const papers = {
  ...presetPapers,
  custom: { label: '自定义', width: 210, height: 297 },
} as const

export const outputs = presetPapers

export type PresetPaper = keyof typeof presetPapers
export type Paper = keyof typeof papers
export type Output = Paper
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

export function defaultVoucherLayout(width: number = papers.voucher.width, height: number = papers.voucher.height): PrintLayout {
  return {
    ...fullSheetLayout(width, height),
    margins: width >= 230
      ? { top: 3, right: 5, bottom: 3, left: 15 }
      : { top: 3, right: 3, bottom: 3, left: 3 },
  }
}

export function groupSettings(paper: Paper) {
  const { width, height } = papers[paper]
  return {
    output: paper as Output,
    copies: 1,
    cutLines: true,
    layout: paper === 'voucher' || paper === 'voucher210'
      ? defaultVoucherLayout(width, height)
      : fullSheetLayout(width, height),
  }
}

export function createAllGroupSettings(): Record<Paper, ReturnType<typeof groupSettings>> {
  const result = {} as Record<Paper, ReturnType<typeof groupSettings>>
  for (const paper of paperOptions) result[paper] = groupSettings(paper)
  return result
}

export function suggestedPaper(face: InvoiceFace): Paper | undefined {
  // PDF 页的宽高已经包含原件旋转。图片的毫米数仅供预览估算。
  if (face.kind === 'image') return
  const matches = (w: number, h: number) => Math.abs(face.widthMm - w) <= 1 && Math.abs(face.heightMm - h) <= 1
  if (matches(210, 297)) return 'a4'
  if (matches(297, 210)) return 'landscape'
  if (matches(210, 140) || matches(215, 139)) return 'voucher210'
  if (matches(240, 140)) return 'voucher'
  if (matches(148, 210)) return 'a5'
  if (matches(176, 250)) return 'b5'
  if (matches(216, 279)) return 'letter'
  if (matches(216, 356)) return 'legal'
}

/** 识别后默认落到第一个非空具体纸型分组，避免停在“全部”导致无法直接操作。 */
export function preferredPaperTab(counts: Record<PreviewPaper | 'all', number>): PreviewPaper | 'all' {
  for (const paper of paperOptions) {
    if (counts[paper] > 0) return paper
  }
  if (counts.pending > 0) return 'pending'
  return 'all'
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
