<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import type { PDFDocumentProxy } from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import ToolboxIcon from '../components/ToolboxIcon.vue'
import {
  buildLocalOutputFilename,
  cancelJob,
  createJob,
  downloadJobResult,
  formatBytes,
  formatMinutesText,
  getJob,
  ToolboxApiError,
  uploadJobInput,
  type OperationCode,
  type ToolboxJob,
} from '../api/toolbox'
import { useToolboxState } from '../composables/useToolboxState'
import { TOOL_CATALOG } from '../catalog/toolCatalog'
import { saveBlob } from '../shims/save'
import { getCompatibleFilesForTool, getFileBadgeStyle, getFileExtension } from '../utils/fileRouting'
import {
  computeCropOverlay,
  computePrintedPageNumber,
  formatJobStageLabel,
  formatPageOrderSpec,
  parsePageOrderSpec,
} from '../utils/pdfPreviewMath'

interface WorkFileItem {
  id: string
  file: File
  ext: string
  pageCount: number | null
  previewUrl?: string
}

interface BlankCandidate {
  page: number
  score: number
  isLikelyBlank: boolean
  checked: boolean
  thumbUrl: string
}

const {
  capabilities,
  selectedFiles,
  state,
  getToolAvailability,
  setSelectedFiles,
  setUnfinishedJob,
  goHome,
  goBackFromWork,
  loadCapabilities,
} = useToolboxState()

const tool = computed(() => TOOL_CATALOG[state.activeToolId] ?? TOOL_CATALOG.merge)

const backLabel = computed(() => {
  if (state.returnOrigin === 'match') return '适用工具'
  if (state.returnOrigin === 'all') return '全部工具'
  return '首页'
})

const fileInputRef = ref<HTMLInputElement>()
const replaceIndex = ref<number | null>(null)
const dragOver = ref(false)
const draggingRow = ref<number | null>(null)

const workFiles = ref<WorkFileItem[]>([])
const incompatibleNotices = ref<string[]>([])
let fileSeq = 0

// 单文件本机预览状态
const previewCanvas = ref<HTMLCanvasElement>()
const previewLoading = ref(false)
const previewError = ref('')
const activePage = ref(1)
const pageCount = ref(0)
const activePageSizePt = ref<{ width: number; height: number }>({ width: 595.28, height: 841.89 })
const blankCandidates = ref<BlankCandidate[]>([])
const blankScanning = ref(false)
const blankScanProgress = ref<{ done: number; total: number }>({ done: 0, total: 0 })
const zoomModalPage = ref<number | null>(null)
const zoomModalUrl = ref('')
const extractOrder = ref<number[]>([])

let activePdfDoc: PDFDocumentProxy | null = null
let activePdfTask: { destroy(): Promise<void> } | null = null
let previewSeq = 0

// 水印图片（仅本机内存）
const watermarkImageFile = shallowRef<File | null>(null)
const watermarkImageInputRef = ref<HTMLInputElement>()

// 全部 35 项工具的统一参数状态
const params = reactive({
  // merge / mix
  merge_page_size: 'keep' as 'keep' | 'a4',
  merge_orientation: 'auto' as 'auto' | 'portrait' | 'landscape',
  mix_page_size: 'a4' as 'a4' | 'keep',
  mix_orientation: 'auto' as 'auto' | 'portrait' | 'landscape',
  mix_add_page_numbers: false,
  // split
  split_mode: 'per_1' as 'per_1' | 'per_2' | 'custom_count' | 'split_points',
  split_pages_per_file: 2,
  split_points: '1',
  // extract / remove
  extract_preset: '1' as '1' | 'reverse' | 'all' | 'custom',
  extract_pages: '1',
  remove_preset: 'first' as 'first' | 'last' | 'custom',
  remove_pages: '1',
  // rotate
  angle: 90 as 90 | -90 | 180,
  // compress
  optimize_level: 2 as 1 | 2 | 4,
  // page_numbers
  pn_position: 'bottom_center' as 'bottom_center' | 'bottom_right' | 'bottom_left',
  pn_start: 1,
  pn_skip_first: false,
  pn_range: 'all',
  pn_font_size: 12,
  pn_margin: 'medium' as 'small' | 'medium' | 'large',
  // n_up
  pages_per_sheet: 2 as 2 | 4,
  n_up_border: false,
  // normalize_size
  a4_orientation: 'auto' as 'auto' | 'portrait' | 'landscape',
  // crop
  crop_margin_mm: 10,
  crop_use_four: false,
  crop_top_mm: 10,
  crop_right_mm: 10,
  crop_bottom_mm: 10,
  crop_left_mm: 10,
  // watermark
  watermark_type: 'text' as 'text' | 'image',
  watermark_text: '内部资料',
  watermark_font_size: 28,
  watermark_rotation: 45,
  watermark_opacity: 0.35,
  watermark_color: '#666666',
  // extract_images / pdf_to_img
  image_format: 'png' as 'png' | 'jpg',
  raster_format: 'png' as 'png' | 'jpeg',
  raster_dpi: 150,
  allow_duplicates: false,
  // overlay
  overlay_position: 'background' as 'background' | 'foreground',
  overlay_repeat: 'repeat' as 'repeat' | 'match',
  // flatten
  flatten_scope: 'forms' as 'forms' | 'all',
  // metadata
  meta_mode: 'clear' as 'clear' | 'edit',
  meta_title: '',
  meta_author: '',
  meta_subject: '',
  meta_keywords: '',
  meta_creator: '',
  // add_password
  can_print: true,
  can_copy: false,
  can_modify: false,
  // office
  word_range_mode: 'all' as 'all' | 'custom',
  word_page_numbers: '1',
  excel_fit_width: false,
  ppt_range_mode: 'all' as 'all' | 'custom',
  ppt_page_numbers: '1',
  // img_to_pdf
  fit_option: 'maintainAspectRatio' as 'maintainAspectRatio' | 'fitDocumentToImage' | 'fillPage',
  // ocr / recognition
  ocr_layout: 'paragraph' as 'paragraph' | 'line',
  docx_content_mode: 'text_and_tables' as 'text_and_tables' | 'text_only',
  xlsx_sheet_mode: 'by_table' as 'by_table' | 'by_page',
  text_batch_ocr: true,
  pdf_text_mode: 'all' as 'all' | 'custom',
  pdf_text_range: '1',
})

// 敏感口令仅驻留内存，提交或取消后立即置空
const password = ref('')
const ownerPassword = ref('')

// 任务生命周期状态
type UiPhase =
  | 'edit'
  | 'waiting'
  | 'uploading'
  | 'processing'
  | 'cancelling'
  | 'ready'
  | 'downloaded'
  | 'expired'
  | 'cancelled'
  | 'failed'
const uiPhase = ref<UiPhase>('edit')
const currentJob = ref<ToolboxJob | null>(null)
const jobToken = ref('')
const submitting = ref(false)
const downloading = ref(false)
const deleting = ref(false)
const verifyingStatus = ref(false)
const errorMessage = ref('')
const deleteError = ref('')
const pendingCancelTargetPhase = ref<'cancelled' | 'edit'>('cancelled')
const lastOutputFilename = ref('')
const nowTick = ref(Date.now())

let pollTimer: ReturnType<typeof setTimeout> | undefined
let countdownTimer: ReturnType<typeof setInterval> | undefined
let activeAbort: AbortController | null = null
let pollGeneration = 0

const rawFiles = computed(() => workFiles.value.map(i => i.file))
const availability = computed(() => getToolAvailability(tool.value.id, rawFiles.value))
const pdfLimits = computed(() => capabilities.value.limits.pdf)
const ocrLimits = computed(() => capabilities.value.limits.ocr ?? { max_pages: 30, max_batch_files: 20 })
const ttlMinutesText = computed(() => formatMinutesText(pdfLimits.value.result_ttl_seconds))

const activeSingleFile = computed(() => workFiles.value[0] ?? null)

const resultSecondsLeft = computed(() => {
  const exp = currentJob.value?.result_expires_at
  if (!exp || uiPhase.value !== 'ready') return 0
  return Math.max(0, Math.floor((Date.parse(exp) - nowTick.value) / 1000))
})

const formattedCountdown = computed(() => {
  const sec = resultSecondsLeft.value
  const m = Math.floor(sec / 60)
  const s = sec % 60
  return `${m}:${String(s).padStart(2, '0')}`
})

watch(resultSecondsLeft, left => {
  if (uiPhase.value === 'ready' && left <= 0 && currentJob.value?.result_expires_at) {
    uiPhase.value = 'expired'
    setUnfinishedJob(false)
  }
})

const computedOutputFilename = computed(() => {
  const t = tool.value
  let ext = t.outputExt
  if (t.id === 'raster' && pageCount.value === 1) {
    ext = params.raster_format === 'jpeg' ? '.jpg' : '.png'
  }
  const multiLabel =
    t.id === 'merge' || t.id === 'mix' || t.id === 'photo'
      ? '合并文件'
      : t.id === 'overlay'
        ? '套用底板'
        : t.title
  return buildLocalOutputFilename(t.title, rawFiles.value, ext, multiLabel)
})

const outputSummaryBadge = computed(() => {
  const t = tool.value
  if (t.id === 'merge') {
    const known = workFiles.value.every(f => f.pageCount !== null)
    if (known && workFiles.value.length > 0) {
      const total = workFiles.value.reduce((s, f) => s + (f.pageCount || 0), 0)
      return `${total} 页 PDF`
    }
    return '1 份 PDF'
  }
  return t.outputLabel
})

const downloadButtonLabel = computed(() => {
  const ext = (currentJob.value?.result?.output_extension || tool.value.outputExt).toLowerCase()
  if (ext === '.pdf') return '下载 PDF'
  if (ext === '.zip') return '下载 ZIP'
  if (ext === '.docx') return '下载 Word'
  if (ext === '.xlsx') return '下载 Excel'
  if (ext === '.txt') return '下载文本'
  return '下载结果'
})

// 添加页码的本机实时预览数字（严格按后端 TB2-01-R1 契约复算：范围 + 跳过封面 + 起始页码）
const displayedPageNumber = computed(() => {
  if (tool.value.id !== 'num') return null
  return computePrintedPageNumber(
    activePage.value,
    pageCount.value,
    params.pn_start,
    params.pn_range,
    params.pn_skip_first,
  )
})

// 裁剪页面按当前可见页尺寸（含旋转）精确换算毫米到百分比并校验有效区域
const cropOverlay = computed(() => {
  const margins = params.crop_use_four
    ? {
        top: params.crop_top_mm,
        right: params.crop_right_mm,
        bottom: params.crop_bottom_mm,
        left: params.crop_left_mm,
      }
    : {
        top: params.crop_margin_mm,
        right: params.crop_margin_mm,
        bottom: params.crop_margin_mm,
        left: params.crop_margin_mm,
      }
  return computeCropOverlay(activePageSizePt.value.width, activePageSizePt.value.height, margins)
})

const stageLabelText = computed(() => formatJobStageLabel(currentJob.value?.stage))

const selectedBlankPages = computed(() => blankCandidates.value.filter(c => c.checked).map(c => c.page))

const explainText = computed(() => {
  switch (tool.value.id) {
    case 'merge': return '按文件顺序合成一份 PDF。'
    case 'split': return '分好的 PDF 会打包下载。'
    case 'compress': return '完成后显示压缩前后的大小。'
    case 'layout': return '按原页序从左到右排列。'
    case 'a4': return '保留完整内容，居中留白。'
    case 'crop': return '裁剪只改变可见范围，不能用来遮盖敏感内容。'
    case 'blank': return '请先确认浅色字迹和印章，不会由后台擅自删页。'
    case 'overlay': return '第一个文件是正文，第二个文件是底板。'
    case 'flat': return '处理后表单可能无法再编辑。扁平化不提供防篡改保证。'
    case 'meta': return '不会删除正文中的个人信息，未覆盖的 XMP 与附件保持原状。'
    case 'lock': return '口令仅用于本次加密，提交后立即从内存清除。'
    case 'unlock': return '请输入本人已知的打开口令，提交后立即从内存清除。'
    case 'word': return '建议核对中文字体和分页。'
    case 'excel': return '打印前请核对分页和列宽。'
    case 'ppt': return '每张可见幻灯片生成一页，默认不输出备注与隐藏页。'
    case 'batch': return '每份文档独立导出，按原顺序编号打包，不合并。'
    case 'mix': return '可混合使用 Word、Excel、PPT、图片和 PDF。'
    case 'ocr': return `已有文字直接提取，扫描部分在内网识别（单次上限 ${ocrLimits.value.max_pages} 页）。`
    case 'search': return `保留原页面外观，叠加可检索的中文文字层（单次上限 ${ocrLimits.value.max_pages} 页）。`
    case 'toword': return '扫描页自动识别，复杂版式可能变化，输出可编辑段落与表格。'
    case 'toxls': return '仅提取识别到的表格。请核对合并单元格、编号和金额。'
    case 'picword': return '请核对印章附近的文字，输出可编辑 DOCX。'
    case 'picxls': return '金额和编号请按原件核对。'
    case 'extractall': return '多个文本文件按顺序编号并打包下载。'
    case 'txt': return '仅提取原有文字层，扫描件请选“扫描件转文字”。'
    default: return ''
  }
})

