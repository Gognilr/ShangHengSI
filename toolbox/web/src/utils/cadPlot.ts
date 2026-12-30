/**
 * CAD 矢量 PDF 指定比例出图几何换算（无二次自动适配，严格按比例映射物理纸张毫米）。
 *
 * 配合 @mlightcad/pdf-renderer 的 computePageLayout（paper={widthMm,heightMm}, marginMm=0, fitBox）：
 * pdf-renderer 在显式 paper + marginMm=0 时内部使用 2% 边缘留白（usable = 0.96 * paperPt），
 * scale = min(usableWidthPt / boxW, usableHeightPt / boxH, insunitsPt)。
 * 通过按目标比例 R (1:R) 精确构造居中于图纸几何中心的 fitBox，可保证矢量 PDF 输出的
 * CTM scale 严格等于 (mmPerUnit / R) * (72 / 25.4) pt/unit。
 */

export interface CadBox2d {
  min: { x: number; y: number }
  max: { x: number; y: number }
}

interface PlotView {
  width: number
  height: number
  screenToWorld(p: CadBox2d['min']): CadBox2d['min']
  getDrawingExtents(): CadBox2d | undefined
  getSmartDrawingExtents(): Promise<CadBox2d | undefined>
}

// 引擎的智能范围会剔除零宽或零高的包围盒。小型线框图需把这些线也计入主体。
// 只在空白带超过总跨度的 1/3 且一侧至少有 80% 图元时排除孤立组。
function lineDrawingBounds(entities: Iterable<CadBox2d>): CadBox2d | undefined {
  let boxes: CadBox2d[] = []
  for (const b of entities) {
    // 复杂或超大图仍走引擎的分时空间索引，避免在主线程重建完整索引。
    if (boxes.length >= 4096 || ![b.min.x, b.min.y, b.max.x, b.max.y].every(Number.isFinite) ||
        b.min.x > b.max.x || b.min.y > b.max.y) return
    boxes.push(b)
  }
  if (!boxes.some(b => b.min.x === b.max.x || b.min.y === b.max.y)) return
  for (const axis of ['x', 'y'] as const) {
    boxes.sort((a, b) => a.min[axis] - b.min[axis])
    const span = Math.max(...boxes.map(b => b.max[axis])) - boxes[0].min[axis]
    let end = boxes[0].max[axis]
    for (let i = 1; i < boxes.length; i++) {
      if (boxes[i].min[axis] - end > span / 3) {
        if (i <= boxes.length / 5) boxes = boxes.slice(i)
        else if (i >= boxes.length * 4 / 5) boxes = boxes.slice(0, i)
        else {
          end = Math.max(end, boxes[i].max[axis])
          continue
        }
        break
      }
      end = Math.max(end, boxes[i].max[axis])
    }
  }
  return {
    min: { x: Math.min(...boxes.map(b => b.min.x)), y: Math.min(...boxes.map(b => b.min.y)) },
    max: { x: Math.max(...boxes.map(b => b.max.x)), y: Math.max(...boxes.map(b => b.max.y)) },
  }
}

export async function selectPlotWindow(
  view: PlotView, scope: 'extents' | 'smart' | 'display', entities: Iterable<CadBox2d> = [],
): Promise<CadBox2d> {
  let box: CadBox2d | undefined
  if (scope === 'display') {
    const tl = view.screenToWorld({ x: 0, y: 0 })
    const br = view.screenToWorld({ x: view.width, y: view.height })
    box = {
      min: { x: Math.min(tl.x, br.x), y: Math.min(tl.y, br.y) },
      max: { x: Math.max(tl.x, br.x), y: Math.max(tl.y, br.y) },
    }
  } else {
    box = scope === 'smart'
      ? lineDrawingBounds(entities) ?? await view.getSmartDrawingExtents() ?? view.getDrawingExtents()
      : view.getDrawingExtents()
  }
  if (!box || ![box.min.x, box.min.y, box.max.x, box.max.y].every(Number.isFinite) ||
      box.min.x > box.max.x || box.min.y > box.max.y) {
    throw new Error('无法读取所选范围，请检查图形或更换出图范围。')
  }
  return box
}

// 固定比例的 fitBox 只控制缩放和居中。显式裁切可防止选区外的图元落入 A4 余白。
// 仅包裹模型页的绘制指令，布局页仍由 CAD 引擎按原纸张和视口输出。
export async function clipModelWindow(bytes: Uint8Array, config: FixedScalePlotConfig, pageIndex: number) {
  const { PDFDocument, pushGraphicsState, rectangle, clip, endPath, popGraphicsState } = await import('pdf-lib')
  const pdf = await PDFDocument.load(bytes)
  const page = pdf.getPage(pageIndex)
  const { width, height } = page.getSize()
  const w = Math.min(width, Math.max(1, config.drawingWidthOnPaperMm * 72 / 25.4))
  const h = Math.min(height, Math.max(1, config.drawingHeightOnPaperMm * 72 / 25.4))
  const start = pdf.context.contentStream([
    pushGraphicsState(), rectangle((width - w) / 2, (height - h) / 2, w, h), clip(), endPath(),
  ])
  const end = pdf.context.contentStream([popGraphicsState()])
  page.node.normalize()
  if (!page.node.wrapContentStreams(pdf.context.register(start), pdf.context.register(end))) {
    throw new Error('无法按所选范围裁切图元，请检查图纸。')
  }
  return pdf.save()
}

