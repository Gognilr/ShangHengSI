/**
 * 选文件时的纯本机类型识别、适用工具匹配与冲突分组（绝不上传文件，不依据文件名猜测业务类型）。
 */
import { getToolById } from '../catalog/toolCatalog'

export type FileCategory = 'pdf' | 'image' | 'word' | 'excel' | 'ppt' | 'cad' | 'invoice_only' | 'unsupported'

export interface RejectedFileInfo {
  file: File
  name: string
  reason: string
}

export interface FileClassification {
  kind: 'cad_single' | 'cad_multi' | 'invoice_only' | 'matched' | 'conflict' | 'unsupported'
  acceptedFiles: File[]
  cadFiles: File[]
  invoiceOnlyFiles: File[]
  documentFiles: File[]
  rejectedFiles: RejectedFileInfo[]
  showInvoiceHint: boolean
  recommendedToolIds: string[]
  allToolIds: string[]
  conflictTitle: string
  conflictReason: string
}

const CAD_EXTS = new Set(['dwg', 'dxf'])
const INVOICE_ONLY_EXTS = new Set(['ofd', 'xml'])
const PDF_EXTS = new Set(['pdf'])
const IMAGE_EXTS = new Set(['jpg', 'jpeg', 'png'])
const WORD_EXTS = new Set(['doc', 'docx'])
const EXCEL_EXTS = new Set(['xls', 'xlsx'])
const PPT_EXTS = new Set(['ppt', 'pptx'])

const SINGLE_PDF_TOOLS = [
  'split', 'compress', 'num', 'toword', 'toxls', 'ocr', 'search', 'extract',
  'remove', 'rotate', 'layout', 'a4', 'crop', 'blank', 'watermark', 'images',
  'flat', 'meta', 'lock', 'unlock', 'raster', 'txt',
]

export function getFileExtension(name: string): string {
  const idx = name.lastIndexOf('.')
  return idx >= 0 ? name.slice(idx + 1).toLowerCase() : ''
}

export function getFileCategory(name: string): FileCategory {
  const ext = getFileExtension(name)
  if (PDF_EXTS.has(ext)) return 'pdf'
  if (IMAGE_EXTS.has(ext)) return 'image'
  if (WORD_EXTS.has(ext)) return 'word'
  if (EXCEL_EXTS.has(ext)) return 'excel'
  if (PPT_EXTS.has(ext)) return 'ppt'
  if (CAD_EXTS.has(ext)) return 'cad'
  if (INVOICE_ONLY_EXTS.has(ext)) return 'invoice_only'
  return 'unsupported'
}

export function getFileBadgeStyle(name: string): { label: string; color: string } {
  const ext = getFileExtension(name)
  if (ext === 'pdf') return { label: 'PDF', color: '#e25256' }
  if (ext === 'doc' || ext === 'docx') return { label: ext.toUpperCase(), color: '#3178ce' }
  if (ext === 'xls' || ext === 'xlsx') return { label: ext.toUpperCase(), color: '#108460' }
  if (ext === 'ppt' || ext === 'pptx') return { label: ext.toUpperCase(), color: '#d96932' }
  if (ext === 'jpg' || ext === 'jpeg' || ext === 'png') return { label: ext.toUpperCase(), color: '#96704a' }
  if (ext === 'dwg' || ext === 'dxf') return { label: ext.toUpperCase(), color: '#237cc1' }
  if (ext === 'ofd' || ext === 'xml') return { label: ext.toUpperCase(), color: '#b45a2d' }
  return { label: (ext || 'FILE').slice(0, 4).toUpperCase(), color: '#6b7c93' }
}