function stopPoll() {
  if (pollTimer) {
    clearTimeout(pollTimer)
    pollTimer = undefined
  }
}

async function releasePdfDoc() {
  activePdfDoc = null
  if (activePdfTask) {
    const t = activePdfTask
    activePdfTask = null
    try {
      await t.destroy()
    } catch {
      /* ignore */
    }
  }
  pageCount.value = 0
  blankCandidates.value = []
}

function revokeWorkFiles(items: WorkFileItem[]) {
  for (const item of items) {
    if (item.previewUrl) URL.revokeObjectURL(item.previewUrl)
  }
}

async function probePdfPageCount(file: File): Promise<number | null> {
  if (getFileExtension(file.name) !== 'pdf') return null
  try {
    const [pdfjs, data] = await Promise.all([import('pdfjs-dist'), file.arrayBuffer()])
    const assetRoot = new URL(`${import.meta.env.BASE_URL}invoice-print/`, window.location.origin).href
    pdfjs.GlobalWorkerOptions.workerSrc = workerUrl
    const task = pdfjs.getDocument({
      data,
      cMapUrl: `${assetRoot}cmaps/`,
      cMapPacked: true,
      standardFontDataUrl: `${assetRoot}standard_fonts/`,
      wasmUrl: `${assetRoot}wasm/`,
      iccUrl: `${assetRoot}iccs/`,
      enableXfa: false,
      verbosity: pdfjs.VerbosityLevel.ERRORS,
    })
    const doc = await task.promise
    const pages = doc.numPages
    await task.destroy()
    return pages
  } catch {
    return null
  }
}

function syncFromGlobalFiles() {
  revokeWorkFiles(workFiles.value)
  workFiles.value = []
  incompatibleNotices.value = []
  if (!selectedFiles.value.length) return
  addIncomingFiles([...selectedFiles.value], true)
}

function addIncomingFiles(incoming: File[], isInitial = false) {
  errorMessage.value = ''
  const { compatible, incompatible } = getCompatibleFilesForTool(tool.value.id, incoming)
  incompatibleNotices.value = incompatible.map(x => x.reason)
  if (!compatible.length) return

  const maxSingle = pdfLimits.value.max_single_file_bytes
  const valid: File[] = []
  for (const f of compatible) {
    if (f.size > maxSingle) {
      incompatibleNotices.value.push(`“${f.name}”超过单件上限 ${formatBytes(maxSingle)}，已忽略。`)
      continue
    }
    valid.push(f)
  }
  if (!valid.length) return

  const makeItem = (file: File): WorkFileItem => {
    const ext = getFileExtension(file.name)
    const isImg = ext === 'jpg' || ext === 'jpeg' || ext === 'png'
    return {
      id: `wf-${++fileSeq}`,
      file,
      ext,
      pageCount: isImg ? 1 : null,
      previewUrl: isImg ? URL.createObjectURL(file) : undefined,
    }
  }

  if (tool.value.inputMode === 'single') {
    revokeWorkFiles(workFiles.value)
    const item = makeItem(valid[0])
    workFiles.value = [item]
    if (!isInitial) setSelectedFiles([valid[0]])
  } else if (tool.value.inputMode === 'pair') {
    if (replaceIndex.value !== null && replaceIndex.value < 2) {
      const idx = replaceIndex.value
      replaceIndex.value = null
      const next = [...workFiles.value]
      if (next[idx]?.previewUrl) URL.revokeObjectURL(next[idx].previewUrl!)
      next[idx] = makeItem(valid[0])
      workFiles.value = next.slice(0, 2)
    } else {
      const next = [...workFiles.value, ...valid.map(makeItem)].slice(0, 2)
      workFiles.value = next
    }
    if (!isInitial) setSelectedFiles(workFiles.value.map(x => x.file))
  } else {
    const maxCount = Math.min(tool.value.maxFiles, pdfLimits.value.max_batch_files)
    const remaining = Math.max(0, maxCount - workFiles.value.length)
    const items = valid.slice(0, remaining).map(makeItem)
    if (valid.length > remaining) {
      incompatibleNotices.value.push(`此操作最多支持 ${maxCount} 个文件，超出部分未加入。`)
    }
    workFiles.value = [...workFiles.value, ...items]
    if (!isInitial) setSelectedFiles(workFiles.value.map(x => x.file))
    // 异步探测多文件中 PDF 的页数（仅本机）
    for (const item of items) {
      if (item.ext === 'pdf') {
        void probePdfPageCount(item.file).then(n => {
          item.pageCount = n
        })
      }
    }
  }
}

function triggerFilePick(slotIndex: number | null = null) {
  replaceIndex.value = slotIndex
  fileInputRef.value?.click()
}

function onFileInputChange(event: Event) {
  const input = event.target as HTMLInputElement
  const picked = input.files ? Array.from(input.files) : []
  input.value = ''
  if (picked.length) addIncomingFiles(picked)
}

function onDropFiles(event: DragEvent) {
  dragOver.value = false
  const dropped = event.dataTransfer?.files ? Array.from(event.dataTransfer.files) : []
  if (dropped.length) addIncomingFiles(dropped)
}

function moveRow(index: number, delta: -1 | 1) {
  const target = index + delta
  if (target < 0 || target >= workFiles.value.length) return
  const next = [...workFiles.value]
  const [moved] = next.splice(index, 1)
  next.splice(target, 0, moved)
  workFiles.value = next
  setSelectedFiles(next.map(x => x.file))
}

function removeRow(index: number) {
  const next = [...workFiles.value]
  const [removed] = next.splice(index, 1)
  if (removed?.previewUrl) URL.revokeObjectURL(removed.previewUrl)
  workFiles.value = next
  setSelectedFiles(next.map(x => x.file))
}

function swapOverlayFiles() {
  if (workFiles.value.length < 2) return
  workFiles.value = [workFiles.value[1], workFiles.value[0]]
  setSelectedFiles(workFiles.value.map(x => x.file))
}

function onRowDragStart(index: number) {
  draggingRow.value = index
}

function onRowDrop(targetIndex: number) {
  const from = draggingRow.value
  draggingRow.value = null
  if (from === null || from === targetIndex) return
  const next = [...workFiles.value]
  const [moved] = next.splice(from, 1)
  next.splice(targetIndex, 0, moved)
  workFiles.value = next
  setSelectedFiles(next.map(x => x.file))
}

async function loadSinglePreview() {
  const seq = ++previewSeq
  previewError.value = ''
  await releasePdfDoc()
  const item = activeSingleFile.value
  if (!item || tool.value.inputMode !== 'single' || item.ext !== 'pdf') return

  previewLoading.value = true
  try {
    const [pdfjs, data] = await Promise.all([import('pdfjs-dist'), item.file.arrayBuffer()])
    if (seq !== previewSeq) return
    const assetRoot = new URL(`${import.meta.env.BASE_URL}invoice-print/`, window.location.origin).href
    pdfjs.GlobalWorkerOptions.workerSrc = workerUrl
    const task = pdfjs.getDocument({
      data,
      cMapUrl: `${assetRoot}cmaps/`,
      cMapPacked: true,
      standardFontDataUrl: `${assetRoot}standard_fonts/`,
      wasmUrl: `${assetRoot}wasm/`,
      iccUrl: `${assetRoot}iccs/`,
      enableXfa: false,
      verbosity: pdfjs.VerbosityLevel.ERRORS,
    })
    const doc = await task.promise
    if (seq !== previewSeq) {
      await task.destroy()
      return
    }
    activePdfTask = task
    activePdfDoc = doc
    pageCount.value = doc.numPages
    item.pageCount = doc.numPages
    activePage.value = 1
    initExtractOrder(doc.numPages)
    await renderSinglePage(1, seq)
    if (tool.value.id === 'blank') {
      void scanBlankCandidates(doc, seq)
    }
  } catch (err) {
    if (seq !== previewSeq) return
    const msg = err instanceof Error ? err.message.toLowerCase() : ''
    if (msg.includes('password')) {
      previewError.value = '该 PDF 已加密，本机暂不预览内容；如需解密请在右侧输入本人已知打开口令。'
    } else {
      previewError.value = '本机预览读取失败，请确认文件为有效 PDF。'
    }
  } finally {
    if (seq === previewSeq) previewLoading.value = false
  }
}

async function renderSinglePage(pageNo: number, seq = previewSeq) {
  if (!activePdfDoc || !previewCanvas.value) return
  try {
    const page = await activePdfDoc.getPage(pageNo)
    if (seq !== previewSeq) return
    const baseVp = page.getViewport({ scale: 1 })
    activePageSizePt.value = { width: baseVp.width, height: baseVp.height }
    const scale = Math.min(1.6, Math.max(0.6, 480 / Math.max(baseVp.width, 1)))
    const viewport = page.getViewport({ scale })
    const canvas = previewCanvas.value
    canvas.width = Math.ceil(viewport.width)
    canvas.height = Math.ceil(viewport.height)
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    ctx.fillStyle = '#FFFFFF'
    ctx.fillRect(0, 0, canvas.width, canvas.height)
    await page.render({ canvas, viewport }).promise
  } catch {
    /* ignore */
  }
}

/** 提取与重排：初始化与双向同步可视页序列表 */
function initExtractOrder(total: number) {
  const n = Math.max(0, Math.floor(total))
  if (n <= 0) {
    extractOrder.value = []
    return
  }
  if (params.extract_preset === '1') {
    extractOrder.value = [1]
  } else if (params.extract_preset === 'reverse') {
    extractOrder.value = Array.from({ length: n }, (_, i) => n - i)
  } else if (params.extract_preset === 'custom') {
    const parsed = parsePageOrderSpec(params.extract_pages, n)
    extractOrder.value = parsed.length ? parsed : Array.from({ length: n }, (_, i) => i + 1)
  } else {
    extractOrder.value = Array.from({ length: n }, (_, i) => i + 1)
  }
}

function syncExtractOrderToInput(nextOrder: number[]) {
  extractOrder.value = nextOrder
  params.extract_preset = 'custom'
  params.extract_pages = formatPageOrderSpec(nextOrder)
}

function moveExtractPage(index: number, delta: -1 | 1) {
  const target = index + delta
  if (target < 0 || target >= extractOrder.value.length) return
  const next = [...extractOrder.value]
  const [moved] = next.splice(index, 1)
  next.splice(target, 0, moved)
  syncExtractOrderToInput(next)
}

function removeExtractPage(index: number) {
  if (extractOrder.value.length <= 1) return
  const next = [...extractOrder.value]
  next.splice(index, 1)
  syncExtractOrderToInput(next)
}

function resetExtractOrder() {
  const n = Math.max(1, pageCount.value || 1)
  const next = Array.from({ length: n }, (_, i) => i + 1)
  syncExtractOrderToInput(next)
}

function applyExtractPreset(preset: '1' | 'reverse' | 'custom') {
  params.extract_preset = preset
  const n = Math.max(1, pageCount.value || 1)
  if (preset === '1') {
    extractOrder.value = [1]
    params.extract_pages = '1'
  } else if (preset === 'reverse') {
    const rev = Array.from({ length: n }, (_, i) => n - i)
    extractOrder.value = rev
    params.extract_pages = formatPageOrderSpec(rev)
  } else {
    const parsed = parsePageOrderSpec(params.extract_pages, n)
    if (parsed.length) {
      extractOrder.value = parsed
    } else {
      const all = Array.from({ length: n }, (_, i) => i + 1)
      extractOrder.value = all
      params.extract_pages = formatPageOrderSpec(all)
    }
  }
}

function onExtractInputChange() {
  const n = Math.max(1, pageCount.value || 1)
  const parsed = parsePageOrderSpec(params.extract_pages, n)
  if (parsed.length) {
    extractOrder.value = parsed
  }
}