export interface FixedScalePlotConfig {
  ratioDenominator: number
  mmPerUnit: number
  unitReliable: boolean
  paper: { widthMm: number; heightMm: number }
  fitBox: CadBox2d
  overflowsPaper: boolean
  drawingWidthOnPaperMm: number
  drawingHeightOnPaperMm: number
  warnings: string[]
}

const PDF_RENDERER_PADDING_FRACTION = 0.02
const USABLE_FRACTION = 1 - 2 * PDF_RENDERER_PADDING_FRACTION // 0.96
const A4_SHORT_MM = 210
const A4_LONG_MM = 297

/**
 * 解析比例字符串（如 "1:1"、"1:100"）返回分母 R（1 表示 1:1，100 表示 1:100）。
 */
export function parseScaleRatio(ratioStr: string): number {
  const m = String(ratioStr || '').trim().match(/^1\s*[:：]\s*(\d+(?:\.\d+)?)$/)
  if (!m) return 100
  const denom = Number(m[1])
  return Number.isFinite(denom) && denom >= 1 ? denom : 100
}

/**
 * 将 DXF/DWG $INSUNITS 枚举换算为“每图形单位对应毫米数”。
 */
export function getInsunitsMmPerUnit(insunits: number): { mmPerUnit: number; reliable: boolean; label: string } {
  switch (Math.trunc(insunits)) {
    case 1:
      return { mmPerUnit: 25.4, reliable: true, label: '英寸 (in)' }
    case 2:
      return { mmPerUnit: 304.8, reliable: true, label: '英尺 (ft)' }
    case 4:
      return { mmPerUnit: 1, reliable: true, label: '毫米 (mm)' }
    case 5:
      return { mmPerUnit: 10, reliable: true, label: '厘米 (cm)' }
    case 6:
      return { mmPerUnit: 1000, reliable: true, label: '米 (m)' }
    default:
      return { mmPerUnit: 1, reliable: false, label: '未指定（按 1 单位 = 1 mm 估算）' }
  }
}

/**
 * 计算指定比例出图所需的 A4 物理纸张尺寸与精确 fitBox，绝不二次缩放覆盖指定比例。
 */
export function computeFixedScalePlotConfig(
  extents: CadBox2d,
  insunits: number,
  ratioStr: string,
): FixedScalePlotConfig {
  const ratioDenominator = parseScaleRatio(ratioStr)
  const { mmPerUnit, reliable: unitReliable } = getInsunitsMmPerUnit(insunits)

  const extW = Math.max(0, extents.max.x - extents.min.x)
  const extH = Math.max(0, extents.max.y - extents.min.y)
  const cx = (extents.min.x + extents.max.x) / 2
  const cy = (extents.min.y + extents.max.y) / 2

  // 按图形宽高于 A4 横/纵向自然匹配，不强拉纸张比例
  const landscape = extW >= extH
  const paper = landscape
    ? { widthMm: A4_LONG_MM, heightMm: A4_SHORT_MM }
    : { widthMm: A4_SHORT_MM, heightMm: A4_LONG_MM }

  // 在 pdf-renderer 中：usableWidthPt = paper.widthMm * (72/25.4) * 0.96
  // 目标 scale = (mmPerUnit / R) * (72/25.4)
  // => boxW = usableWidthPt / scale = paper.widthMm * 0.96 * R / mmPerUnit
  const boxW = (paper.widthMm * USABLE_FRACTION * ratioDenominator) / mmPerUnit
  const boxH = (paper.heightMm * USABLE_FRACTION * ratioDenominator) / mmPerUnit

  const fitBox: CadBox2d = {
    min: { x: cx - boxW / 2, y: cy - boxH / 2 },
    max: { x: cx + boxW / 2, y: cy + boxH / 2 },
  }

  const drawingWidthOnPaperMm = (extW * mmPerUnit) / ratioDenominator
  const drawingHeightOnPaperMm = (extH * mmPerUnit) / ratioDenominator
  const usableW = paper.widthMm * USABLE_FRACTION
  const usableH = paper.heightMm * USABLE_FRACTION
  const overflowsPaper = drawingWidthOnPaperMm > usableW + 0.1 || drawingHeightOnPaperMm > usableH + 0.1

  const warnings: string[] = []
  if (!unitReliable) {
    warnings.push('图纸未声明物理单位（INSUNITS=0），当前按 1 图形单位 = 1 mm 估算，不承诺实物打印精度。')
  }
  if (overflowsPaper) {
    warnings.push(
      `按 1:${ratioDenominator} 换算后图形约 ${drawingWidthOnPaperMm.toFixed(1)}×${drawingHeightOnPaperMm.toFixed(1)} mm，超出 A4 可打印区（${usableW.toFixed(0)}×${usableH.toFixed(0)} mm），超出边缘将被裁切；如需完整显示请改用更小比例或“适合纸张”。`,
    )
  }

  return {
    ratioDenominator,
    mmPerUnit,
    unitReliable,
    paper,
    fitBox,
    overflowsPaper,
    drawingWidthOnPaperMm,
    drawingHeightOnPaperMm,
    warnings,
  }
}
