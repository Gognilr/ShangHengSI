import { loadPrintFont, PRINT_FONT } from './fonts'
import { makeCanvas, type InvoiceFace, type RenderableFace } from './faces'

export interface PrintLayout {
  paperWidthMm: number
  paperHeightMm: number
  columns: number
  rows: number
  /** 纸张四边的留白，单位 mm。 */
  margins: { top: number; right: number; bottom: number; left: number }
  columnGapMm: number
  rowGapMm: number
  fit: 'shrink' | 'contain' | 'fill' | 'original' | 'custom'
  customScale?: number
  colorMode?: 'color' | 'grayscale' | 'bw'
  globalRotation?: 0 | 90 | 180 | 270 | 'auto'
  pageOrder?: 'normal' | 'reverse'
  autoRotate: boolean
  cutLines: boolean
  border: boolean
  numberTickets: boolean
  pageNumbers: boolean
  printDate: boolean
  footer: string
  watermark: string
}

export const defaultPrintLayout: PrintLayout = {
  paperWidthMm: 210, paperHeightMm: 297, columns: 1, rows: 2,
  margins: { top: 5, right: 5, bottom: 5, left: 5 },
  columnGapMm: 0, rowGapMm: 0, fit: 'contain', customScale: 1,
  colorMode: 'color', globalRotation: 0, pageOrder: 'normal', autoRotate: false,
  cutLines: false, border: false, numberTickets: false, pageNumbers: false,
  printDate: false, footer: '', watermark: '',
}

export interface PrintPlacement {
  sourceId: InvoiceFace['sourceId']
  page: InvoiceFace['page']
  copies?: number
  rotation?: 0 | 90 | 180 | 270
  scale?: number
  offsetXMm?: number
  offsetYMm?: number
}

export interface SheetSlot { x: number; y: number; width: number; height: number }
export interface PrintSheet<Placement extends PrintPlacement = PrintPlacement> {
  layout: PrintLayout
  slots: SheetSlot[]
  placements: Placement[]
  index: number
  total: number
}

const singleLine = (text: string) => text.replace(/\s+/g, ' ').trim()

/** 扣除四边留白、行列间距和独立页脚区域后分页。 */
export function arrangeInvoiceSheets<Placement extends PrintPlacement>(
  placements: readonly Placement[], layout: PrintLayout,
): PrintSheet<Placement>[] {
  const { columns, rows, paperWidthMm, paperHeightMm, margins, columnGapMm, rowGapMm } = layout
  const nonnegative = [...Object.values(margins), columnGapMm, rowGapMm]
  if (![columns, rows].every(n => Number.isInteger(n) && n >= 1 && n <= 20)
    || ![paperWidthMm, paperHeightMm].every(n => Number.isFinite(n) && n > 0 && n <= 1000)
    || !nonnegative.every(n => Number.isFinite(n) && n >= 0)) throw new Error('纸张或网格参数无效')
  const footerLines = Number(Boolean(singleLine(layout.footer))) + Number(layout.pageNumbers || layout.printDate)
  const footerHeight = footerLines ? 3 + footerLines * 5 : 0
  const contentWidth = paperWidthMm - margins.left - margins.right
  const width = (contentWidth - (columns - 1) * columnGapMm) / columns
  const height = (paperHeightMm - margins.top - margins.bottom - footerHeight - (rows - 1) * rowGapMm) / rows
  if (width <= 0 || height <= 0) throw new Error('纸张留边过大，请调整排版')
  const slots = Array.from({ length: rows * columns }, (_, i) => ({
    x: margins.left + i % columns * (width + columnGapMm),
    y: margins.top + Math.floor(i / columns) * (height + rowGapMm),
    width, height,
  }))
  const items = placements.flatMap(item => {
    const copies = item.copies ?? 1
    if (!Number.isInteger(copies) || copies < 1 || copies > 100) throw new Error('票面份数必须在 1 到 100 之间')
    if (!Number.isFinite(item.scale ?? 1) || (item.scale ?? 1) <= 0
      || !Number.isFinite(item.offsetXMm ?? 0) || !Number.isFinite(item.offsetYMm ?? 0)
      || ![0, 90, 180, 270].includes(item.rotation ?? 0)) throw new Error('票面缩放、偏移或旋转无效')
    return Array.from({ length: copies }, () => ({ ...item }))
  })
  const total = Math.ceil(items.length / slots.length)
  const sheets = Array.from({ length: total }, (_, index) => ({
    layout, slots, placements: items.slice(index * slots.length, (index + 1) * slots.length), index, total,
  }))
  return layout.pageOrder === 'reverse' ? sheets.reverse() : sheets
}

export function placementGeometry(
  face: Pick<InvoiceFace, 'widthMm' | 'heightMm'>, slot: SheetSlot, layout: PrintLayout, item: PrintPlacement,
) {
  let rotation = item.rotation ?? 0
  const globalRot = layout.globalRotation
  if (globalRot === 'auto' || (!globalRot && layout.autoRotate)) {
    if ((slot.width > slot.height) !== (face.widthMm > face.heightMm)) rotation = (rotation + 90) % 360
  } else if (typeof globalRot === 'number' && globalRot) {
    rotation = (rotation + globalRot) % 360
  }
  const sideways = rotation % 180 !== 0
  const ratios = [slot.width / (sideways ? face.heightMm : face.widthMm),
    slot.height / (sideways ? face.widthMm : face.heightMm)]
  const fit = layout.fit === 'original' ? 1
    : layout.fit === 'custom' ? Math.min(3, Math.max(0.1, layout.customScale ?? 1))
    : layout.fit === 'fill' ? Math.max(...ratios)
    : layout.fit === 'shrink' ? Math.min(1, ...ratios) : Math.min(...ratios)
  return { rotation, scale: fit * (item.scale ?? 1) }
}

