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