export function classifySelectedFiles(files: readonly File[]): FileClassification {
  const cadFiles: File[] = []
  const invoiceOnlyFiles: File[] = []
  const documentFiles: File[] = []
  const rejectedFiles: RejectedFileInfo[] = []
  const acceptedFiles: File[] = []

  const cats = new Set<FileCategory>()
  const exts = new Set<string>()

  for (const file of files) {
    const ext = getFileExtension(file.name)
    const cat = getFileCategory(file.name)
    if (cat === 'unsupported') {
      rejectedFiles.push({
        file,
        name: file.name,
        reason: `暂不支持 .${ext || '未知'} 格式，请移除后重试。`,
      })
      continue
    }
    cats.add(cat)
    exts.add(ext)
    acceptedFiles.push(file)
    if (cat === 'cad') cadFiles.push(file)
    else if (cat === 'invoice_only') invoiceOnlyFiles.push(file)
    else documentFiles.push(file)
  }

  if (!acceptedFiles.length) {
    return {
      kind: 'unsupported',
      acceptedFiles: [],
      cadFiles: [],
      invoiceOnlyFiles: [],
      documentFiles: [],
      rejectedFiles,
      showInvoiceHint: false,
      recommendedToolIds: [],
      allToolIds: [],
      conflictTitle: '所选文件格式暂不支持',
      conflictReason: '支持 PDF、Word/Excel/PPT、JPG/PNG、DWG/DXF 以及 OFD/XML 票据。',
    }
  }

  // 1. 含图纸：不能与任何其他文件一起送入内网批次
  if (cadFiles.length > 0 && (documentFiles.length > 0 || invoiceOnlyFiles.length > 0)) {
    return {
      kind: 'conflict',
      acceptedFiles,
      cadFiles,
      invoiceOnlyFiles,
      documentFiles,
      rejectedFiles,
      showInvoiceHint: false,
      recommendedToolIds: [],
      allToolIds: [],
      conflictTitle: '这些文件需要分开处理',
      conflictReason: '图纸只在本机打开，不会与文档或票据一起送入内网批次。请选择先处理哪一组，或移除不需要的文件。',
    }
  }

  if (cadFiles.length === 1) {
    return {
      kind: 'cad_single',
      acceptedFiles,
      cadFiles,
      invoiceOnlyFiles,
      documentFiles,
      rejectedFiles,
      showInvoiceHint: false,
      recommendedToolIds: [],
      allToolIds: [],
      conflictTitle: '',
      conflictReason: '',
    }
  }

  if (cadFiles.length > 1) {
    return {
      kind: 'cad_multi',
      acceptedFiles,
      cadFiles,
      invoiceOnlyFiles,
      documentFiles,
      rejectedFiles,
      showInvoiceHint: false,
      recommendedToolIds: [],
      allToolIds: [],
      conflictTitle: 'CAD 看图每次打开 1 张图纸',
      conflictReason: '请从下方已选图纸中选择要打开的一张，其余图纸保留在本机未上传。',
    }
  }

  // 2. 含票据专属格式（OFD / XML）
  const hasOffice = cats.has('word') || cats.has('excel') || cats.has('ppt')
  if (invoiceOnlyFiles.length > 0) {
    if (hasOffice) {
      return {
        kind: 'conflict',
        acceptedFiles,
        cadFiles,
        invoiceOnlyFiles,
        documentFiles,
        rejectedFiles,
        showInvoiceHint: false,
        recommendedToolIds: [],
        allToolIds: [],
        conflictTitle: '票据与办公文档需要分开处理',
        conflictReason: 'OFD / XML 票据仅在本机排版打印，不能与 Word / Excel / PPT 混入同一内网批次。',
      }
    }
    // 纯 OFD/XML，或 OFD/XML + PDF/图片 -> 仅本机发票打印
    return {
      kind: 'invoice_only',
      acceptedFiles,
      cadFiles,
      invoiceOnlyFiles,
      documentFiles,
      rejectedFiles,
      showInvoiceHint: true,
      recommendedToolIds: [],
      allToolIds: [],
      conflictTitle: '',
      conflictReason: '',
    }
  }

  // 3. 文档与图片组合匹配（绝不自动当票据）
  const onlyPdf = cats.size === 1 && cats.has('pdf')
  const onlyImage = cats.size === 1 && cats.has('image')
  const onlyOffice = !cats.has('pdf') && !cats.has('image') && hasOffice
  const pdfAndImageOnly = !hasOffice && cats.has('pdf') && cats.has('image')

  if (onlyPdf) {
    if (documentFiles.length === 1) {
      return {
        kind: 'matched',
        acceptedFiles,
        cadFiles,
        invoiceOnlyFiles,
        documentFiles,
        rejectedFiles,
        showInvoiceHint: true,
        recommendedToolIds: SINGLE_PDF_TOOLS.slice(0, 8),
        allToolIds: SINGLE_PDF_TOOLS,
        conflictTitle: '',
        conflictReason: '',
      }
    }
    const multiPdfTools = documentFiles.length === 2
      ? ['merge', 'extractall', 'overlay', 'mix']
      : ['merge', 'extractall', 'mix']
    return {
      kind: 'matched',
      acceptedFiles,
      cadFiles,
      invoiceOnlyFiles,
      documentFiles,
      rejectedFiles,
      showInvoiceHint: true,
      recommendedToolIds: multiPdfTools,
      allToolIds: multiPdfTools,
      conflictTitle: '',
      conflictReason: '',
    }
  }

  if (onlyImage) {
    const imgTools = documentFiles.length === 1
      ? ['photo', 'ocr', 'picword', 'picxls']
      : ['photo', 'mix']
    return {
      kind: 'matched',
      acceptedFiles,
      cadFiles,
      invoiceOnlyFiles,
      documentFiles,
      rejectedFiles,
      showInvoiceHint: true,
      recommendedToolIds: imgTools,
      allToolIds: imgTools,
      conflictTitle: '',
      conflictReason: '',
    }
  }

  if (pdfAndImageOnly) {
    return {
      kind: 'matched',
      acceptedFiles,
      cadFiles,
      invoiceOnlyFiles,
      documentFiles,
      rejectedFiles,
      showInvoiceHint: true,
      recommendedToolIds: ['mix'],
      allToolIds: ['mix'],
      conflictTitle: '',
      conflictReason: '',
    }
  }

  if (onlyOffice) {
    if (documentFiles.length === 1) {
      const ext = getFileExtension(documentFiles[0].name)
      const list: string[] = []
      if (ext === 'doc') list.push('word', 'oldword')
      else if (ext === 'docx') list.push('word')
      else if (ext === 'xls') list.push('excel', 'oldxls')
      else if (ext === 'xlsx') list.push('excel')
      else if (ext === 'ppt' || ext === 'pptx') list.push('ppt')
      return {
        kind: 'matched',
        acceptedFiles,
        cadFiles,
        invoiceOnlyFiles,
        documentFiles,
        rejectedFiles,
        showInvoiceHint: false,
        recommendedToolIds: list,
        allToolIds: list,
        conflictTitle: '',
        conflictReason: '',
      }
    }
    return {
      kind: 'matched',
      acceptedFiles,
      cadFiles,
      invoiceOnlyFiles,
      documentFiles,
      rejectedFiles,
      showInvoiceHint: false,
      recommendedToolIds: ['batch', 'mix'],
      allToolIds: ['batch', 'mix'],
      conflictTitle: '',
      conflictReason: '',
    }
  }

  // Office + PDF / 图片混合
  return {
    kind: 'matched',
    acceptedFiles,
    cadFiles,
    invoiceOnlyFiles,
    documentFiles,
    rejectedFiles,
    showInvoiceHint: false,
    recommendedToolIds: ['mix'],
    allToolIds: ['mix'],
    conflictTitle: '',
    conflictReason: '',
  }
}

/**
 * 核对一组文件与指定工具的兼容性，绝不擅自切换用户已选中的任务。
 */
export function getCompatibleFilesForTool(
  toolId: string,
  files: readonly File[],
): { compatible: File[]; incompatible: Array<{ file: File; reason: string }> } {
  const tool = getToolById(toolId)
  if (!tool) return { compatible: [], incompatible: files.map(file => ({ file, reason: '未知工具。' })) }
  const allowed = new Set(tool.acceptedExts.map(e => e.replace(/^\./, '').toLowerCase()))
  const compatible: File[] = []
  const incompatible: Array<{ file: File; reason: string }> = []
  for (const file of files) {
    const ext = getFileExtension(file.name)
    if (allowed.has(ext)) {
      compatible.push(file)
    } else {
      incompatible.push({
        file,
        reason: `“${tool.title}”不支持 .${ext || '未知'} 格式（仅支持 ${tool.acceptedExts.join(' / ').toUpperCase()}），已忽略未加入。`,
      })
    }
  }
  return { compatible, incompatible }
}