function drawText(ctx: CanvasRenderingContext2D, text: string, x: number, y: number, maxWidth: number) {
  if (text) ctx.fillText(text, x, y, maxWidth)
}

export async function renderSheet(
  sheet: PrintSheet, getFace: (item: PrintPlacement) => RenderableFace,
  dpi: number, signal: AbortSignal,
): Promise<HTMLCanvasElement> {
  const { layout } = sheet
  const { paperWidthMm: width, paperHeightMm: height, margins } = layout
  const contentWidth = width - margins.left - margins.right
  const center = margins.left + contentWidth / 2
  const bottomEdge = height - margins.bottom
  const pixels = Math.min(dpi / 25.4, 4096 / Math.max(width, height))
  const footer = singleLine(layout.footer)
  const watermark = singleLine(layout.watermark)
  const pageLabel = layout.pageNumbers ? `第 ${sheet.index + 1} 页 / 共 ${sheet.total} 页` : ''
  const date = layout.printDate ? '打印日期 ' + new Intl.DateTimeFormat('sv-SE', {
    dateStyle: 'short', timeZone: 'Asia/Shanghai',
  }).format(new Date()) : ''
  await loadPrintFont([footer, watermark, pageLabel, date].join(''))
  signal.throwIfAborted()
  const { canvas, context: ctx } = makeCanvas(width * pixels, height * pixels)
  ctx.scale(canvas.width / width, canvas.height / height)
  try {
    for (const [i, item] of sheet.placements.entries()) {
      const slot = sheet.slots[i]
      const face = getFace(item)
      const { rotation, scale } = placementGeometry(face, slot, layout, item)
      const drawWidth = face.widthMm * scale
      const drawHeight = face.heightMm * scale
      const source = await face.draw(pixels * scale, signal)
      try {
        signal.throwIfAborted()
        ctx.save()
        ctx.beginPath()
        ctx.rect(slot.x, slot.y, slot.width, slot.height)
        ctx.clip()
        ctx.translate(slot.x + slot.width / 2 + (item.offsetXMm ?? 0), slot.y + slot.height / 2 + (item.offsetYMm ?? 0))
        ctx.rotate(rotation * Math.PI / 180)
        ctx.drawImage(source, -drawWidth / 2, -drawHeight / 2, drawWidth, drawHeight)
        if (layout.border) {
          ctx.lineWidth = .2
          ctx.strokeRect(-drawWidth / 2, -drawHeight / 2, drawWidth, drawHeight)
        }
        ctx.restore()
      } finally {
        source.width = source.height = 0
      }
      if (layout.numberTickets) {
        ctx.font = `3px ${PRINT_FONT}`
        ctx.textAlign = 'right'
        drawText(ctx, String(sheet.index * sheet.slots.length + i + 1), slot.x + slot.width - 2, slot.y + 4, slot.width)
      }
      if (watermark) {
        ctx.save()
        ctx.translate(slot.x + slot.width / 2, slot.y + slot.height / 2)
        ctx.rotate(-Math.PI / 6)
        ctx.globalAlpha = .24
        ctx.fillStyle = 'darkred'
        ctx.font = `600 ${Math.min(15, slot.height / 4)}px ${PRINT_FONT}`
        ctx.textAlign = 'center'
        ctx.textBaseline = 'middle'
        drawText(ctx, watermark, 0, 0, slot.width * .8)
        ctx.restore()
      }
    }
    if (layout.cutLines) {
      ctx.beginPath()
      ctx.setLineDash([1, 1])
      ctx.lineWidth = .15
      ctx.strokeStyle = 'gray'
      sheet.slots.forEach((slot, i) => {
        if (i >= layout.columns && i % layout.columns === 0) {
          const above = sheet.slots[i - layout.columns]
          const y = (slot.y + above.y + above.height) / 2
          ctx.moveTo(margins.left, y)
          ctx.lineTo(width - margins.right, y)
        }
        if (i > 0 && i < layout.columns) {
          const left = sheet.slots[i - 1]
          const x = (slot.x + left.x + left.width) / 2
          const bottom = sheet.slots.at(-1)!
          ctx.moveTo(x, margins.top)
          ctx.lineTo(x, bottom.y + bottom.height)
        }
      })
      ctx.stroke()
    }
    ctx.fillStyle = 'black'
    ctx.font = `3px ${PRINT_FONT}`
    ctx.textAlign = 'center'
    drawText(ctx, footer, center, bottomEdge - 3, contentWidth)
    const y = bottomEdge - (footer ? 8 : 3)
    if (pageLabel && date) {
      ctx.textAlign = 'left'
      drawText(ctx, pageLabel, margins.left, y, contentWidth / 2)
      ctx.textAlign = 'right'
      drawText(ctx, date, width - margins.right, y, contentWidth / 2)
    } else {
      drawText(ctx, pageLabel || date, center, y, contentWidth)
    }
    if (layout.colorMode === 'grayscale' || layout.colorMode === 'bw') {
      const imgData = ctx.getImageData(0, 0, canvas.width, canvas.height)
      const data = imgData.data
      const bw = layout.colorMode === 'bw'
      for (let idx = 0; idx < data.length; idx += 4) {
        let gray = 0.299 * data[idx] + 0.587 * data[idx + 1] + 0.114 * data[idx + 2]
        if (bw) gray = gray > 160 ? 255 : 0
        data[idx] = data[idx + 1] = data[idx + 2] = gray
      }
      ctx.putImageData(imgData, 0, 0)
    }
    return canvas
  } catch (error) {
    canvas.width = canvas.height = 0
    throw error
  }
}
