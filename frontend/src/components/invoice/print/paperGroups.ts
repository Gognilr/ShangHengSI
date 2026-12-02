import type { InvoiceFace } from './faces'
import { arrangeInvoiceSheets, defaultPrintLayout, placementGeometry, type PrintLayout } from './layout'
import { faceKey } from './selection'

export const papers = {
  a4: { label: 'A4', width: 210, height: 297 },
  voucher: { label: '凭证纸', width: 240, height: 140 },
} as const

export type Paper = keyof typeof papers
export const paperOptions = Object.keys(papers) as Paper[]
export const paperSize = (paper: Paper) => `${papers[paper].width} × ${papers[paper].height} mm`

export function fullSheetLayout(paper: Paper): PrintLayout {
  return {
    ...defaultPrintLayout,
    paperWidthMm: papers[paper].width, paperHeightMm: papers[paper].height,
    rows: 1, columns: 1, margins: { top: 0, right: 0, bottom: 0, left: 0 }, fit: 'shrink',
  }
}

export function suggestedPaper(face: InvoiceFace): Paper | undefined {
  // 图片的毫米数是渲染用估算。对有固定版面的文件容许 1 mm 导出舍入误差。
  if (face.kind === 'image' || Math.abs(face.widthMm - 210) > 1) return
  if (Math.abs(face.heightMm - 297) <= 1) return 'a4'
  if (Math.abs(face.heightMm - 140) <= 1) return 'voucher'
}

export interface PaperGroup {
  paper: Paper
  layout: PrintLayout
  pages: { face: InvoiceFace; scale: number }[]
  count: number
  copies: number
  error: string
}

export function groupInvoicePages(
  selected: readonly InvoiceFace[], overrides: ReadonlyMap<string, Paper>, a4: PrintLayout,
  copies: Readonly<Record<Paper, number>>,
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
    const layout = paper === 'a4' ? { ...a4, margins: { ...a4.margins } } : fullSheetLayout(paper)
    try {
      const sheets = arrangeInvoiceSheets(faces, layout)
      const slots = sheets[0].slots
      const pages = faces.map((face, index) => ({
        face, scale: placementGeometry(face, slots[index % slots.length], layout, face).scale,
      }))
      return { paper, layout, pages, count: sheets.length, copies: copies[paper], error: '' }
    } catch (error) {
      return {
        paper, layout, pages: [], count: 0, copies: copies[paper],
        error: error instanceof Error ? error.message : '无法计算排版，请调整纸张设置',
      }
    }
  })
  return { groups, pending }
}