/** 去空白页本机检测：分批扫描至允许上限（默认 200 页），逐页释放离屏资源，只给出候选勾选。 */
async function scanBlankCandidates(doc: PDFDocumentProxy, seq: number) {
  blankScanning.value = true
  blankCandidates.value = []
  const maxAllowed = Math.max(60, pdfLimits.value.max_batch_pages || 200)
  const limit = Math.min(doc.numPages, maxAllowed)
  blankScanProgress.value = { done: 0, total: limit }
  const BATCH_SIZE = 10
  try {
    for (let start = 1; start <= limit; start += BATCH_SIZE) {
      if (seq !== previewSeq) return
      const end = Math.min(limit, start + BATCH_SIZE - 1)
      const batch: BlankCandidate[] = []
      for (let p = start; p <= end; p++) {
        if (seq !== previewSeq) return
        const page = await doc.getPage(p)
        const vp = page.getViewport({ scale: 0.25 })
        const c = document.createElement('canvas')
        c.width = Math.max(1, Math.ceil(vp.width))
        c.height = Math.max(1, Math.ceil(vp.height))
        const ctx = c.getContext('2d')
        if (!ctx) {
          page.cleanup()
          continue
        }
        ctx.fillStyle = '#FFFFFF'
        ctx.fillRect(0, 0, c.width, c.height)
        await page.render({ canvas: c, viewport: vp }).promise
        const imgData = ctx.getImageData(0, 0, c.width, c.height).data
        let nonWhite = 0
        const total = c.width * c.height
        for (let i = 0; i < imgData.length; i += 4) {
          if (imgData[i] < 245 || imgData[i + 1] < 245 || imgData[i + 2] < 245) {
            nonWhite++
          }
        }
        const ratio = nonWhite / Math.max(1, total)
        const isLikelyBlank = ratio < 0.0025
        batch.push({
          page: p,
          score: ratio,
          isLikelyBlank,
          // 默认不自动删除可疑页，需用户人工确认勾选
          checked: false,
          thumbUrl: c.toDataURL('image/png'),
        })
        c.width = 0
        c.height = 0
        page.cleanup()
      }
      if (seq !== previewSeq) return
      blankCandidates.value = [...blankCandidates.value, ...batch]
      blankScanProgress.value = { done: end, total: limit }
      await new Promise(resolve => setTimeout(resolve, 0))
    }
  } finally {
    if (seq === previewSeq) blankScanning.value = false
  }
}

async function openBlankZoom(pageNo: number) {
  if (!activePdfDoc) return
  zoomModalPage.value = pageNo
  const page = await activePdfDoc.getPage(pageNo)
  const vp = page.getViewport({ scale: 1.5 })
  const c = document.createElement('canvas')
  c.width = Math.ceil(vp.width)
  c.height = Math.ceil(vp.height)
  const ctx = c.getContext('2d')
  if (ctx) {
    ctx.fillStyle = '#FFFFFF'
    ctx.fillRect(0, 0, c.width, c.height)
    await page.render({ canvas: c, viewport: vp }).promise
    zoomModalUrl.value = c.toDataURL('image/png')
  }
  c.width = 0
  c.height = 0
}

function onWatermarkImagePick(event: Event) {
  const input = event.target as HTMLInputElement
  const f = input.files?.[0]
  input.value = ''
  if (!f) return
  const ext = getFileExtension(f.name)
  if (ext !== 'png' && ext !== 'jpg' && ext !== 'jpeg') {
    errorMessage.value = '图片水印仅支持 PNG 或 JPG 格式。'
    return
  }
  watermarkImageFile.value = f
}

function buildSubmission(): {
  opCode: OperationCode
  uploadFiles: File[]
  payloadParams: Record<string, unknown>
  secrets?: { password?: string; owner_password?: string }
  inputKinds?: string[]
} {
  const t = tool.value
  const files = rawFiles.value
  if (files.length < t.minFiles) {
    throw new Error(t.minFiles > 1 ? `此操作至少需要 ${t.minFiles} 个文件。` : '请先选择文件。')
  }

  switch (t.id) {
    case 'merge':
      return {
        opCode: 'merge',
        uploadFiles: files,
        payloadParams: {
          page_size: params.merge_page_size,
          orientation: params.merge_page_size === 'a4' ? params.merge_orientation : 'auto',
        },
      }
    case 'split':
      if (params.split_mode === 'split_points') {
        if (!params.split_points.trim()) throw new Error('请填写分割页码，例如 1 或 2,5。')
        return {
          opCode: 'split_pages',
          uploadFiles: [files[0]],
          payloadParams: { page_numbers: params.split_points.trim() },
        }
      }
      return {
        opCode: 'split_by_count',
        uploadFiles: [files[0]],
        payloadParams: {
          pages_per_file:
            params.split_mode === 'per_1'
              ? 1
              : params.split_mode === 'per_2'
                ? 2
                : Math.max(1, Number(params.split_pages_per_file) || 1),
        },
      }
    case 'extract': {
      let spec = 'all'
      if (params.extract_preset === '1') spec = '1'
      else if (params.extract_preset === 'reverse') {
        const total = Math.max(1, pageCount.value || 1)
        spec = Array.from({ length: total }, (_, i) => total - i).join(',')
      } else if (params.extract_preset === 'custom') {
        spec = params.extract_pages.trim()
        if (!spec) throw new Error('请输入要提取的页码顺序，例如 1,3-5。')
      }
      return { opCode: 'rearrange', uploadFiles: [files[0]], payloadParams: { page_numbers: spec } }
    }
    case 'remove': {
      const total = Math.max(1, pageCount.value || 1)
      let spec = '1'
      if (params.remove_preset === 'first') spec = '1'
      else if (params.remove_preset === 'last') spec = String(total)
      else {
        spec = params.remove_pages.trim()
        if (!spec) throw new Error('请输入要删除的页码，例如 2,4-5。')
      }
      if (total <= 1) throw new Error('该文档只有 1 页，不能删空整份文件。')
      return { opCode: 'remove_pages', uploadFiles: [files[0]], payloadParams: { page_numbers: spec } }
    }
    case 'rotate':
      return { opCode: 'rotate', uploadFiles: [files[0]], payloadParams: { angle: params.angle } }
    case 'compress':
      return { opCode: 'compress', uploadFiles: [files[0]], payloadParams: { optimize_level: params.optimize_level } }
    case 'num': {
      const start = Math.max(1, Math.min(9999, Math.floor(Number(params.pn_start) || 1)))
      return {
        opCode: 'page_numbers',
        uploadFiles: [files[0]],
        payloadParams: {
          position: params.pn_position,
          starting_number: start,
          page_numbers: params.pn_range.trim() || 'all',
          skip_first_page: params.pn_skip_first,
          font_size: params.pn_font_size,
          margin: params.pn_margin,
          custom_text: '{n}',
        },
      }
    }
    case 'layout':
      return {
        opCode: 'n_up',
        uploadFiles: [files[0]],
        payloadParams: { pages_per_sheet: params.pages_per_sheet, add_border: params.n_up_border },
      }
    case 'a4':
      return {
        opCode: 'normalize_size',
        uploadFiles: [files[0]],
        payloadParams: { page_size: 'A4', orientation: params.a4_orientation },
      }
    case 'crop':
      if (!cropOverlay.value.valid) {
        throw new Error(cropOverlay.value.error || '裁剪边距超出当前页有效区域，请调小后重试。')
      }
      if (params.crop_use_four) {
        return {
          opCode: 'crop',
          uploadFiles: [files[0]],
          payloadParams: {
            top_mm: params.crop_top_mm,
            right_mm: params.crop_right_mm,
            bottom_mm: params.crop_bottom_mm,
            left_mm: params.crop_left_mm,
          },
        }
      }
      return { opCode: 'crop', uploadFiles: [files[0]], payloadParams: { margin_mm: params.crop_margin_mm } }
    case 'blank': {
      const confirmed = selectedBlankPages.value
      if (!confirmed.length) throw new Error('请先在左侧勾选确认要删除的空白页。')
      if (pageCount.value > 0 && confirmed.length >= pageCount.value) {
        throw new Error('不能删除全部页面，请至少保留 1 页。')
      }
      return { opCode: 'remove_blank', uploadFiles: [files[0]], payloadParams: { confirmed_pages: confirmed } }
    }
    case 'watermark':
      if (params.watermark_type === 'image') {
        if (!watermarkImageFile.value) throw new Error('请先选择水印图片（PNG 或 JPG）。')
        return {
          opCode: 'watermark',
          uploadFiles: [files[0], watermarkImageFile.value],
          payloadParams: {
            watermark_type: 'image',
            rotation: params.watermark_rotation,
            opacity: params.watermark_opacity,
            width_spacer: 60,
            height_spacer: 60,
          },
        }
      }
      if (!params.watermark_text.trim()) throw new Error('请输入水印文字。')
      return {
        opCode: 'watermark',
        uploadFiles: [files[0]],
        payloadParams: {
          watermark_type: 'text',
          watermark_text: params.watermark_text.trim(),
          font_size: params.watermark_font_size,
          rotation: params.watermark_rotation,
          opacity: params.watermark_opacity,
          color: params.watermark_color,
          width_spacer: 60,
          height_spacer: 60,
        },
      }
    case 'images':
      return {
        opCode: 'extract_images',
        uploadFiles: [files[0]],
        payloadParams: { image_format: params.image_format, allow_duplicates: params.allow_duplicates },
      }
    case 'overlay':
      if (files.length !== 2) throw new Error('套用底板需要严格选择 2 个 PDF（第 1 个正文，第 2 个底板）。')
      return {
        opCode: 'overlay',
        uploadFiles: [files[0], files[1]],
        payloadParams: { position: params.overlay_position, repeat_mode: params.overlay_repeat },
      }
    case 'flat':
      return { opCode: 'flatten', uploadFiles: [files[0]], payloadParams: { scope: params.flatten_scope } }
    case 'meta':
      if (params.meta_mode === 'edit') {
        return {
          opCode: 'metadata',
          uploadFiles: [files[0]],
          payloadParams: {
            mode: 'edit',
            title: params.meta_title,
            author: params.meta_author,
            subject: params.meta_subject,
            keywords: params.meta_keywords,
            creator: params.meta_creator,
          },
        }
      }
      return { opCode: 'metadata', uploadFiles: [files[0]], payloadParams: { mode: 'clear' } }
    case 'lock':
      if (!password.value) throw new Error('请输入要设置的打开口令。')
      return {
        opCode: 'add_password',
        uploadFiles: [files[0]],
        payloadParams: { can_print: params.can_print, can_copy: params.can_copy, can_modify: params.can_modify },
        secrets: { password: password.value, owner_password: ownerPassword.value || undefined },
      }
    case 'unlock':
      if (!password.value) throw new Error('请输入本人已知的打开口令。')
      return {
        opCode: 'remove_password',
        uploadFiles: [files[0]],
        payloadParams: {},
        secrets: { password: password.value },
      }
    case 'word':
      return {
        opCode: 'word_pdf',
        uploadFiles: [files[0]],
        payloadParams: {
          page_numbers: params.word_range_mode === 'all' ? 'all' : params.word_page_numbers.trim() || '1',
        },
      }
    case 'excel':
      return {
        opCode: 'excel_pdf',
        uploadFiles: [files[0]],
        payloadParams: { fit_to_page_width: params.excel_fit_width },
      }
    case 'ppt':
      return {
        opCode: 'slides_pdf',
        uploadFiles: [files[0]],
        payloadParams: {
          page_numbers: params.ppt_range_mode === 'all' ? 'all' : params.ppt_page_numbers.trim() || '1',
        },
      }
    case 'batch':
      return { opCode: 'office_batch', uploadFiles: files, payloadParams: {} }
    case 'mix':
      return {
        opCode: 'mixed_merge',
        uploadFiles: files,
        payloadParams: {
          page_size: params.mix_page_size,
          orientation: params.mix_page_size === 'a4' ? params.mix_orientation : 'auto',
          add_page_numbers: params.mix_add_page_numbers,
        },
        inputKinds: files.map(f => getFileExtension(f.name)),
      }
    case 'photo':
      return { opCode: 'img_to_pdf', uploadFiles: files, payloadParams: { fit_option: params.fit_option } }
    case 'raster':
      return {
        opCode: 'pdf_to_img',
        uploadFiles: [files[0]],
        payloadParams: { image_format: params.raster_format, dpi: params.raster_dpi },
      }
    case 'oldword':
      return { opCode: 'doc_docx', uploadFiles: [files[0]], payloadParams: {} }
    case 'oldxls':
      return { opCode: 'xls_xlsx', uploadFiles: [files[0]], payloadParams: {} }
    case 'ocr':
      return { opCode: 'ocr_text', uploadFiles: [files[0]], payloadParams: { layout_mode: params.ocr_layout } }
    case 'search':
      return { opCode: 'searchable_pdf', uploadFiles: [files[0]], payloadParams: {} }
    case 'toword':
    case 'picword':
      return { opCode: 'to_docx', uploadFiles: [files[0]], payloadParams: { content_mode: params.docx_content_mode } }
    case 'toxls':
    case 'picxls':
      return { opCode: 'to_xlsx', uploadFiles: [files[0]], payloadParams: { sheet_mode: params.xlsx_sheet_mode } }
    case 'extractall':
      return { opCode: 'text_batch', uploadFiles: files, payloadParams: { enable_ocr: params.text_batch_ocr } }
    case 'txt':
      return {
        opCode: 'pdf_text',
        uploadFiles: [files[0]],
        payloadParams: {
          page_numbers: params.pdf_text_mode === 'all' ? 'all' : params.pdf_text_range.trim() || '1',
        },
      }
    default:
      return { opCode: t.code, uploadFiles: files, payloadParams: {} }
  }
}

