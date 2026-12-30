/**
 * PDF 预览与参数复算纯函数（与后端 TB2-01-R1 契约 1:1 对齐）。
 * 覆盖：页码范围复算、裁剪毫米到百分比换算、提取与重排页序解析与格式化、中文阶段映射。
 */

const MM_PER_PT = 25.4 / 72

/**
 * 解析页码范围字符串（如 "all"、"2-3"、"1,3-5"）为 1-based 升序去重页号集合。
 */
export function parsePageRangeSet(spec: string, totalPages: number): number[] {
  const total = Math.max(0, Math.floor(totalPages))
  if (total <= 0) return []
  const cleaned = (spec || '').trim().toLowerCase()
  if (!cleaned || cleaned === 'all') {
    return Array.from({ length: total }, (_, i) => i + 1)
  }
  const set = new Set<number>()
  for (const rawPart of cleaned.split(/[,，\s]+/)) {
    const part = rawPart.trim()
    if (!part) continue
    const rangeMatch = part.match(/^(\d+)\s*-\s*(\d+)$/)
    if (rangeMatch) {
      let a = Number(rangeMatch[1])
      let b = Number(rangeMatch[2])
      if (a > b) [a, b] = [b, a]
      for (let p = Math.max(1, a); p <= Math.min(total, b); p++) {
        set.add(p)
      }
      continue
    }
    const single = Number(part)
    if (Number.isInteger(single) && single >= 1 && single <= total) {
      set.add(single)
    }
  }
  return Array.from(set).sort((a, b) => a - b)
}

/**
 * 按后端 TB2-01-R1 契约计算当前页应印出的页码：
 * 选中页集合按升序映射 starting_number + idx（skip_first_page=true 剔除第 1 页），未入选页返回 null。
 */
export function computePrintedPageNumber(
  activePage: number,
  totalPages: number,
  startingNumber: number,
  pageRange: string,
  skipFirstPage: boolean,
): number | null {
  const total = Math.max(activePage, Math.floor(totalPages || 0))
  if (total <= 0 || activePage < 1 || activePage > total) return null
  let selected = parsePageRangeSet(pageRange, total)
  if (skipFirstPage) {
    selected = selected.filter(p => p !== 1)
  }
  const idx = selected.indexOf(activePage)
  if (idx < 0) return null
  const start = Math.max(1, Math.min(9999, Math.floor(Number(startingNumber) || 1)))
  return start + idx
}

export interface CropMarginsMm {
  top: number
  right: number
  bottom: number
  left: number
}

export interface CropOverlayResult {
  topPct: number
  rightPct: number
  bottomPct: number
  leftPct: number
  valid: boolean
  remainingWidthMm: number
  remainingHeightMm: number
  error: string | null
}

/**
 * 按当前可见页尺寸（pt，已含旋转）将四边毫米数换算为精确预览百分比并校验有效区域。
 */
export function computeCropOverlay(
  pageWidthPt: number,
  pageHeightPt: number,
  margins: CropMarginsMm,
): CropOverlayResult {
  const widthMm = Math.max(1, pageWidthPt * MM_PER_PT)
  const heightMm = Math.max(1, pageHeightPt * MM_PER_PT)
  const top = Number(margins.top) || 0
  const right = Number(margins.right) || 0
  const bottom = Number(margins.bottom) || 0
  const left = Number(margins.left) || 0

  if (top < 0 || right < 0 || bottom < 0 || left < 0) {
    return {
      topPct: 0,
      rightPct: 0,
      bottomPct: 0,
      leftPct: 0,
      valid: false,
      remainingWidthMm: widthMm,
      remainingHeightMm: heightMm,
      error: '裁剪边距不能为负数。',
    }
  }

  const remainingWidthMm = widthMm - left - right
  const remainingHeightMm = heightMm - top - bottom
  const minRemainingMm = 5
  const valid = remainingWidthMm >= minRemainingMm && remainingHeightMm >= minRemainingMm

  return {
    topPct: Math.min(95, Math.max(0, (top / heightMm) * 100)),
    rightPct: Math.min(95, Math.max(0, (right / widthMm) * 100)),
    bottomPct: Math.min(95, Math.max(0, (bottom / heightMm) * 100)),
    leftPct: Math.min(95, Math.max(0, (left / widthMm) * 100)),
    valid,
    remainingWidthMm: Math.max(0, Number(remainingWidthMm.toFixed(1))),
    remainingHeightMm: Math.max(0, Number(remainingHeightMm.toFixed(1))),
    error: valid
      ? null
      : `裁剪区域无效：当前页约 ${widthMm.toFixed(0)}×${heightMm.toFixed(0)} mm，裁剪后剩余有效尺寸需不少于 ${minRemainingMm} mm。`,
  }
}

/**
 * 解析手填提取/重排页序（保留用户手填顺序，支持 "3,1,2"、"1-3,5"、"all"）。
 */
export function parsePageOrderSpec(spec: string, totalPages: number): number[] {
  const total = Math.max(0, Math.floor(totalPages))
  if (total <= 0) return []
  const cleaned = (spec || '').trim().toLowerCase()
  if (!cleaned || cleaned === 'all') {
    return Array.from({ length: total }, (_, i) => i + 1)
  }
  const result: number[] = []
  for (const rawPart of cleaned.split(/[,，\s]+/)) {
    const part = rawPart.trim()
    if (!part) continue
    const rangeMatch = part.match(/^(\d+)\s*-\s*(\d+)$/)
    if (rangeMatch) {
      const a = Number(rangeMatch[1])
      const b = Number(rangeMatch[2])
      if (a <= b) {
        for (let p = Math.max(1, a); p <= Math.min(total, b); p++) result.push(p)
      } else {
        for (let p = Math.min(total, a); p >= Math.max(1, b); p--) result.push(p)
      }
      continue
    }
    const single = Number(part)
    if (Number.isInteger(single) && single >= 1 && single <= total) {
      result.push(single)
    }
  }
  return result
}

export function formatPageOrderSpec(order: readonly number[]): string {
  return order.join(',')
}

const STAGE_LABELS: Record<string, string> = {
  waiting: '正在排队等候处理位',
  queued: '正在排队等候处理位',
  upload_ready: '已取得处理位置，准备上传',
  uploading: '正在上传文件',
  processing: '服务器正在内存盘内处理，请稍候…',
  converting: '正在转换办公文档格式…',
  office_convert: '正在转换办公文档格式…',
  merging: '正在按顺序合并页面…',
  pdf_merge: '正在按顺序合并页面…',
  normalize_size: '正在统一纸张尺寸…',
  page_numbers: '正在添加页码…',
  ocr: '正在离线识别文字与版面…',
  recognizing: '正在离线识别文字与版面…',
  exporting: '正在生成输出文件…',
  packaging: '正在打包输出结果…',
  cancelling: '正在停止处理并确认清理临时文件…',
  cleaning: '正在确认清理临时文件…',
  ready: '处理已完成',
}

/**
 * 将服务端阶段码转为纯中文描述，绝不向用户裸露英文 stage 代码。
 */
export function formatJobStageLabel(stage?: string | null): string {
  if (!stage) return '服务器正在内存盘内处理，请稍候…'
  const key = stage.trim().toLowerCase()
  if (STAGE_LABELS[key]) return STAGE_LABELS[key]
  // 若服务端已返回中文描述则保留；否则兜底中文提示，绝不显示裸英文 code
  if (/[\u4e00-\u9fff]/.test(stage)) return stage
  return '服务器正在内存盘内处理，请稍候…'
}
