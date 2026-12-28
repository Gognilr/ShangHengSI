/**
 * 选文件时的纯本机类型识别与去向建议（绝不上传文件）。
 *
 * 规则：
 * - DWG / DXF -> 直接进入 CAD 看图与出图（仅本机）
 * - OFD / XML -> 直接进入发票打印（仅本机）
 * - PDF -> 提示用户明确选择“处理 PDF（内网临时处理）”或“打印发票（仅本机）”
 * - JPG / JPEG / PNG -> 可选“图片转 PDF”或“打印发票（仅本机）”
 */

export type ToolTarget = 'pdf' | 'cad' | 'invoice'

export interface FileClassification {
  kind: 'cad' | 'invoice_only' | 'pdf_choice' | 'image_choice' | 'mixed' | 'unsupported'
  acceptedFiles: File[]
  rejectedNames: string[]
  recommendedTarget: ToolTarget | null
  message: string
}

const CAD_EXTS = new Set(['dwg', 'dxf'])
const INVOICE_ONLY_EXTS = new Set(['ofd', 'xml'])
const PDF_EXTS = new Set(['pdf'])
const IMAGE_EXTS = new Set(['jpg', 'jpeg', 'png'])

export function getFileExtension(name: string): string {
  const idx = name.lastIndexOf('.')
  return idx >= 0 ? name.slice(idx + 1).toLowerCase() : ''
}

export function classifySelectedFiles(files: readonly File[]): FileClassification {
  if (!files.length) {
    return {
      kind: 'unsupported',
      acceptedFiles: [],
      rejectedNames: [],
      recommendedTarget: null,
      message: '请选择至少一个文件。',
    }
  }

  let hasCad = false
  let hasPdf = false
  let hasInvoiceOnly = false
  let hasImage = false
  const acceptedFiles: File[] = []
  const rejectedNames: string[] = []

  for (const file of files) {
    const ext = getFileExtension(file.name)
    if (CAD_EXTS.has(ext)) {
      hasCad = true
      acceptedFiles.push(file)
    } else if (PDF_EXTS.has(ext)) {
      hasPdf = true
      acceptedFiles.push(file)
    } else if (INVOICE_ONLY_EXTS.has(ext)) {
      hasInvoiceOnly = true
      acceptedFiles.push(file)
    } else if (IMAGE_EXTS.has(ext)) {
      hasImage = true
      acceptedFiles.push(file)
    } else {
      rejectedNames.push(file.name)
    }
  }

  if (!acceptedFiles.length) {
    return {
      kind: 'unsupported',
      acceptedFiles: [],
      rejectedNames,
      recommendedTarget: null,
      message: '暂不支持所选文件格式。支持 PDF、DWG/DXF、OFD、XML、JPG/JPEG 和 PNG。',
    }
  }

  if (hasCad && !hasPdf && !hasInvoiceOnly && !hasImage) {
    return {
      kind: 'cad',
      acceptedFiles,
      rejectedNames,
      recommendedTarget: 'cad',
      message: acceptedFiles.length > 1
        ? 'CAD 看图每次打开 1 张图纸，已自动选取首张图纸。'
        : '已识别为 CAD 图纸，将在浏览器本机打开。',
    }
  }

  if (hasInvoiceOnly && !hasCad) {
    return {
      kind: 'invoice_only',
      acceptedFiles,
      rejectedNames,
      recommendedTarget: 'invoice',
      message: '已识别为票据文件（OFD / XML），将在浏览器本机排版打印。',
    }
  }

  if (hasPdf && !hasCad && !hasInvoiceOnly && !hasImage) {
    return {
      kind: 'pdf_choice',
      acceptedFiles,
      rejectedNames,
      recommendedTarget: null,
      message: '已选择 PDF 文件（未上传）。请选择用于“处理 PDF”还是“打印发票”。',
    }
  }

  if (hasImage && !hasCad && !hasInvoiceOnly && !hasPdf) {
    return {
      kind: 'image_choice',
      acceptedFiles,
      rejectedNames,
      recommendedTarget: null,
      message: '已选择图片文件（未上传）。请选择用于“图片转 PDF”还是“打印发票”。',
    }
  }

  if (!hasCad && (hasPdf || hasImage || hasInvoiceOnly)) {
    return {
      kind: 'invoice_only',
      acceptedFiles,
      rejectedNames,
      recommendedTarget: 'invoice',
      message: '检测到多种票据格式（PDF / 图片 / OFD / XML），建议进入“发票打印 · 仅本机”。',
    }
  }

  return {
    kind: 'mixed',
    acceptedFiles,
    rejectedNames,
    recommendedTarget: null,
    message: '所选文件包含不同类型（含图纸与其他格式），请分别在对应工具入口打开。',
  }
}