async function startProcessing() {
  if (submitting.value) return
  if (!availability.value.available) {
    errorMessage.value = availability.value.reason || '内网处理服务暂不可用，请稍后重试。'
    return
  }
  errorMessage.value = ''

  let sub: ReturnType<typeof buildSubmission>
  try {
    sub = buildSubmission()
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : '请检查文件与设置。'
    return
  }

  submitting.value = true
  lastOutputFilename.value = computedOutputFilename.value
  activeAbort = new AbortController()
  const signal = activeAbort.signal

  try {
    const estimateBytes = sub.uploadFiles.reduce((s, f) => s + f.size, 0)
    const created = await createJob(
      {
        operation: sub.opCode,
        file_count: sub.uploadFiles.length,
        total_bytes_estimate: Math.max(1, estimateBytes),
        input_kinds: sub.inputKinds,
      },
      signal,
    )
    currentJob.value = created
    jobToken.value = created.job_token || ''
    deleteError.value = ''
    setUnfinishedJob(true, () => handleCancelOrDelete('edit'))

    if (created.status === 'waiting') {
      uiPhase.value = 'waiting'
      schedulePoll(sub)
    } else if (created.status === 'upload_ready') {
      await uploadAndPoll(created.job_id, jobToken.value, sub, signal)
    }
  } catch (err) {
    password.value = ''
    ownerPassword.value = ''
    if (err instanceof DOMException && err.name === 'AbortError') return
    errorMessage.value = err instanceof ToolboxApiError ? err.message : '提交内网处理失败，请稍后重试。'
    uiPhase.value = 'edit'
    setUnfinishedJob(false)
  } finally {
    submitting.value = false
  }
}

async function uploadAndPoll(
  jobId: string,
  token: string,
  sub: ReturnType<typeof buildSubmission>,
  signal?: AbortSignal,
) {
  uiPhase.value = 'uploading'
  try {
    const updated = await uploadJobInput(jobId, token, sub.uploadFiles, sub.payloadParams, sub.secrets, signal)
    password.value = ''
    ownerPassword.value = ''
    currentJob.value = updated
    applyServerJobState(updated, null)
  } catch (err) {
    password.value = ''
    ownerPassword.value = ''
    if (err instanceof DOMException && err.name === 'AbortError') return
    const msg = err instanceof ToolboxApiError ? formatErrorMessage(err.message, err.fileIndex, err.pageNumber) : '上传处理失败，请重试。'
    errorMessage.value = msg
    uiPhase.value = 'failed'
    setUnfinishedJob(false)
  }
}

function formatErrorMessage(msg: string, fileIndex?: number | null, pageNumber?: number | null): string {
  const parts: string[] = []
  if (typeof fileIndex === 'number' && fileIndex >= 0) parts.push(`第 ${fileIndex + 1} 件`)
  if (typeof pageNumber === 'number' && pageNumber > 0) parts.push(`第 ${pageNumber} 页`)
  return parts.length ? `${parts.join(' ')}：${msg}` : msg
}

function applyServerJobState(job: ToolboxJob, pendingSub: ReturnType<typeof buildSubmission> | null) {
  if (job.status === 'waiting') {
    uiPhase.value = 'waiting'
    schedulePoll(pendingSub)
  } else if (job.status === 'upload_ready' && pendingSub) {
    void uploadAndPoll(job.job_id, jobToken.value, pendingSub, activeAbort?.signal)
  } else if (job.status === 'processing') {
    uiPhase.value = 'processing'
    schedulePoll(null)
  } else if (job.status === 'cancelling') {
    uiPhase.value = 'cancelling'
    setUnfinishedJob(true, () => handleCancelOrDelete(pendingCancelTargetPhase.value))
    schedulePoll(null)
  } else if (job.status === 'ready') {
    stopPoll()
    uiPhase.value = 'ready'
    setUnfinishedJob(true, () => handleCancelOrDelete('edit'))
  } else if (job.status === 'failed') {
    stopPoll()
    errorMessage.value = formatErrorMessage(
      job.error?.message || '处理未完成，请检查文件后重试。',
      job.error?.file_index,
      job.error?.page_number,
    )
    currentJob.value = null
    jobToken.value = ''
    deleteError.value = ''
    uiPhase.value = 'failed'
    setUnfinishedJob(false)
  } else if (job.status === 'expired') {
    stopPoll()
    currentJob.value = null
    jobToken.value = ''
    deleteError.value = ''
    uiPhase.value = 'expired'
    setUnfinishedJob(false)
  } else if (job.status === 'cancelled' || job.status === 'cleaned') {
    stopPoll()
    currentJob.value = null
    jobToken.value = ''
    deleteError.value = ''
    uiPhase.value = pendingCancelTargetPhase.value === 'edit' ? 'edit' : 'cancelled'
    setUnfinishedJob(false)
  }
}

function schedulePoll(pendingSub: ReturnType<typeof buildSubmission> | null) {
  stopPoll()
  const gen = ++pollGeneration
  pollTimer = setTimeout(async () => {
    if (gen !== pollGeneration) return
    const job = currentJob.value
    const token = jobToken.value
    if (!job || !token) return
    try {
      const fresh = await getJob(job.job_id, token)
      if (gen !== pollGeneration) return
      currentJob.value = fresh
      deleteError.value = ''
      applyServerJobState(fresh, pendingSub)
    } catch (err) {
      if (gen !== pollGeneration) return
      if (err instanceof ToolboxApiError && err.status === 404) {
        if (uiPhase.value === 'cancelling') {
          currentJob.value = null
          jobToken.value = ''
          deleteError.value = ''
          uiPhase.value = pendingCancelTargetPhase.value === 'edit' ? 'edit' : 'cancelled'
          setUnfinishedJob(false)
          return
        }
        uiPhase.value = 'expired'
        currentJob.value = null
        jobToken.value = ''
        setUnfinishedJob(false)
        return
      }
      schedulePoll(pendingSub)
    }
  }, 850)
}

async function handleCancelOrDelete(targetPhase: 'cancelled' | 'edit' = 'cancelled'): Promise<boolean> {
  if (deleting.value) return false
  pollGeneration++
  stopPoll()
  activeAbort?.abort()
  activeAbort = null
  password.value = ''
  ownerPassword.value = ''
  pendingCancelTargetPhase.value = targetPhase

  const job = currentJob.value
  const token = jobToken.value
  if (!job || !token) {
    currentJob.value = null
    jobToken.value = ''
    deleteError.value = ''
    setUnfinishedJob(false)
    uiPhase.value = targetPhase
    return true
  }

  deleting.value = true
  deleteError.value = ''
  try {
    const res = await cancelJob(job.job_id, token)
    if (res.cleanupConfirmed) {
      currentJob.value = null
      jobToken.value = ''
      deleteError.value = ''
      setUnfinishedJob(false)
      uiPhase.value = targetPhase
      return true
    }
    if (res.httpStatus === 202 || res.job?.status === 'cancelling') {
      if (res.job) currentJob.value = res.job
      uiPhase.value = 'cancelling'
      setUnfinishedJob(true, () => handleCancelOrDelete(targetPhase))
      schedulePoll(null)
      return false
    }
    if (res.httpStatus === 404) {
      deleteError.value = '服务端未找到该任务（可能已到期回收）。可点击“核实状态”或返回重做。'
      currentJob.value = null
      jobToken.value = ''
      setUnfinishedJob(false)
      uiPhase.value = 'expired'
      return true
    }
    // 其他未确认清理的情况：保留凭据，不得丢弃
    if (res.job) currentJob.value = res.job
    deleteError.value = '服务端尚未确认临时文件清理完成，已保留本次任务凭据，请稍后点击“重试清理”或“核实状态”。'
    setUnfinishedJob(true, () => handleCancelOrDelete(targetPhase))
    return false
  } catch (err) {
    // 断网、503 cleanup_failed 等异常：严格保留 currentJob 和 jobToken，禁止返回空编辑态
    deleteError.value =
      err instanceof ToolboxApiError
        ? `${err.message}（任务凭据已保留，可重试清理或核实状态）`
        : '网络连接异常，服务端尚未确认清理。原任务凭据已保留，请恢复网络后点击“重试清理”或“核实状态”。'
    setUnfinishedJob(true, () => handleCancelOrDelete(targetPhase))
    return false
  } finally {
    deleting.value = false
  }
}

async function verifyJobStatus() {
  const job = currentJob.value
  const token = jobToken.value
  if (!job || !token || verifyingStatus.value) return
  verifyingStatus.value = true
  deleteError.value = ''
  try {
    const fresh = await getJob(job.job_id, token)
    currentJob.value = fresh
    applyServerJobState(fresh, null)
  } catch (err) {
    if (err instanceof ToolboxApiError && err.status === 404) {
      currentJob.value = null
      jobToken.value = ''
      setUnfinishedJob(false)
      uiPhase.value = 'expired'
      return
    }
    deleteError.value =
      err instanceof ToolboxApiError
        ? err.message
        : '仍无法连接内网服务，原任务凭据已保留，请稍后再试。'
  } finally {
    verifyingStatus.value = false
  }
}

async function handleDownload() {
  const job = currentJob.value
  const token = jobToken.value
  if (!job || !token || uiPhase.value !== 'ready' || downloading.value) return
  downloading.value = true
  errorMessage.value = ''
  try {
    const { blob } = await downloadJobResult(job.job_id, token)
    const ext = job.result?.output_extension || tool.value.outputExt
    const outName = lastOutputFilename.value.replace(/\.[^.]+$/, '') + ext
    await saveBlob(blob, outName)
    currentJob.value = null
    jobToken.value = ''
    setUnfinishedJob(false)
    uiPhase.value = 'downloaded'
  } catch (err) {
    errorMessage.value = err instanceof ToolboxApiError ? err.message : '下载未完成或结果已过期，请用原件重新处理。'
    uiPhase.value = 'failed'
    currentJob.value = null
    jobToken.value = ''
    setUnfinishedJob(false)
  } finally {
    downloading.value = false
  }
}

function returnToEdit() {
  errorMessage.value = ''
  uiPhase.value = 'edit'
}

watch(() => state.activeToolId, () => {
  void handleCancelOrDelete('edit')
  syncFromGlobalFiles()
})

watch(activeSingleFile, () => {
  void loadSinglePreview()
})

watch(activePage, next => {
  if (activePdfDoc && next >= 1 && next <= pageCount.value) {
    void renderSinglePage(next)
  }
})

watch(() => state.clearVersion, () => {
  void handleCancelOrDelete('edit')
  revokeWorkFiles(workFiles.value)
  workFiles.value = []
  void releasePdfDoc()
})

onMounted(() => {
  countdownTimer = setInterval(() => {
    nowTick.value = Date.now()
  }, 1000)
  syncFromGlobalFiles()
})

onBeforeUnmount(() => {
  if (countdownTimer) clearInterval(countdownTimer)
  stopPoll()
  activeAbort?.abort()
  password.value = ''
  ownerPassword.value = ''
  if (currentJob.value && jobToken.value) {
    void cancelJob(currentJob.value.job_id, jobToken.value).catch(() => null)
  }
  setUnfinishedJob(false)
  revokeWorkFiles(workFiles.value)
  void releasePdfDoc()
})
</script>

<template>
  <div>
    <input
      ref="fileInputRef"
      type="file"
      :multiple="tool.inputMode !== 'single' && replaceIndex === null"
      :accept="tool.acceptedExts.join(',')"
      class="si-hidden-input"
      aria-label="选择文件"
      @change="onFileInputChange"
    />
    <input
      ref="watermarkImageInputRef"
      type="file"
      accept=".png,.jpg,.jpeg"
      class="si-hidden-input"
      aria-label="选择水印图片"
      @change="onWatermarkImagePick"
    />

    <!-- 顶栏：返回来源 + 任务名 + 内网临时处理标签 -->
    <div class="si-bar si-head">
      <div class="si-line">
        <button type="button" class="si-return" @click="goBackFromWork()">
          <ToolboxIcon name="arrow-left" />{{ backLabel }}
        </button>
        <h1>{{ tool.title }}</h1>
      </div>
      <span class="si-tag">
        <ToolboxIcon name="server" />内网临时处理
      </span>
    </div>

    <!-- ============================================================
         状态 1：排队中 / 上传中 / 处理中（SiTrip 进度）
         ============================================================ -->
    <div v-if="uiPhase === 'waiting'" class="si-box si-result">
      <span class="si-success"><ToolboxIcon name="clock" /></span>
      <h2>正在排队，尚未上传</h2>
      <div class="si-desc">
        前方还有 {{ currentJob?.queue_position ?? 1 }} 个任务，取得处理位置后将自动上传。
      </div>
      <div class="si-trip"><b>等候</b><i></i>处理<i></i>生成</div>
      <div v-if="deleteError" class="si-warn-box" style="text-align:left;margin-bottom:14px">
        {{ deleteError }}
      </div>
      <div class="si-line">
        <button type="button" class="si-outline" :disabled="deleting" @click="void handleCancelOrDelete('cancelled')">
          {{ deleting ? '正在取消…' : deleteError ? '重试清理' : '取消处理' }}
        </button>
        <button v-if="deleteError" type="button" class="si-outline" :disabled="verifyingStatus" @click="void verifyJobStatus()">
          {{ verifyingStatus ? '正在核实…' : '核实状态' }}
        </button>
      </div>
    </div>

    <div v-else-if="uiPhase === 'uploading'" class="si-box si-result">
      <span class="si-success"><ToolboxIcon name="server" /></span>
      <h2>正在上传文件</h2>
      <div class="si-desc">已取得处理位置 · 共 {{ workFiles.length }} 件</div>
      <div class="si-trip"><b>上传</b><i></i>处理<i></i>生成</div>
      <div v-if="deleteError" class="si-warn-box" style="text-align:left;margin-bottom:14px">
        {{ deleteError }}
      </div>
      <div class="si-line">
        <button type="button" class="si-outline" :disabled="deleting" @click="void handleCancelOrDelete('cancelled')">
          {{ deleting ? '正在取消…' : deleteError ? '重试清理' : '取消处理' }}
        </button>
        <button v-if="deleteError" type="button" class="si-outline" :disabled="verifyingStatus" @click="void verifyJobStatus()">
          {{ verifyingStatus ? '正在核实…' : '核实状态' }}
        </button>
      </div>
    </div>

    <div v-else-if="uiPhase === 'processing'" class="si-box si-result">
      <span class="si-success"><ToolboxIcon name="server" /></span>
      <h2>正在内网处理</h2>
      <div class="si-desc">{{ stageLabelText }}</div>
      <div class="si-trip"><b>等候</b><i></i><b>处理</b><i></i>生成</div>
      <div v-if="deleteError" class="si-warn-box" style="text-align:left;margin-bottom:14px">
        {{ deleteError }}
      </div>
      <div class="si-line">
        <button type="button" class="si-outline" :disabled="deleting" @click="void handleCancelOrDelete('cancelled')">
          {{ deleting ? '正在取消…' : deleteError ? '重试清理' : '取消处理' }}
        </button>
        <button v-if="deleteError" type="button" class="si-outline" :disabled="verifyingStatus" @click="void verifyJobStatus()">
          {{ verifyingStatus ? '正在核实…' : '核实状态' }}
        </button>
      </div>
    </div>

    <div v-else-if="uiPhase === 'cancelling'" class="si-box si-result">
      <span class="si-success"><ToolboxIcon name="clock" /></span>
      <h2>正在取消并清理临时文件</h2>
      <div class="si-desc">
        正在等待服务端确认执行端停止并清理临时区，确认前保留当前任务凭据。
      </div>
      <div v-if="deleteError" class="si-warn-box" style="text-align:left;margin:14px 0">
        {{ deleteError }}
      </div>
      <div class="si-line" style="margin-top:18px">
        <button type="button" class="si-outline" :disabled="deleting" @click="void handleCancelOrDelete(pendingCancelTargetPhase)">
          {{ deleting ? '正在重试…' : '重试清理' }}
        </button>
        <button type="button" class="si-outline" :disabled="verifyingStatus" @click="void verifyJobStatus()">
          {{ verifyingStatus ? '正在核实…' : '核实状态' }}
        </button>
      </div>
    </div>

    <!-- ============================================================
         状态 2：D4 结果取件页
         ============================================================ -->
    <div v-else-if="uiPhase === 'ready'" class="si-box si-result">
      <span class="si-success"><ToolboxIcon name="check" /></span>
      <h2>{{ tool.title }}已完成</h2>
      <div class="si-desc">
        剩余 <b>{{ formattedCountdown }}</b> 可下载，下载后即删
      </div>

      <div class="si-file">
        <span
          class="si-type"
          :style="{ '--c': getFileBadgeStyle(lastOutputFilename).color }"
        >
          {{ (currentJob?.result?.output_extension || tool.outputExt).replace('.', '').toUpperCase() }}
        </span>
        <div class="si-text">
          <b>{{ lastOutputFilename }}</b>
          <small>
            {{ formatBytes(currentJob?.result?.output_bytes ?? 0) }}
            <template v-if="currentJob?.result?.page_count"> · {{ currentJob.result.page_count }} 页</template>
            <template v-if="currentJob?.result?.item_count"> · {{ currentJob.result.item_count }} 件</template>
            <template v-if="workFiles.length > 1"> · 由 {{ workFiles.length }} 个文件合成</template>
            <template v-if="tool.id === 'compress' && currentJob?.result?.input_bytes">
              · 原 {{ formatBytes(currentJob.result.input_bytes) }}
            </template>
          </small>
        </div>
      </div>

      <div
        v-if="currentJob?.result?.warnings?.length"
        class="si-warn-box"
        style="text-align:left;margin-bottom:16px"
      >
        <div v-for="(w, idx) in currentJob.result.warnings" :key="idx">
          {{ w.message }}
        </div>
      </div>

      <div
        v-if="deleteError"
        class="si-warn-box"
        role="alert"
        style="text-align:left;margin-bottom:16px"
      >
        {{ deleteError }}
      </div>

      <div class="si-line">
        <button type="button" class="si-outline" :disabled="deleting || downloading" @click="void handleCancelOrDelete('edit')">
          {{ deleting ? '正在删除…' : deleteError ? '重试清理' : '删除结果' }}
        </button>
        <button v-if="deleteError" type="button" class="si-outline" :disabled="verifyingStatus" @click="void verifyJobStatus()">
          {{ verifyingStatus ? '正在核实…' : '核实状态' }}
        </button>
        <button
          type="button"
          class="si-action"
          :disabled="downloading || deleting"
          @click="handleDownload"
        >
          <ToolboxIcon name="download" />{{ downloading ? '正在下载…' : downloadButtonLabel }}
        </button>
      </div>
    </div>

    <!-- ============================================================
         状态 3：下载已发起 / 已过期 / 已取消 / 单件失败
         ============================================================ -->
    <div v-else-if="uiPhase === 'downloaded'" class="si-box si-result">
      <span class="si-success"><ToolboxIcon name="check" /></span>
      <h2>已发起下载</h2>
      <div class="si-desc">请在浏览器中查看下载。若未成功保存，可用原件重新处理。</div>
      <div class="si-line" style="margin-top:24px">
        <button type="button" class="si-outline" @click="goHome()">返回首页</button>
        <button type="button" class="si-action" @click="returnToEdit">返回文件列表</button>
      </div>
    </div>

    <div v-else-if="uiPhase === 'expired'" class="si-box si-result">
      <span class="si-success is-warn"><ToolboxIcon name="clock" /></span>
      <h2>临时结果已过期</h2>
      <div class="si-desc">下载已失效，原件仍在本机。</div>
      <div class="si-line" style="margin-top:24px">
        <button type="button" class="si-outline" @click="goHome()">返回首页</button>
        <button type="button" class="si-action" @click="returnToEdit">重新处理</button>
      </div>
    </div>

    <div v-else-if="uiPhase === 'cancelled'" class="si-box si-result">
      <span class="si-success"><ToolboxIcon name="check" /></span>
      <h2>已取消处理</h2>
      <div class="si-desc">内网临时文件已清理，本机文件仍可使用。</div>
      <div class="si-line" style="margin-top:24px">
        <button type="button" class="si-outline" @click="goHome()">返回首页</button>
        <button type="button" class="si-action" @click="returnToEdit">返回文件列表</button>
      </div>
    </div>

    <div v-else-if="uiPhase === 'failed'" class="si-box si-result">
      <span class="si-success is-warn"><ToolboxIcon name="alert" /></span>
      <h2>{{ tool.title }}未完成</h2>
      <div class="si-desc">{{ errorMessage || '处理未能完成，请检查文件或参数后重试。' }}</div>
      <div class="si-line" style="margin-top:24px">
        <button type="button" class="si-outline" @click="goHome()">返回首页</button>
        <button type="button" class="si-action" @click="returnToEdit">返回文件列表</button>
      </div>
    </div>

    <!-- ============================================================
         状态 4：等待选件（工具优先进入且尚未选定兼容文件）
         ============================================================ -->
    <div
      v-else-if="!workFiles.length"
      class="si-box si-result"
      :class="{ 'is-dragover': dragOver }"
      @dragover.prevent="dragOver = true"
      @dragleave.prevent="dragOver = false"
      @drop.prevent="onDropFiles"
    >
      <svg
        class="si-symbol"
        style="margin:0 auto 12px"
        viewBox="0 0 44 46"
        :style="{ color: tool.color }"
        aria-hidden="true"
        v-html="tool.svgInner"
      />
      <h2>{{ tool.emptyTitle }}</h2>
      <div class="si-desc">{{ tool.emptyDesc }}</div>
      <div v-if="incompatibleNotices.length" class="si-warn-box" style="margin-top:14px;text-align:left">
        <div v-for="(msg, i) in incompatibleNotices" :key="i">{{ msg }}</div>
      </div>
      <div class="si-line" style="margin-top:20px">
        <button type="button" class="si-action" @click="triggerFilePick()">选择文件</button>
      </div>
      <div class="si-mini" style="margin-top:12px">选择后不会自动上传</div>
    </div>

    <!-- ============================================================
         状态 5：处理工作区（D3 / M2 左右两栏，窄屏上下堆叠）
         ============================================================ -->
    <div v-else class="si-split">
      <!-- 左侧：文件列表 / 双文件角色 / 单文件本机预览 -->
      <div class="si-box">
        <!-- 不兼容文件提示（不篡改当前任务） -->
        <div v-if="incompatibleNotices.length" class="si-warn-box" style="margin-bottom:12px">
          <div v-for="(msg, i) in incompatibleNotices" :key="i">{{ msg }}</div>
        </div>

        <!-- 5A. 多文件顺序列表（合并 PDF / 混合文件合并 / 图片转 PDF / 批量转 PDF / 批量提取文字） -->
        <template v-if="tool.inputMode === 'multi'">
          <div class="si-bar">
            <h2>文件顺序</h2>
            <button type="button" class="si-return" @click="triggerFilePick()">
              <ToolboxIcon name="plus" />添加文件
            </button>
          </div>

          <div class="si-rows">
            <div
              v-for="(item, idx) in workFiles"
              :key="item.id"
              class="si-filerow"
              draggable="true"
              @dragstart="onRowDragStart(idx)"
              @dragover.prevent
              @drop.prevent="onRowDrop(idx)"
            >
              <span class="si-mini">{{ idx + 1 }}</span>
              <span
                class="si-type"
                :style="{ '--c': getFileBadgeStyle(item.file.name).color }"
              >
                {{ getFileBadgeStyle(item.file.name).label }}
              </span>
              <div class="si-text">
                <b :title="item.file.name">{{ item.file.name }}</b>
                <small>
                  {{ formatBytes(item.file.size) }}
                  <template v-if="item.pageCount !== null"> · {{ item.pageCount }} 页</template>
                  <template v-else-if="tool.id === 'mix' || tool.id === 'batch'"> · 转换后确定</template>
                </small>
              </div>
              <div class="si-tools">
                <button
                  type="button"
                  class="si-sm"
                  aria-label="上移"
                  :disabled="idx === 0"
                  @click="moveRow(idx, -1)"
                >
                  <ToolboxIcon name="chevron-up" />
                </button>
                <button
                  type="button"
                  class="si-sm"
                  aria-label="下移"
                  :disabled="idx === workFiles.length - 1"
                  @click="moveRow(idx, 1)"
                >
                  <ToolboxIcon name="chevron-down" />
                </button>
                <button
                  type="button"
                  class="si-sm"
                  aria-label="移除文件"
                  @click="removeRow(idx)"
                >
                  <ToolboxIcon name="close" />
                </button>
              </div>
            </div>
          </div>

          <!-- 页序示意条（严格同步顺序与文件类别色） -->
          <div class="si-papers" aria-label="合并顺序示意">
            <template v-for="(item, idx) in workFiles" :key="`thumb-${item.id}`">
              <div class="si-thumb" :style="{ '--c': getFileBadgeStyle(item.file.name).color }">
                {{ idx + 1 }}
                <div class="si-rules" />
              </div>
              <ToolboxIcon v-if="idx < workFiles.length - 1" name="arrow-right" />
            </template>
          </div>
          <div class="si-note">拖动文件或用上下箭头调整顺序。</div>
        </template>

        <!-- 5B. 双文件显式角色（套用底板：正文 + 底板） -->
        <template v-else-if="tool.inputMode === 'pair'">
          <div class="si-bar">
            <h2>正文与底板</h2>
            <button
              v-if="workFiles.length === 2"
              type="button"
              class="si-return"
              @click="swapOverlayFiles"
            >
              <ToolboxIcon name="swap" />对调角色
            </button>
          </div>
          <div class="si-rows">
            <div class="si-filerow">
              <span class="si-mini">正文</span>
              <span class="si-type" style="--c:#e25256">PDF</span>
              <div class="si-text">
                <b>{{ workFiles[0]?.file.name || '未选择正文 PDF' }}</b>
                <small>{{ workFiles[0] ? formatBytes(workFiles[0].file.size) : '第 1 个文件作为正文内容' }}</small>
              </div>
              <button type="button" class="si-outline" @click="triggerFilePick(0)">
                {{ workFiles[0] ? '更换' : '选择正文' }}
              </button>
            </div>
            <div class="si-filerow">
              <span class="si-mini">底板</span>
              <span class="si-type" style="--c:#237cc1">PDF</span>
              <div class="si-text">
                <b>{{ workFiles[1]?.file.name || '未选择底板模板 PDF' }}</b>
                <small>{{ workFiles[1] ? formatBytes(workFiles[1].file.size) : '第 2 个文件作为底板/抬头模板' }}</small>
              </div>
              <button type="button" class="si-outline" @click="triggerFilePick(1)">
                {{ workFiles[1] ? '更换' : '选择底板' }}
              </button>
            </div>
          </div>
        </template>

        <!-- 5C. 单文件本机预览区（PDF.js 真实渲染 / 图片预览 / Office 真实信息卡） -->
        <template v-else-if="activeSingleFile">
          <div class="si-line">
            <span
              class="si-type"
              :style="{ '--c': getFileBadgeStyle(activeSingleFile.file.name).color }"
            >
              {{ getFileBadgeStyle(activeSingleFile.file.name).label }}
            </span>
            <div class="si-text">
              <b :title="activeSingleFile.file.name">{{ activeSingleFile.file.name }}</b>
              <small>
                {{ formatBytes(activeSingleFile.file.size) }}
                <template v-if="pageCount > 0"> · {{ pageCount }} 页</template>
              </small>
            </div>
            <button type="button" class="si-return" @click="triggerFilePick()">
              <ToolboxIcon name="swap" />更换文件
            </button>
          </div>

          <!-- 去空白页：本机逐页缩略图与人工勾选（分批扫描支持至上限，默认 200 页） -->
          <div v-if="tool.id === 'blank'" class="si-stage" style="align-items:stretch;flex-direction:column">
            <div v-if="blankScanning" class="si-mini" style="padding:8px 4px;width:100%">
              正在本机逐页扫描空白候选（{{ blankScanProgress.done }} / {{ blankScanProgress.total }} 页）…
            </div>
            <div v-if="blankCandidates.length" class="blank-grid">
              <div
                v-for="cand in blankCandidates"
                :key="cand.page"
                class="blank-card"
                :class="{ 'is-checked': cand.checked, 'is-likely': cand.isLikelyBlank }"
              >
                <label class="si-check">
                  <input v-model="cand.checked" type="checkbox" />
                  <span>第 {{ cand.page }} 页</span>
                  <span v-if="cand.isLikelyBlank" class="si-tag si-teal" style="margin-left:auto">疑似空白</span>
                </label>
                <button
                  type="button"
                  class="blank-thumb-btn"
                  title="点击放大复核浅色印章或字迹"
                  @click="openBlankZoom(cand.page)"
                >
                  <img :src="cand.thumbUrl" :alt="`第 ${cand.page} 页缩略图`" />
                </button>
              </div>
            </div>
            <div v-else-if="previewError" class="si-mini">{{ previewError }}</div>
          </div>

          <!-- 普通 PDF / 图片 / Office 舞台 -->
          <div v-else class="si-stage">
            <div v-if="activeSingleFile.ext === 'pdf'" class="pdf-preview-wrap">
              <div v-if="previewLoading" class="si-mini" style="padding:40px">正在本机渲染预览…</div>
              <div v-else-if="previewError" class="si-mini" style="padding:20px;text-align:center">{{ previewError }}</div>
              <div
                v-show="!previewLoading && !previewError"
                class="pdf-canvas-shell"
                :style="tool.id === 'rotate' ? { transform: `rotate(${params.angle}deg)` } : undefined"
              >
                <canvas ref="previewCanvas" class="pdf-canvas" />
                <!-- 添加页码实时位置与印出数字预览 -->
                <div
                  v-if="tool.id === 'num' && displayedPageNumber !== null"
                  class="pn-overlay"
                  :class="`pos-${params.pn_position}`"
                >
                  — {{ displayedPageNumber }} —
                </div>
                <!-- 文字水印本机实时预览 -->
                <div
                  v-if="tool.id === 'watermark' && params.watermark_type === 'text' && params.watermark_text"
                  class="wm-overlay"
                  :style="{
                    opacity: params.watermark_opacity,
                    color: params.watermark_color,
                    transform: `translate(-50%, -50%) rotate(-${params.watermark_rotation}deg)`,
                  }"
                >
                  {{ params.watermark_text }}
                </div>
                <!-- 裁剪页面辅助虚线框（按当前可见页宽高与旋转真实毫米换算） -->
                <div
                  v-if="tool.id === 'crop'"
                  class="crop-overlay"
                  :class="{ 'is-invalid': !cropOverlay.valid }"
                  :style="{
                    inset: `${cropOverlay.topPct}% ${cropOverlay.rightPct}% ${cropOverlay.bottomPct}% ${cropOverlay.leftPct}%`,
                  }"
                />
              </div>
            </div>

            <img
              v-else-if="activeSingleFile.previewUrl"
              :src="activeSingleFile.previewUrl"
              :alt="activeSingleFile.file.name"
              class="img-preview"
            />

            <!-- Office 原件本机不能可靠预览时，如实显示文件信息，不伪造转换纸页 -->
            <div v-else class="office-info-card">
              <span
                class="si-type"
                style="width:54px;height:44px;font-size:13px"
                :style="{ '--c': getFileBadgeStyle(activeSingleFile.file.name).color }"
              >
                {{ getFileBadgeStyle(activeSingleFile.file.name).label }}
              </span>
              <b>{{ activeSingleFile.file.name }}</b>
              <div class="si-mini">{{ formatBytes(activeSingleFile.file.size) }} · 转换后确定页数</div>
              <div class="si-mini">原件保留在本机，点击“开始内网处理”后由内网独立 Office 服务转换。</div>
            </div>
          </div>

          <!-- PDF 分页控件（页面预览 n / N） -->
          <div
            v-if="activeSingleFile.ext === 'pdf' && pageCount > 0 && tool.id !== 'blank'"
            class="si-line"
            style="justify-content:center;margin-top:8px"
          >
            <button
              type="button"
              class="si-sm"
              aria-label="上一页"
              :disabled="activePage <= 1"
              @click="activePage -= 1"
            >
              <ToolboxIcon name="chevron-left" />
            </button>
            <span class="si-mini">页面预览　{{ activePage }} / {{ pageCount }}</span>
            <button
              type="button"
              class="si-sm"
              aria-label="下一页"
              :disabled="activePage >= pageCount"
              @click="activePage += 1"
            >
              <ToolboxIcon name="chevron-right" />
            </button>
          </div>

          <!-- 提取与重排：可视页序重排条（与右侧手填输入框双向联动，支持键盘上下/左右调整） -->
          <div v-if="tool.id === 'extract' && pageCount > 0" class="rearrange-bar">
            <div class="si-bar" style="margin-bottom:8px">
              <span class="si-mini">可视页序（当前共 {{ extractOrder.length }} 页）</span>
              <button type="button" class="si-return" style="font-size:12px" @click="resetExtractOrder">恢复原序</button>
            </div>
            <div class="rearrange-list" aria-label="页序重排列表">
              <div
                v-for="(pg, idx) in extractOrder"
                :key="`ord-${idx}-${pg}`"
                class="rearrange-chip"
                :class="{ 'is-active': activePage === pg }"
              >
                <button type="button" class="rearrange-label" @click="activePage = pg">
                  第 {{ pg }} 页
                </button>
                <button
                  type="button"
                  class="si-sm"
                  aria-label="前移一页"
                  :disabled="idx === 0"
                  @click="moveExtractPage(idx, -1)"
                >
                  <ToolboxIcon name="chevron-left" />
                </button>
                <button
                  type="button"
                  class="si-sm"
                  aria-label="后移一页"
                  :disabled="idx === extractOrder.length - 1"
                  @click="moveExtractPage(idx, 1)"
                >
                  <ToolboxIcon name="chevron-right" />
                </button>
                <button
                  type="button"
                  class="si-sm"
                  aria-label="移出该页"
                  :disabled="extractOrder.length <= 1"
                  @click="removeExtractPage(idx)"
                >
                  <ToolboxIcon name="close" />
                </button>
              </div>
            </div>
          </div>
        </template>
      </div>

      <!-- 右侧：处理设置、输出文件与唯一主操作按钮 -->
      <aside class="si-box si-side">
        <div class="si-bar">
          <h2>处理设置</h2>
          <span v-if="tool.engine === 'ocr'" class="si-mini">上限 {{ ocrLimits.max_pages }} 页</span>
        </div>

        <!-- 服务不可用提示与重试 -->
        <div v-if="!availability.available" class="si-warn-box">
          <div>{{ availability.reason }}</div>
          <button type="button" class="si-outline" style="margin-top:8px" @click="loadCapabilities(true)">
            重新检测服务
          </button>
        </div>

        <!-- ========== 各项工具专属参数控件 ========== -->
        <!-- 1. 合并 PDF -->
        <template v-if="tool.id === 'merge'">
          <div>
            <span class="si-label">合并后的纸张</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.merge_page_size === 'keep'" @click="params.merge_page_size = 'keep'">保留原尺寸</button>
              <button type="button" class="si-switch" :aria-pressed="params.merge_page_size === 'a4'" @click="params.merge_page_size = 'a4'">统一 A4</button>
            </div>
          </div>
          <details v-if="params.merge_page_size === 'a4'" class="si-more">
            <summary>更多设置</summary>
            <div class="si-more-body">
              <span class="si-mini">A4 页面方向</span>
              <div class="si-line si-tiny">
                <button type="button" class="si-switch" :aria-pressed="params.merge_orientation === 'auto'" @click="params.merge_orientation = 'auto'">跟随原页</button>
                <button type="button" class="si-switch" :aria-pressed="params.merge_orientation === 'portrait'" @click="params.merge_orientation = 'portrait'">纵向</button>
                <button type="button" class="si-switch" :aria-pressed="params.merge_orientation === 'landscape'" @click="params.merge_orientation = 'landscape'">横向</button>
              </div>
            </div>
          </details>
        </template>

        <!-- 2. 混合文件合并（D3） -->
        <template v-else-if="tool.id === 'mix'">
          <div v-if="availability.partialReason" class="si-warn-box">
            {{ availability.partialReason }}
          </div>
          <div>
            <span class="si-label">合并后的纸张</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.mix_page_size === 'a4'" @click="params.mix_page_size = 'a4'">统一 A4</button>
              <button type="button" class="si-switch" :aria-pressed="params.mix_page_size === 'keep'" @click="params.mix_page_size = 'keep'">保留原尺寸</button>
            </div>
          </div>
          <div>
            <span class="si-label">页码</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="!params.mix_add_page_numbers" @click="params.mix_add_page_numbers = false">不添加</button>
              <button type="button" class="si-switch" :aria-pressed="params.mix_add_page_numbers" @click="params.mix_add_page_numbers = true">从第 1 页开始</button>
            </div>
          </div>
          <details v-if="params.mix_page_size === 'a4'" class="si-more">
            <summary>更多设置</summary>
            <div class="si-more-body">
              <span class="si-mini">A4 页面方向</span>
              <div class="si-line si-tiny">
                <button type="button" class="si-switch" :aria-pressed="params.mix_orientation === 'auto'" @click="params.mix_orientation = 'auto'">跟随原页</button>
                <button type="button" class="si-switch" :aria-pressed="params.mix_orientation === 'portrait'" @click="params.mix_orientation = 'portrait'">纵向</button>
                <button type="button" class="si-switch" :aria-pressed="params.mix_orientation === 'landscape'" @click="params.mix_orientation = 'landscape'">横向</button>
              </div>
            </div>
          </details>
        </template>

        <!-- 3. 拆分 PDF -->
        <template v-else-if="tool.id === 'split'">
          <div>
            <span class="si-label">拆分方式</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.split_mode === 'per_1'" @click="params.split_mode = 'per_1'">每页一份</button>
              <button type="button" class="si-switch" :aria-pressed="params.split_mode === 'per_2'" @click="params.split_mode = 'per_2'">每 2 页一份</button>
              <button type="button" class="si-switch" :aria-pressed="params.split_mode === 'split_points'" @click="params.split_mode = 'split_points'">按页码拆分</button>
            </div>
          </div>
          <div v-if="params.split_mode === 'split_points'">
            <span class="si-label">分割页码（在此页之后断开）</span>
            <input v-model="params.split_points" type="text" class="si-input" placeholder="例如 1 或 2,5" />
          </div>
          <details class="si-more">
            <summary>更多设置</summary>
            <div class="si-more-body">
              <label class="si-check">
                <input
                  type="checkbox"
                  :checked="params.split_mode === 'custom_count'"
                  @change="params.split_mode = ($event.target as HTMLInputElement).checked ? 'custom_count' : 'per_1'"
                />
                <span>自定义每份页数</span>
              </label>
              <input
                v-if="params.split_mode === 'custom_count'"
                v-model.number="params.split_pages_per_file"
                type="number"
                min="1"
                max="200"
                class="si-input"
              />
            </div>
          </details>
        </template>

        <!-- 4. 提取与重排 -->
        <template v-else-if="tool.id === 'extract'">
          <div>
            <span class="si-label">保留的页序</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.extract_preset === '1'" @click="applyExtractPreset('1')">第 1 页</button>
              <button type="button" class="si-switch" :aria-pressed="params.extract_preset === 'reverse'" @click="applyExtractPreset('reverse')">倒序</button>
              <button type="button" class="si-switch" :aria-pressed="params.extract_preset === 'custom'" @click="applyExtractPreset('custom')">自定义页序</button>
            </div>
          </div>
          <div v-if="params.extract_preset === 'custom'">
            <span class="si-label">页码顺序（如 3,1,2 或 1-3,5）</span>
            <input v-model="params.extract_pages" type="text" class="si-input" placeholder="1,3-5" @input="onExtractInputChange" />
          </div>
        </template>

        <!-- 5. 删除页面 -->
        <template v-else-if="tool.id === 'remove'">
          <div>
            <span class="si-label">删除页面</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.remove_preset === 'first'" @click="params.remove_preset = 'first'">第 1 页</button>
              <button type="button" class="si-switch" :aria-pressed="params.remove_preset === 'last'" @click="params.remove_preset = 'last'">最后一页</button>
              <button type="button" class="si-switch" :aria-pressed="params.remove_preset === 'custom'" @click="params.remove_preset = 'custom'">指定页码</button>
            </div>
          </div>
          <div v-if="params.remove_preset === 'custom'">
            <span class="si-label">要删除的页码（如 2,4-5）</span>
            <input v-model="params.remove_pages" type="text" class="si-input" placeholder="2,4-5" />
          </div>
        </template>

        <!-- 6. 旋转 PDF -->
        <template v-else-if="tool.id === 'rotate'">
          <div>
            <span class="si-label">旋转方向</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.angle === 90" @click="params.angle = 90">向右 90°</button>
              <button type="button" class="si-switch" :aria-pressed="params.angle === -90" @click="params.angle = -90">向左 90°</button>
              <button type="button" class="si-switch" :aria-pressed="params.angle === 180" @click="params.angle = 180">旋转 180°</button>
            </div>
          </div>
        </template>

        <!-- 7. 压缩 PDF -->
        <template v-else-if="tool.id === 'compress'">
          <div>
            <span class="si-label">压缩强度</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.optimize_level === 2" @click="params.optimize_level = 2">均衡</button>
              <button type="button" class="si-switch" :aria-pressed="params.optimize_level === 1" @click="params.optimize_level = 1">保留清晰度</button>
              <button type="button" class="si-switch" :aria-pressed="params.optimize_level === 4" @click="params.optimize_level = 4">尽量小</button>
            </div>
          </div>
        </template>

        <!-- 8. 添加页码（M2） -->
        <template v-else-if="tool.id === 'num'">
          <div>
            <span class="si-label">页码位置</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.pn_position === 'bottom_center'" @click="params.pn_position = 'bottom_center'">底部居中</button>
              <button type="button" class="si-switch" :aria-pressed="params.pn_position === 'bottom_right'" @click="params.pn_position = 'bottom_right'">右下角</button>
              <button type="button" class="si-switch" :aria-pressed="params.pn_position === 'bottom_left'" @click="params.pn_position = 'bottom_left'">左下角</button>
            </div>
          </div>
          <div>
            <span class="si-label">起始页码</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.pn_start === 1" @click="params.pn_start = 1">1</button>
              <button type="button" class="si-switch" :aria-pressed="params.pn_start === 2" @click="params.pn_start = 2">2</button>
              <button type="button" class="si-switch" :aria-pressed="params.pn_start === 3" @click="params.pn_start = 3">3</button>
            </div>
          </div>
          <details class="si-more">
            <summary>更多设置</summary>
            <div class="si-more-body">
              <div class="si-bar">
                <span class="si-mini">自定义起始页码</span>
                <input v-model.number="params.pn_start" type="number" min="1" max="9999" class="si-input-inline" aria-label="自定义起始页码" />
              </div>
              <label class="si-check">
                <input v-model="params.pn_skip_first" type="checkbox" />
                <span>跳过封面（第 1 页不编页码）</span>
              </label>
              <div>
                <span class="si-mini">应用页范围（默认 all）</span>
                <input v-model="params.pn_range" type="text" class="si-input" style="margin-top:4px" placeholder="all 或 2-10" />
              </div>
            </div>
          </details>
        </template>

        <!-- 9. 多页合一 -->
        <template v-else-if="tool.id === 'layout'">
          <div>
            <span class="si-label">每张纸放几页</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.pages_per_sheet === 2" @click="params.pages_per_sheet = 2">2 页</button>
              <button type="button" class="si-switch" :aria-pressed="params.pages_per_sheet === 4" @click="params.pages_per_sheet = 4">4 页</button>
            </div>
          </div>
          <details class="si-more">
            <summary>更多设置</summary>
            <div class="si-more-body">
              <label class="si-check">
                <input v-model="params.n_up_border" type="checkbox" />
                <span>为每个缩页添加细边框</span>
              </label>
            </div>
          </details>
        </template>

        <!-- 10. 统一纸张尺寸 -->
        <template v-else-if="tool.id === 'a4'">
          <div>
            <span class="si-label">页面方向</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.a4_orientation === 'auto'" @click="params.a4_orientation = 'auto'">跟随原页</button>
              <button type="button" class="si-switch" :aria-pressed="params.a4_orientation === 'portrait'" @click="params.a4_orientation = 'portrait'">纵向</button>
              <button type="button" class="si-switch" :aria-pressed="params.a4_orientation === 'landscape'" @click="params.a4_orientation = 'landscape'">横向</button>
            </div>
          </div>
        </template>

        <!-- 11. 裁剪页面 -->
        <template v-else-if="tool.id === 'crop'">
          <div>
            <span class="si-label">四边裁剪</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="!params.crop_use_four && params.crop_margin_mm === 5" @click="params.crop_use_four = false; params.crop_margin_mm = 5">5 mm</button>
              <button type="button" class="si-switch" :aria-pressed="!params.crop_use_four && params.crop_margin_mm === 10" @click="params.crop_use_four = false; params.crop_margin_mm = 10">10 mm</button>
              <button type="button" class="si-switch" :aria-pressed="!params.crop_use_four && params.crop_margin_mm === 15" @click="params.crop_use_four = false; params.crop_margin_mm = 15">15 mm</button>
            </div>
          </div>
          <details class="si-more">
            <summary>更多设置</summary>
            <div class="si-more-body">
              <label class="si-check">
                <input v-model="params.crop_use_four" type="checkbox" />
                <span>分别设置上 / 右 / 下 / 左边距（mm）</span>
              </label>
              <div v-if="params.crop_use_four" class="four-grid">
                <label class="si-mini">上 <input v-model.number="params.crop_top_mm" type="number" min="0" max="200" class="si-input" /></label>
                <label class="si-mini">右 <input v-model.number="params.crop_right_mm" type="number" min="0" max="200" class="si-input" /></label>
                <label class="si-mini">下 <input v-model.number="params.crop_bottom_mm" type="number" min="0" max="200" class="si-input" /></label>
                <label class="si-mini">左 <input v-model.number="params.crop_left_mm" type="number" min="0" max="200" class="si-input" /></label>
              </div>
            </div>
          </details>
          <div v-if="!cropOverlay.valid && cropOverlay.error" class="si-error" role="alert">
            {{ cropOverlay.error }}
          </div>
          <div v-else class="si-mini">
            预计保留有效区域：约 {{ cropOverlay.remainingWidthMm }} × {{ cropOverlay.remainingHeightMm }} mm
          </div>
        </template>

        <!-- 12. 去空白页 -->
        <template v-else-if="tool.id === 'blank'">
          <div>
            <span class="si-label">已确认删除的空白页</span>
            <div class="si-explain">
              <template v-if="selectedBlankPages.length">
                将删除第 <strong>{{ selectedBlankPages.join('、') }}</strong> 页（共 {{ selectedBlankPages.length }} 页）。
              </template>
              <template v-else>
                尚未勾选任何页面。请在左侧点击缩略图放大复核，并勾选确认删除的空白页。
              </template>
            </div>
          </div>
        </template>

        <!-- 13. 添加水印 -->
        <template v-else-if="tool.id === 'watermark'">
          <div>
            <span class="si-label">水印类型</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.watermark_type === 'text'" @click="params.watermark_type = 'text'">文字水印</button>
              <button type="button" class="si-switch" :aria-pressed="params.watermark_type === 'image'" @click="params.watermark_type = 'image'">图片水印</button>
            </div>
          </div>
          <div v-if="params.watermark_type === 'text'">
            <span class="si-label">水印文字</span>
            <input v-model="params.watermark_text" type="text" class="si-input" placeholder="内部资料" />
          </div>
          <div v-else>
            <span class="si-label">水印图片</span>
            <button type="button" class="si-outline" style="width:100%" @click="watermarkImageInputRef?.click()">
              {{ watermarkImageFile ? watermarkImageFile.name : '选择 PNG / JPG 图片' }}
            </button>
          </div>
          <details class="si-more">
            <summary>更多设置</summary>
            <div class="si-more-body">
              <div class="si-bar">
                <span class="si-mini">旋转角度 (°)</span>
                <input v-model.number="params.watermark_rotation" type="number" min="-180" max="180" class="si-input-inline" />
              </div>
              <div class="si-bar">
                <span class="si-mini">不透明度 (0.1~1)</span>
                <input v-model.number="params.watermark_opacity" type="number" step="0.05" min="0.1" max="1" class="si-input-inline" />
              </div>
              <div v-if="params.watermark_type === 'text'" class="si-bar">
                <span class="si-mini">字号</span>
                <input v-model.number="params.watermark_font_size" type="number" min="8" max="96" class="si-input-inline" />
              </div>
            </div>
          </details>
        </template>

        <!-- 14. 提取图片 -->
        <template v-else-if="tool.id === 'images'">
          <div>
            <span class="si-label">输出格式</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.image_format === 'png'" @click="params.image_format = 'png'">PNG</button>
              <button type="button" class="si-switch" :aria-pressed="params.image_format === 'jpg'" @click="params.image_format = 'jpg'">JPG</button>
            </div>
          </div>
        </template>

        <!-- 15. 套用底板 -->
        <template v-else-if="tool.id === 'overlay'">
          <div>
            <span class="si-label">模板位置</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.overlay_position === 'background'" @click="params.overlay_position = 'background'">置于正文下方</button>
              <button type="button" class="si-switch" :aria-pressed="params.overlay_position === 'foreground'" @click="params.overlay_position = 'foreground'">置于正文上方</button>
            </div>
          </div>
          <details class="si-more">
            <summary>更多设置</summary>
            <div class="si-more-body">
              <span class="si-mini">多页对应方式</span>
              <div class="si-line si-tiny">
                <button type="button" class="si-switch" :aria-pressed="params.overlay_repeat === 'repeat'" @click="params.overlay_repeat = 'repeat'">单页模板重复</button>
                <button type="button" class="si-switch" :aria-pressed="params.overlay_repeat === 'match'" @click="params.overlay_repeat = 'match'">等页逐页对应</button>
              </div>
            </div>
          </details>
        </template>

        <!-- 16. PDF 扁平化 -->
        <template v-else-if="tool.id === 'flat'">
          <div>
            <span class="si-label">处理范围</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.flatten_scope === 'forms'" @click="params.flatten_scope = 'forms'">仅表单</button>
              <button type="button" class="si-switch" :aria-pressed="params.flatten_scope === 'all'" @click="params.flatten_scope = 'all'">整页</button>
            </div>
          </div>
        </template>

        <!-- 17. 文档属性 -->
        <template v-else-if="tool.id === 'meta'">
          <div>
            <span class="si-label">文档属性</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.meta_mode === 'clear'" @click="params.meta_mode = 'clear'">清除作者等信息</button>
              <button type="button" class="si-switch" :aria-pressed="params.meta_mode === 'edit'" @click="params.meta_mode = 'edit'">修改标题</button>
            </div>
          </div>
          <template v-if="params.meta_mode === 'edit'">
            <div>
              <span class="si-label">标题</span>
              <input v-model="params.meta_title" type="text" class="si-input" placeholder="输入文档标题" />
            </div>
            <details class="si-more">
              <summary>更多设置</summary>
              <div class="si-more-body">
                <input v-model="params.meta_author" type="text" class="si-input" placeholder="作者" />
                <input v-model="params.meta_subject" type="text" class="si-input" placeholder="主题" />
                <input v-model="params.meta_keywords" type="text" class="si-input" placeholder="关键词" />
              </div>
            </details>
          </template>
        </template>

        <!-- 18. PDF 加密 -->
        <template v-else-if="tool.id === 'lock'">
          <div>
            <span class="si-label">打开口令</span>
            <input v-model="password" type="password" autocomplete="new-password" class="si-input" placeholder="输入打开口令" />
          </div>
          <details class="si-more">
            <summary>更多设置</summary>
            <div class="si-more-body">
              <input v-model="ownerPassword" type="password" autocomplete="new-password" class="si-input" placeholder="权限口令（可选）" />
              <label class="si-check"><input v-model="params.can_print" type="checkbox" /><span>允许打印</span></label>
              <label class="si-check"><input v-model="params.can_copy" type="checkbox" /><span>允许复制文字</span></label>
              <label class="si-check"><input v-model="params.can_modify" type="checkbox" /><span>允许修改</span></label>
            </div>
          </details>
        </template>

        <!-- 19. PDF 解密 -->
        <template v-else-if="tool.id === 'unlock'">
          <div>
            <span class="si-label">打开口令</span>
            <input v-model="password" type="password" autocomplete="off" class="si-input" placeholder="输入本人已知打开口令" />
          </div>
        </template>

        <!-- 20. Word 转 PDF -->
        <template v-else-if="tool.id === 'word'">
          <div>
            <span class="si-label">导出范围</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.word_range_mode === 'all'" @click="params.word_range_mode = 'all'">全部页面</button>
              <button type="button" class="si-switch" :aria-pressed="params.word_range_mode === 'custom'" @click="params.word_range_mode = 'custom'">指定页码</button>
            </div>
          </div>
          <div v-if="params.word_range_mode === 'custom'">
            <input v-model="params.word_page_numbers" type="text" class="si-input" placeholder="例如 1-3" />
          </div>
        </template>

        <!-- 21. Excel 转 PDF -->
        <template v-else-if="tool.id === 'excel'">
          <div>
            <span class="si-label">打印方式</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="!params.excel_fit_width" @click="params.excel_fit_width = false">原打印设置</button>
              <button type="button" class="si-switch" :aria-pressed="params.excel_fit_width" @click="params.excel_fit_width = true">每表一页宽</button>
            </div>
          </div>
        </template>

        <!-- 22. PPT 转 PDF -->
        <template v-else-if="tool.id === 'ppt'">
          <div>
            <span class="si-label">导出范围</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.ppt_range_mode === 'all'" @click="params.ppt_range_mode = 'all'">全部幻灯片</button>
              <button type="button" class="si-switch" :aria-pressed="params.ppt_range_mode === 'custom'" @click="params.ppt_range_mode = 'custom'">指定页段</button>
            </div>
          </div>
          <div v-if="params.ppt_range_mode === 'custom'">
            <input v-model="params.ppt_page_numbers" type="text" class="si-input" placeholder="例如 1-5" />
          </div>
        </template>

        <!-- 23. 批量转 PDF -->
        <template v-else-if="tool.id === 'batch'">
          <div>
            <span class="si-label">打包方式</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" aria-pressed="true">按原顺序编号</button>
            </div>
          </div>
        </template>

        <!-- 24. 图片转 PDF -->
        <template v-else-if="tool.id === 'photo'">
          <div>
            <span class="si-label">图片排版</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.fit_option === 'maintainAspectRatio'" @click="params.fit_option = 'maintainAspectRatio'">适合 A4</button>
              <button type="button" class="si-switch" :aria-pressed="params.fit_option === 'fitDocumentToImage'" @click="params.fit_option = 'fitDocumentToImage'">原图尺寸</button>
            </div>
          </div>
        </template>

        <!-- 25. PDF 转图片 -->
        <template v-else-if="tool.id === 'raster'">
          <div>
            <span class="si-label">图片格式</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.raster_format === 'png'" @click="params.raster_format = 'png'">PNG</button>
              <button type="button" class="si-switch" :aria-pressed="params.raster_format === 'jpeg'" @click="params.raster_format = 'jpeg'">JPG</button>
            </div>
          </div>
          <details class="si-more">
            <summary>更多设置</summary>
            <div class="si-more-body">
              <div class="si-bar">
                <span class="si-mini">分辨率 (DPI)</span>
                <select v-model.number="params.raster_dpi" class="si-input-inline" style="width:100px">
                  <option :value="100">100</option>
                  <option :value="150">150</option>
                  <option :value="200">200</option>
                  <option :value="300">300</option>
                </select>
              </div>
            </div>
          </details>
        </template>

        <!-- 26/27. DOC->DOCX / XLS->XLSX -->
        <template v-else-if="tool.id === 'oldword' || tool.id === 'oldxls'">
          <div>
            <span class="si-label">输出格式</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" aria-pressed="true">{{ tool.outputLabel }}</button>
            </div>
          </div>
        </template>

        <!-- 28. 扫描件转文字 -->
        <template v-else-if="tool.id === 'ocr'">
          <div>
            <span class="si-label">保留排版</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.ocr_layout === 'paragraph'" @click="params.ocr_layout = 'paragraph'">按段落</button>
              <button type="button" class="si-switch" :aria-pressed="params.ocr_layout === 'line'" @click="params.ocr_layout = 'line'">按行</button>
            </div>
          </div>
        </template>

        <!-- 29. 可搜索 PDF -->
        <template v-else-if="tool.id === 'search'">
          <div>
            <span class="si-label">识别范围</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" aria-pressed="true">自动识别扫描页</button>
            </div>
          </div>
        </template>

        <!-- 30/32. PDF/图片转 Word -->
        <template v-else-if="tool.id === 'toword' || tool.id === 'picword'">
          <div>
            <span class="si-label">导出内容</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.docx_content_mode === 'text_and_tables'" @click="params.docx_content_mode = 'text_and_tables'">文字和表格</button>
              <button type="button" class="si-switch" :aria-pressed="params.docx_content_mode === 'text_only'" @click="params.docx_content_mode = 'text_only'">仅正文</button>
            </div>
          </div>
        </template>

        <!-- 31/33. PDF/图片转 Excel -->
        <template v-else-if="tool.id === 'toxls' || tool.id === 'picxls'">
          <div>
            <span class="si-label">工作表划分</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.xlsx_sheet_mode === 'by_table'" @click="params.xlsx_sheet_mode = 'by_table'">按表格</button>
              <button type="button" class="si-switch" :aria-pressed="params.xlsx_sheet_mode === 'by_page'" @click="params.xlsx_sheet_mode = 'by_page'">
                {{ tool.id === 'picxls' ? '合在一张表' : '按页面' }}
              </button>
            </div>
          </div>
        </template>

        <!-- 34. 批量提取文字 -->
        <template v-else-if="tool.id === 'extractall'">
          <div>
            <span class="si-label">提取范围</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.text_batch_ocr" @click="params.text_batch_ocr = true">含扫描页</button>
              <button type="button" class="si-switch" :aria-pressed="!params.text_batch_ocr" @click="params.text_batch_ocr = false">仅现有文字</button>
            </div>
          </div>
        </template>

        <!-- 35. PDF 转文本 -->
        <template v-else-if="tool.id === 'txt'">
          <div>
            <span class="si-label">导出范围</span>
            <div class="si-line si-tiny">
              <button type="button" class="si-switch" :aria-pressed="params.pdf_text_mode === 'all'" @click="params.pdf_text_mode = 'all'">全部页面</button>
              <button type="button" class="si-switch" :aria-pressed="params.pdf_text_mode === 'custom'" @click="params.pdf_text_mode = 'custom'">指定页码</button>
            </div>
          </div>
          <div v-if="params.pdf_text_mode === 'custom'">
            <input v-model="params.pdf_text_range" type="text" class="si-input" placeholder="例如 1-2" />
          </div>
        </template>

        <!-- 说明区块 -->
        <div v-if="explainText" class="si-explain">{{ explainText }}</div>

        <!-- 实时校验错误 -->
        <div v-if="errorMessage" class="si-error" role="alert">{{ errorMessage }}</div>

        <!-- 输出文件与唯一主按钮 -->
        <section>
          <div class="si-bar">
            <b>输出文件</b>
            <span class="si-mini">{{ outputSummaryBadge }}</span>
          </div>
          <div style="overflow-wrap:anywhere;margin:5px 0 15px" class="si-mini">
            {{ computedOutputFilename }}
          </div>
          <button
            type="button"
            class="si-action"
            :disabled="submitting || !availability.available || workFiles.length < tool.minFiles || (tool.id === 'blank' && selectedBlankPages.length === 0) || (tool.id === 'crop' && !cropOverlay.valid)"
            @click="startProcessing"
          >
            <ToolboxIcon name="server" />{{ submitting ? '正在提交…' : '开始内网处理' }}
          </button>
          <div class="si-note">
            <ToolboxIcon name="clock" />确认后上传，下载即删，最多保留 {{ ttlMinutesText }}。
          </div>
        </section>
      </aside>
    </div>

    <!-- 去空白页放大复核弹窗 -->
    <div v-if="zoomModalPage !== null" class="zoom-backdrop" @click.self="zoomModalPage = null">
      <div class="si-box zoom-dialog">
        <div class="si-bar" style="margin-bottom:12px">
          <h2>第 {{ zoomModalPage }} 页放大复核</h2>
          <button type="button" class="si-sm" aria-label="关闭" @click="zoomModalPage = null">
            <ToolboxIcon name="close" />
          </button>
        </div>
        <img v-if="zoomModalUrl" :src="zoomModalUrl" :alt="`第 ${zoomModalPage} 页放大图`" class="zoom-img" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.pdf-preview-wrap {
  width: 100%;
  display: grid;
  place-items: center;
}
.pdf-canvas-shell {
  position: relative;
  display: inline-block;
  background: var(--paper);
  box-shadow: 0 2px 8px rgba(20, 42, 68, 0.14);
  border-radius: 2px;
  max-width: 100%;
  transition: transform 0.2s ease;
}
.pdf-canvas {
  display: block;
  max-width: 100%;
  max-height: 430px;
  width: auto;
  height: auto;
}
.pn-overlay {
  position: absolute;
  bottom: 8px;
  left: 10%;
  right: 10%;
  color: var(--accent);
  font-size: 13px;
  font-weight: 600;
  pointer-events: none;
}
.pn-overlay.pos-bottom_center { text-align: center; }
.pn-overlay.pos-bottom_right { text-align: right; }
.pn-overlay.pos-bottom_left { text-align: left; }
.wm-overlay {
  position: absolute;
  left: 50%;
  top: 50%;
  font-size: 24px;
  font-weight: 700;
  white-space: nowrap;
  pointer-events: none;
}
.crop-overlay {
  position: absolute;
  border: 2px dashed var(--brand);
  pointer-events: none;
}
.crop-overlay.is-invalid {
  border-color: var(--red);
  background: rgba(204, 61, 72, 0.08);
}
.rearrange-bar {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px solid var(--line);
}
.rearrange-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.rearrange-chip {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px 4px 2px 8px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--bg);
  font-size: 12px;
}
.rearrange-chip.is-active {
  border-color: var(--brand);
  background: var(--wash);
}
.rearrange-label {
  font-size: 12px;
  font-weight: 500;
  padding: 2px 4px;
}
@container (max-width: 690px) {
  .pdf-canvas-shell {
    width: 217px;
    min-height: 285px;
    display: grid;
    place-items: center;
  }
  .pdf-canvas {
    max-width: 217px;
    max-height: 285px;
  }
}
.img-preview {
  max-width: 100%;
  max-height: 400px;
  border-radius: 6px;
  box-shadow: 0 2px 8px rgba(20, 42, 68, 0.12);
}
.office-info-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  padding: 28px 20px;
  text-align: center;
  max-width: 360px;
}
.four-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}
.blank-grid {
  width: 100%;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(128px, 1fr));
  gap: 10px;
  padding: 4px;
}
.blank-card {
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.blank-card.is-checked {
  border-color: var(--brand);
  background: var(--wash);
}
.blank-thumb-btn {
  width: 100%;
  border-radius: 6px;
  overflow: hidden;
  border: 1px solid var(--line);
  background: var(--paper);
}
.blank-thumb-btn img {
  width: 100%;
  display: block;
}
.zoom-backdrop {
  position: fixed;
  inset: 0;
  background: rgba(20, 36, 57, 0.45);
  display: grid;
  place-items: center;
  z-index: 40;
  padding: 20px;
}
.zoom-dialog {
  max-width: 680px;
  width: 100%;
  max-height: 90vh;
  overflow: auto;
}
.zoom-img {
  width: 100%;
  display: block;
  border: 1px solid var(--line);
}
</style>
