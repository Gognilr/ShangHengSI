<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import {
  ArrowDown,
  ArrowLeft,
  ArrowUp,
  Download,
  Eraser,
  FilePlus2,
  Lock,
  Play,
  Server,
  Trash2,
  XCircle,
} from '@lucide/vue'
import type { PDFDocumentProxy } from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import SiNotice from '@/components/ui/SiNotice.vue'
import FilePicker from '../components/FilePicker.vue'
import {
  cancelPdfJob,
  createPdfJob,
  downloadPdfJobResult,
  formatBytes,
  getPdfJob,
  ToolboxApiError,
  uploadPdfJobInput,
  type PdfOperationCode,
  type ToolboxJob,
} from '../api/toolbox'
import { useToolboxState } from '../composables/useToolboxState'
import { saveBlob } from '../shims/save'
import { getFileExtension } from '../utils/fileRouting'

const props = defineProps<{
  initialFiles?: File[]
}>()

const emit = defineEmits<{
  back: []
  switchToInvoice: [files: File[]]
}>()

const { capabilities, state } = useToolboxState()

interface LocalFileItem {
  id: string
  file: File
  kind: 'pdf' | 'image'
  previewUrl?: string
}

interface PageThumb {
  page: number
  dataUrl: string
}

const files = ref<LocalFileItem[]>([])
const activeFileId = ref<string>('')
const activePage = ref<number>(1)
const pageCount = ref<number>(0)
const thumbs = ref<PageThumb[]>([])
const previewCanvas = ref<HTMLCanvasElement>()
const previewLoading = ref(false)
const previewError = ref('')
const watermarkImageFile = shallowRef<File | null>(null)
const watermarkImageUrl = ref<string>('')
const pickerRef = ref<InstanceType<typeof FilePicker>>()

const operation = ref<PdfOperationCode>('merge')
const params = reactive({
  page_numbers: '1-2',
  angle: 90 as 90 | 180 | 270 | -90,
  pages_per_file: 2,
  optimize_level: 2,
  watermark_type: 'text' as 'text' | 'image',
  watermark_text: '内部参考',
  font_size: 28,
  rotation: 45,
  opacity: 0.35,
  color: '#666666',
  width_spacer: 60,
  height_spacer: 60,
  can_print: true,
  can_copy: false,
  can_modify: false,
  image_format: 'png' as 'png' | 'jpeg',
  dpi: 150,
  fit_option: 'maintainAspectRatio',
})

// 口令仅驻留当次组件内存，提交或清空立即置空，绝不落盘或进 URL
const password = ref('')
const ownerPassword = ref('')

// 任务状态（jobToken 仅驻留内存）
const currentJob = ref<ToolboxJob | null>(null)
const jobToken = ref<string>('')
const submitting = ref(false)
const downloading = ref(false)
const errorMessage = ref('')
const statusNotice = ref('')
const nowTick = ref(Date.now())

let activePdfDoc: PDFDocumentProxy | null = null
let activePdfTask: { destroy(): Promise<void> } | null = null
let previewSeq = 0
let pollTimer: ReturnType<typeof setTimeout> | undefined
let countdownTimer: ReturnType<typeof setInterval> | undefined
let activeAbort: AbortController | null = null
let fileSeq = 0

const pdfLimits = computed(() => capabilities.value.limits.pdf)
const pdfAvailable = computed(() => capabilities.value.service.pdf_available)
const operations = computed(() => capabilities.value.operations)
const currentSpec = computed(
  () => operations.value.find(op => op.code === operation.value) ?? operations.value[0],
)
const activeFile = computed(() => files.value.find(item => item.id === activeFileId.value) ?? files.value[0] ?? null)
const totalFileBytes = computed(() => files.value.reduce((sum, item) => sum + item.file.size, 0))
const isJobActive = computed(() => {
  const st = currentJob.value?.status
  return st === 'waiting' || st === 'upload_ready' || st === 'processing'
})
const resultSecondsLeft = computed(() => {
  const exp = currentJob.value?.result_expires_at
  if (!exp || currentJob.value?.status !== 'ready') return 0
  return Math.max(0, Math.floor((Date.parse(exp) - nowTick.value) / 1000))
})

const acceptAttr = computed(() => {
  if (currentSpec.value?.input_kind === 'image') return '.jpg,.jpeg,.png'
  return '.pdf,.jpg,.jpeg,.png'
})

const invoiceCandidateFiles = computed(() => files.value.map(f => f.file))

function formatCountdown(seconds: number): string {
  const m = Math.floor(seconds / 60)
  const s = seconds % 60
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
}

function stopPoll() {
  if (pollTimer) {
    clearTimeout(pollTimer)
    pollTimer = undefined
  }
}

async function releasePdfDoc() {
  activePdfDoc = null
  if (activePdfTask) {
    const task = activePdfTask
    activePdfTask = null
    try {
      await task.destroy()
    } catch {
      /* ignore */
    }
  }
  thumbs.value = []
  pageCount.value = 0
}

function releaseWatermarkImage() {
  if (watermarkImageUrl.value) {
    URL.revokeObjectURL(watermarkImageUrl.value)
    watermarkImageUrl.value = ''
  }
  watermarkImageFile.value = null
}

function addFiles(incoming: File[]) {
  errorMessage.value = ''
  statusNotice.value = ''
  const limits = pdfLimits.value
  const added: LocalFileItem[] = []

  for (const file of incoming) {
    const ext = getFileExtension(file.name)
    const isPdf = ext === 'pdf'
    const isImage = ext === 'jpg' || ext === 'jpeg' || ext === 'png'
    if (!isPdf && !isImage) {
      errorMessage.value = `“${file.name}”不是 PDF 或 JPG/PNG 图片。`
      continue
    }
    if (file.size > limits.max_single_file_bytes) {
      errorMessage.value = `“${file.name}”超过单件上限 ${formatBytes(limits.max_single_file_bytes)}。`
      continue
    }
    if (files.value.length + added.length >= limits.max_batch_files) {
      errorMessage.value = `单批最多支持 ${limits.max_batch_files} 个文件。`
      break
    }
    const nextTotal = totalFileBytes.value + added.reduce((s, x) => s + x.file.size, 0) + file.size
    if (nextTotal > limits.max_batch_bytes) {
      errorMessage.value = `单批总大小不能超过 ${formatBytes(limits.max_batch_bytes)}。`
      break
    }
    added.push({
      id: `f-${++fileSeq}`,
      file,
      kind: isPdf ? 'pdf' : 'image',
      previewUrl: isImage ? URL.createObjectURL(file) : undefined,
    })
  }

  if (!added.length) return
  files.value = [...files.value, ...added]

  // 根据文件类型智能设定默认操作（绝不自动上传）
  const allImages = files.value.every(item => item.kind === 'image')
  if (allImages) {
    operation.value = 'img_to_pdf'
  } else if (files.value.filter(i => i.kind === 'pdf').length >= 2 && operation.value !== 'merge') {
    operation.value = 'merge'
  } else if (files.value.length === 1 && files.value[0].kind === 'pdf' && operation.value === 'merge') {
    operation.value = 'compress'
  }

  if (!activeFileId.value) {
    activeFileId.value = files.value[0].id
  }
}

function moveFile(index: number, delta: -1 | 1) {
  const target = index + delta
  if (target < 0 || target >= files.value.length) return
  const next = [...files.value]
  const [item] = next.splice(index, 1)
  next.splice(target, 0, item)
  files.value = next
}

function removeFile(index: number) {
  const [removed] = files.value.splice(index, 1)
  if (removed?.previewUrl) URL.revokeObjectURL(removed.previewUrl)
  if (activeFileId.value === removed?.id) {
    activeFileId.value = files.value[0]?.id ?? ''
  }
}

function onWatermarkImagePick(event: Event) {
  const input = event.target as HTMLInputElement
  const picked = input.files?.[0]
  input.value = ''
  releaseWatermarkImage()
  if (!picked) return
  const ext = getFileExtension(picked.name)
  if (ext !== 'png' && ext !== 'jpg' && ext !== 'jpeg') {
    errorMessage.value = '图片水印仅支持 PNG 或 JPG 格式。'
    return
  }
  watermarkImageFile.value = picked
  watermarkImageUrl.value = URL.createObjectURL(picked)
}

async function loadActiveFilePreview() {
  const seq = ++previewSeq
  previewError.value = ''
  await releasePdfDoc()
  const item = activeFile.value
  if (!item || item.kind !== 'pdf') return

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
    activePage.value = 1
    await renderMainPage(1, seq)
    void renderThumbnails(doc, seq)
  } catch (err) {
    if (seq !== previewSeq) return
    const msg = err instanceof Error ? err.message.toLowerCase() : ''
    if (msg.includes('password')) {
      previewError.value = '该 PDF 已加密，本机暂不预览内容；如需解密请在右侧选择“PDF 解密”并输入本人已知口令。'
    } else {
      previewError.value = '本机预览读取失败，请确认文件为有效 PDF。'
    }
  } finally {
    if (seq === previewSeq) previewLoading.value = false
  }
}

async function renderMainPage(pageNo: number, seq = previewSeq) {
  if (!activePdfDoc || !previewCanvas.value) return
  try {
    const page = await activePdfDoc.getPage(pageNo)
    if (seq !== previewSeq) return
    const viewport = page.getViewport({ scale: 1.25 })
    const canvas = previewCanvas.value
    canvas.width = Math.ceil(viewport.width)
    canvas.height = Math.ceil(viewport.height)
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    ctx.fillStyle = '#FFFFFF'
    ctx.fillRect(0, 0, canvas.width, canvas.height)
    await page.render({ canvas, viewport }).promise
  } catch {
    /* ignore cancelled render */
  }
}

async function renderThumbnails(doc: PDFDocumentProxy, seq: number) {
  const maxThumbs = Math.min(doc.numPages, 24)
  const list: PageThumb[] = []
  for (let p = 1; p <= maxThumbs; p++) {
    if (seq !== previewSeq) return
    try {
      const page = await doc.getPage(p)
      const viewport = page.getViewport({ scale: 0.22 })
      const c = document.createElement('canvas')
      c.width = Math.max(1, Math.ceil(viewport.width))
      c.height = Math.max(1, Math.ceil(viewport.height))
      await page.render({ canvas: c, viewport }).promise
      list.push({ page: p, dataUrl: c.toDataURL('image/png') })
      c.width = 0
      c.height = 0
    } catch {
      /* skip single thumb error */
    }
  }
  if (seq === previewSeq) thumbs.value = list
}

function appendPageToSpec(pageNo: number) {
  const cur = params.page_numbers.trim()
  params.page_numbers = cur ? `${cur},${pageNo}` : String(pageNo)
}

function buildUploadBundle(): { uploadFiles: File[]; payloadParams: Record<string, unknown>; secrets?: { password?: string; owner_password?: string } } {
  const spec = currentSpec.value
  if (!spec) throw new Error('请选择有效的 PDF 操作。')

  if (spec.input_kind === 'image') {
    const imgs = files.value.filter(i => i.kind === 'image').map(i => i.file)
    if (imgs.length < spec.min_files) throw new Error('请至少选择 1 张 JPG 或 PNG 图片。')
    return {
      uploadFiles: imgs,
      payloadParams: { fit_option: params.fit_option },
    }
  }

  const pdfs = files.value.filter(i => i.kind === 'pdf').map(i => i.file)
  if (pdfs.length < spec.min_files) {
    throw new Error(spec.min_files > 1 ? `此操作至少需要 ${spec.min_files} 个 PDF 文件。` : '请先选择 1 个 PDF 文件。')
  }

  const targetFiles = spec.max_files === 1 ? [activeFile.value?.kind === 'pdf' ? activeFile.value.file : pdfs[0]] : pdfs

  if (operation.value === 'watermark') {
    if (params.watermark_type === 'image') {
      if (!watermarkImageFile.value) throw new Error('请选择水印图片（PNG 或 JPG）。')
      return {
        uploadFiles: [targetFiles[0], watermarkImageFile.value],
        payloadParams: {
          watermark_type: 'image',
          rotation: params.rotation,
          opacity: params.opacity,
          width_spacer: params.width_spacer,
          height_spacer: params.height_spacer,
        },
      }
    }
    if (!params.watermark_text.trim()) throw new Error('请输入水印文字。')
    return {
      uploadFiles: [targetFiles[0]],
      payloadParams: {
        watermark_type: 'text',
        watermark_text: params.watermark_text.trim(),
        font_size: params.font_size,
        rotation: params.rotation,
        opacity: params.opacity,
        color: params.color,
        width_spacer: params.width_spacer,
        height_spacer: params.height_spacer,
      },
    }
  }

  if (operation.value === 'add_password') {
    if (!password.value) throw new Error('请输入加密口令。')
    return {
      uploadFiles: [targetFiles[0]],
      payloadParams: {
        can_print: params.can_print,
        can_copy: params.can_copy,
        can_modify: params.can_modify,
      },
      secrets: {
        password: password.value,
        owner_password: ownerPassword.value || undefined,
      },
    }
  }

  if (operation.value === 'remove_password') {
    if (!password.value) throw new Error('请输入本人已知的 PDF 打开口令。')
    return {
      uploadFiles: [targetFiles[0]],
      payloadParams: {},
      secrets: { password: password.value },
    }
  }

  if (operation.value === 'rearrange' || operation.value === 'remove_pages' || operation.value === 'split_pages') {
    if (!params.page_numbers.trim()) throw new Error('请填写页码范围，例如 1,3-5。')
    return {
      uploadFiles: [targetFiles[0]],
      payloadParams: { page_numbers: params.page_numbers.trim() },
    }
  }

  if (operation.value === 'rotate') {
    return {
      uploadFiles: [targetFiles[0]],
      payloadParams: { angle: params.angle },
    }
  }

  if (operation.value === 'split_by_count') {
    return {
      uploadFiles: [targetFiles[0]],
      payloadParams: { pages_per_file: params.pages_per_file },
    }
  }

  if (operation.value === 'compress') {
    return {
      uploadFiles: [targetFiles[0]],
      payloadParams: { optimize_level: params.optimize_level },
    }
  }

  if (operation.value === 'pdf_to_img') {
    return {
      uploadFiles: [targetFiles[0]],
      payloadParams: { image_format: params.image_format, dpi: params.dpi },
    }
  }

  return { uploadFiles: targetFiles, payloadParams: {} }
}

async function startProcessing() {
  if (submitting.value || isJobActive.value) return
  if (!pdfAvailable.value) {
    errorMessage.value = capabilities.value.service.pdf_unavailable_reason || 'PDF 内网处理暂不可用。'
    return
  }

  errorMessage.value = ''
  statusNotice.value = ''

  let bundle: ReturnType<typeof buildUploadBundle>
  try {
    bundle = buildUploadBundle()
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : '请检查文件与参数设置。'
    return
  }

  // 若已有旧待取任务，先主动清理
  if (currentJob.value && jobToken.value && currentJob.value.status === 'ready') {
    await cancelPdfJob(currentJob.value.job_id, jobToken.value).catch(() => null)
  }

  submitting.value = true
  activeAbort = new AbortController()
  const signal = activeAbort.signal

  try {
    const estimateBytes = bundle.uploadFiles.reduce((sum, f) => sum + f.size, 0)
    const created = await createPdfJob(
      {
        operation: operation.value,
        file_count: bundle.uploadFiles.length,
        total_bytes_estimate: Math.max(1, estimateBytes),
      },
      signal,
    )
    currentJob.value = created
    jobToken.value = created.job_token || ''

    if (created.status === 'waiting') {
      statusNotice.value = `当前排队第 ${created.queue_position ?? 1} 位，取得上传位后将自动上传处理。`
      schedulePoll(bundle)
    } else if (created.status === 'upload_ready') {
      await uploadAndPoll(created.job_id, jobToken.value, bundle, signal)
    }
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') return
    errorMessage.value = err instanceof ToolboxApiError ? err.message : '提交内网处理失败，请稍后重试。'
  } finally {
    submitting.value = false
  }
}

async function uploadAndPoll(
  jobId: string,
  token: string,
  bundle: ReturnType<typeof buildUploadBundle>,
  signal?: AbortSignal,
) {
  try {
    const updated = await uploadPdfJobInput(jobId, token, bundle.uploadFiles, bundle.payloadParams, bundle.secrets, signal)
    // 上传完毕立即清除内存中的明文口令
    password.value = ''
    ownerPassword.value = ''
    currentJob.value = updated
    if (updated.status === 'processing' || updated.status === 'waiting') {
      schedulePoll(null)
    } else if (updated.status === 'ready') {
      statusNotice.value = '处理已完成，请在倒计时结束前下载结果（下载后服务器立即销毁）。'
    } else if (updated.status === 'failed') {
      errorMessage.value = updated.error?.message || 'PDF 处理未能完成。'
    }
  } catch (err) {
    password.value = ''
    ownerPassword.value = ''
    if (err instanceof DOMException && err.name === 'AbortError') return
    errorMessage.value = err instanceof ToolboxApiError ? err.message : '上传处理失败，请重试。'
    currentJob.value = null
    jobToken.value = ''
  }
}

function schedulePoll(pendingBundle: ReturnType<typeof buildUploadBundle> | null) {
  stopPoll()
  pollTimer = setTimeout(async () => {
    const job = currentJob.value
    const token = jobToken.value
    if (!job || !token) return
    try {
      const fresh = await getPdfJob(job.job_id, token)
      currentJob.value = fresh
      if (fresh.status === 'upload_ready' && pendingBundle) {
        await uploadAndPoll(fresh.job_id, token, pendingBundle, activeAbort?.signal)
        return
      }
      if (fresh.status === 'waiting' || fresh.status === 'processing') {
        schedulePoll(pendingBundle)
        return
      }
      if (fresh.status === 'ready') {
        statusNotice.value = '处理已完成，请在倒计时结束前下载结果（下载后服务器立即销毁）。'
      } else if (fresh.status === 'failed') {
        errorMessage.value = fresh.error?.message || '处理失败，请检查文件或参数后重试。'
      } else if (fresh.status === 'expired') {
        errorMessage.value = '任务已过期并自动清理，请重新提交。'
      }
    } catch (err) {
      if (err instanceof ToolboxApiError && err.status === 404) {
        errorMessage.value = '任务已过期或已被清理，请重新选择处理。'
        currentJob.value = null
        jobToken.value = ''
        return
      }
      schedulePoll(pendingBundle)
    }
  }, 1000)
}

async function handleCancelJob() {
  stopPoll()
  activeAbort?.abort()
  activeAbort = null
  const job = currentJob.value
  const token = jobToken.value
  currentJob.value = null
  jobToken.value = ''
  password.value = ''
  ownerPassword.value = ''
  if (job && token) {
    await cancelPdfJob(job.job_id, token).catch(() => null)
  }
  statusNotice.value = '已取消当前任务并通知服务器清理临时文件。'
}

async function handleDownloadResult() {
  const job = currentJob.value
  const token = jobToken.value
  if (!job || !token || job.status !== 'ready' || downloading.value) return
  downloading.value = true
  errorMessage.value = ''
  try {
    const { blob, filename } = await downloadPdfJobResult(job.job_id, token)
    await saveBlob(blob, filename)
    currentJob.value = null
    jobToken.value = ''
    statusNotice.value = `已开始下载“${filename}”（原件未覆盖；服务器端临时结果已立即销毁）。`
  } catch (err) {
    errorMessage.value = err instanceof ToolboxApiError ? err.message : '下载结果失败或结果已过期，请重新处理。'
    currentJob.value = null
    jobToken.value = ''
  } finally {
    downloading.value = false
  }
}

async function clearWorkspace() {
  await handleCancelJob()
  for (const item of files.value) {
    if (item.previewUrl) URL.revokeObjectURL(item.previewUrl)
  }
  files.value = []
  activeFileId.value = ''
  releaseWatermarkImage()
  await releasePdfDoc()
  errorMessage.value = ''
  statusNotice.value = ''
}

async function handleBack() {
  await clearWorkspace()
  emit('back')
}

watch(activeFile, () => {
  void loadActiveFilePreview()
})

watch(activePage, next => {
  if (activePdfDoc && next >= 1 && next <= pageCount.value) {
    void renderMainPage(next)
  }
})

watch(() => state.clearVersion, () => {
  void clearWorkspace()
})

onMounted(() => {
  countdownTimer = setInterval(() => {
    nowTick.value = Date.now()
  }, 1000)
  if (props.initialFiles?.length) {
    addFiles(props.initialFiles)
  }
})

onBeforeUnmount(() => {
  if (countdownTimer) clearInterval(countdownTimer)
  void clearWorkspace()
})
</script>

<template>
  <section class="pdf-work">
    <header class="work-bar">
      <div class="bar-left">
        <button type="button" class="tb-btn tb-btn-sm" @click="handleBack">
          <ArrowLeft :size="15" />返回首页
        </button>
        <h1>PDF 工具</h1>
        <span class="tb-pill tb-pill-lan"><Server :size="12" />内网临时处理 · 下完即删</span>
      </div>
      <div class="bar-right">
        <button
          v-if="files.length"
          type="button"
          class="tb-btn tb-btn-sm"
          @click="emit('switchToInvoice', invoiceCandidateFiles)"
        >
          改用发票打印（仅本机）
        </button>
        <button
          type="button"
          class="tb-btn tb-btn-sm"
          :disabled="isJobActive"
          @click="pickerRef?.openPicker()"
        >
          <FilePlus2 :size="15" />添加文件
        </button>
        <button
          type="button"
          class="tb-btn tb-btn-sm"
          :disabled="!files.length && !currentJob"
          @click="clearWorkspace"
        >
          <Eraser :size="15" />清空本次文件
        </button>
      </div>
    </header>

    <SiNotice
      v-if="!pdfAvailable"
      type="warning"
      title="PDF 内网处理暂不可用"
      :description="capabilities.service.pdf_unavailable_reason || '请稍后再试，CAD 看图与发票打印不受影响。'"
    />
    <SiNotice v-if="errorMessage" type="error" title="无法完成当前操作" :description="errorMessage" />
    <SiNotice v-if="statusNotice" type="info" :title="statusNotice" />

    <div class="hidden-picker">
      <FilePicker ref="pickerRef" :accept="acceptAttr" :multiple="true" :compact="true" @select="addFiles" />
    </div>

    <div v-if="!files.length" class="empty-stage">
      <FilePicker
        :accept="acceptAttr"
        :multiple="true"
        title="拖入或选择 PDF / 图片文件（仅本机预览，不自动上传）"
        :hint="`支持 12 项白名单操作。单件 ≤ ${formatBytes(pdfLimits.max_single_file_bytes)}，单批 ≤ ${pdfLimits.max_batch_files} 件 / ${formatBytes(pdfLimits.max_batch_bytes)} / ${pdfLimits.max_batch_pages} 页。仅在点击“开始内网处理”后发送。`"
        button-label="选择文件"
        @select="addFiles"
      />
    </div>

    <div v-else class="pdf-grid">
      <!-- 左侧：文件排序与页码缩略图 -->
      <aside class="pane pane-left">
        <div class="pane-head">
          <strong>已选文件（{{ files.length }}）</strong>
          <span class="pane-sub">{{ formatBytes(totalFileBytes) }}</span>
        </div>
        <ul class="file-list">
          <li
            v-for="(item, idx) in files"
            :key="item.id"
            class="file-row"
            :class="{ 'is-active': activeFile?.id === item.id }"
            @click="activeFileId = item.id"
          >
            <span class="file-idx">{{ idx + 1 }}</span>
            <div class="file-meta">
              <span class="file-name" :title="item.file.name">{{ item.file.name }}</span>
              <span class="file-size">{{ item.kind.toUpperCase() }} · {{ formatBytes(item.file.size) }}</span>
            </div>
            <div class="file-ops" @click.stop>
              <button type="button" class="icon-btn" title="上移" :disabled="idx === 0 || isJobActive" @click="moveFile(idx, -1)">
                <ArrowUp :size="13" />
              </button>
              <button type="button" class="icon-btn" title="下移" :disabled="idx === files.length - 1 || isJobActive" @click="moveFile(idx, 1)">
                <ArrowDown :size="13" />
              </button>
              <button type="button" class="icon-btn" title="移除" :disabled="isJobActive" @click="removeFile(idx)">
                <Trash2 :size="13" />
              </button>
            </div>
          </li>
        </ul>

        <div v-if="thumbs.length" class="thumb-section">
          <div class="pane-head">
            <strong>页面缩略图（共 {{ pageCount }} 页）</strong>
            <span class="pane-sub">点击预览</span>
          </div>
          <div class="thumb-grid">
            <button
              v-for="t in thumbs"
              :key="t.page"
              type="button"
              class="thumb-card"
              :class="{ 'is-active': activePage === t.page }"
              @click="activePage = t.page"
            >
              <img :src="t.dataUrl" :alt="`第 ${t.page} 页`" />
              <span>第 {{ t.page }} 页</span>
            </button>
          </div>
        </div>
      </aside>

      <!-- 中间：本机预览舞台 -->
      <section class="pane pane-center">
        <div class="pane-head">
          <strong>{{ activeFile?.file.name || '预览' }}</strong>
          <div v-if="activeFile?.kind === 'pdf' && pageCount > 0" class="page-nav">
            <button type="button" class="tb-btn tb-btn-sm" :disabled="activePage <= 1" @click="activePage -= 1">上一页</button>
            <span>{{ activePage }} / {{ pageCount }}</span>
            <button type="button" class="tb-btn tb-btn-sm" :disabled="activePage >= pageCount" @click="activePage += 1">下一页</button>
            <button
              v-if="operation === 'rearrange' || operation === 'remove_pages' || operation === 'split_pages'"
              type="button"
              class="tb-btn tb-btn-sm"
              @click="appendPageToSpec(activePage)"
            >
              加入页码
            </button>
          </div>
        </div>

        <div class="stage">
          <p v-if="previewLoading" class="stage-tip">正在本机渲染预览…</p>
          <SiNotice v-else-if="previewError" type="warning" title="暂无法本机预览" :description="previewError" />
          <div v-else-if="activeFile?.kind === 'pdf'" class="paper-wrap">
            <canvas ref="previewCanvas" class="pdf-canvas" />
            <!-- 水印效果本机实时预览叠层 -->
            <div
              v-if="operation === 'watermark'"
              class="wm-overlay"
              aria-hidden="true"
            >
              <span
                v-if="params.watermark_type === 'text' && params.watermark_text.trim()"
                class="wm-text"
                :style="{
                  color: params.color,
                  opacity: params.opacity,
                  fontSize: `${Math.min(56, Math.max(12, params.font_size))}px`,
                  transform: `rotate(${-params.rotation}deg)`,
                }"
              >
                {{ params.watermark_text }}
              </span>
              <img
                v-else-if="params.watermark_type === 'image' && watermarkImageUrl"
                :src="watermarkImageUrl"
                class="wm-img"
                :style="{
                  opacity: params.opacity,
                  transform: `rotate(${-params.rotation}deg)`,
                }"
                alt=""
              />
            </div>
          </div>
          <img
            v-else-if="activeFile?.previewUrl"
            :src="activeFile.previewUrl"
            :alt="activeFile.file.name"
            class="img-preview"
          />
        </div>
      </section>

      <!-- 右侧：操作与参数面板 -->
      <aside class="pane pane-right">
        <div class="pane-head">
          <strong>操作与参数</strong>
          <span class="pane-sub">12 项白名单</span>
        </div>

        <div class="ops-body">
          <label class="field">
            <span>选择操作</span>
            <select v-model="operation" class="select-input" :disabled="isJobActive">
              <option v-for="op in operations" :key="op.code" :value="op.code">
                {{ op.label }}
              </option>
            </select>
          </label>

          <!-- 按操作显示精确参数 -->
          <div v-if="operation === 'merge'" class="param-hint">
            按左侧文件列表顺序合并全部 PDF（至少 2 个）。签章 PDF 仅支持只读操作，不会静默移除签章。
          </div>

          <label v-if="operation === 'rearrange' || operation === 'remove_pages' || operation === 'split_pages'" class="field">
            <span>
              {{ operation === 'rearrange' ? '保留与重排页序（如 3,1-2）' : operation === 'remove_pages' ? '删除页码（如 2,4-5）' : '分割点页码（如 2,4）' }}
            </span>
            <input v-model="params.page_numbers" type="text" class="text-input" placeholder="例如 1,3-5" :disabled="isJobActive" />
          </label>

          <label v-if="operation === 'rotate'" class="field">
            <span>整份旋转角度</span>
            <select v-model.number="params.angle" class="select-input" :disabled="isJobActive">
              <option :value="90">顺时针 90°</option>
              <option :value="180">旋转 180°</option>
              <option :value="270">顺时针 270°（逆时针 90°）</option>
              <option :value="-90">逆时针 90°</option>
            </select>
          </label>

          <label v-if="operation === 'split_by_count'" class="field">
            <span>每份页数（输出原生 ZIP）</span>
            <input v-model.number="params.pages_per_file" type="number" min="1" max="200" class="text-input" :disabled="isJobActive" />
          </label>

          <label v-if="operation === 'compress'" class="field">
            <span>压缩等级（1 轻度 ～ 9 强力）</span>
            <input v-model.number="params.optimize_level" type="range" min="1" max="9" :disabled="isJobActive" />
            <span class="field-sub">当前等级：{{ params.optimize_level }}（结果将如实显示前后体积）</span>
          </label>

          <template v-if="operation === 'watermark'">
            <div class="seg-row">
              <button type="button" class="tb-btn tb-btn-sm" :class="{ 'tb-btn-primary': params.watermark_type === 'text' }" @click="params.watermark_type = 'text'">文字水印</button>
              <button type="button" class="tb-btn tb-btn-sm" :class="{ 'tb-btn-primary': params.watermark_type === 'image' }" @click="params.watermark_type = 'image'">图片水印</button>
            </div>
            <label v-if="params.watermark_type === 'text'" class="field">
              <span>水印文字</span>
              <input v-model="params.watermark_text" type="text" maxlength="120" class="text-input" :disabled="isJobActive" />
            </label>
            <label v-else class="field">
              <span>水印图片（PNG / JPG）</span>
              <input type="file" accept=".png,.jpg,.jpeg" :disabled="isJobActive" @change="onWatermarkImagePick" />
              <span v-if="watermarkImageFile" class="field-sub">{{ watermarkImageFile.name }}</span>
            </label>
            <div class="two-col">
              <label v-if="params.watermark_type === 'text'" class="field">
                <span>字号</span>
                <input v-model.number="params.font_size" type="number" min="8" max="120" class="text-input" :disabled="isJobActive" />
              </label>
              <label class="field">
                <span>角度</span>
                <input v-model.number="params.rotation" type="number" min="-180" max="180" class="text-input" :disabled="isJobActive" />
              </label>
              <label class="field">
                <span>透明度（{{ params.opacity }}）</span>
                <input v-model.number="params.opacity" type="number" step="0.05" min="0.05" max="1" class="text-input" :disabled="isJobActive" />
              </label>
              <label v-if="params.watermark_type === 'text'" class="field">
                <span>颜色</span>
                <input v-model="params.color" type="color" class="color-input" :disabled="isJobActive" />
              </label>
            </div>
          </template>

          <template v-if="operation === 'add_password' || operation === 'remove_password'">
            <div class="pwd-note">
              <Lock :size="14" />
              <span>口令仅用于本次内存处理，不写入 URL、历史记录、日志或磁盘；错密立即停止。</span>
            </div>
            <label class="field">
              <span>{{ operation === 'add_password' ? '打开口令' : '本人已知口令' }}</span>
              <input
                v-model="password"
                type="password"
                autocomplete="off"
                class="text-input"
                placeholder="仅当次输入"
                :disabled="isJobActive"
              />
            </label>
            <label v-if="operation === 'add_password'" class="field">
              <span>权限口令（可选）</span>
              <input
                v-model="ownerPassword"
                type="password"
                autocomplete="off"
                class="text-input"
                placeholder="留空与打开口令一致"
                :disabled="isJobActive"
              />
            </label>
          </template>

          <template v-if="operation === 'pdf_to_img'">
            <div class="two-col">
              <label class="field">
                <span>图片格式</span>
                <select v-model="params.image_format" class="select-input" :disabled="isJobActive">
                  <option value="png">PNG</option>
                  <option value="jpeg">JPEG</option>
                </select>
              </label>
              <label class="field">
                <span>分辨率 DPI</span>
                <select v-model.number="params.dpi" class="select-input" :disabled="isJobActive">
                  <option :value="96">96 DPI</option>
                  <option :value="150">150 DPI（推荐）</option>
                  <option :value="200">200 DPI</option>
                  <option :value="300">300 DPI</option>
                </select>
              </label>
            </div>
          </template>

          <label v-if="operation === 'img_to_pdf'" class="field">
            <span>缩放适配</span>
            <select v-model="params.fit_option" class="select-input" :disabled="isJobActive">
              <option value="maintainAspectRatio">保持原比例</option>
              <option value="fitDocumentToImage">纸张贴合图片</option>
              <option value="fillPage">铺满页面</option>
            </select>
          </label>

          <!-- 主动作与任务状态卡片 -->
          <div class="submit-box">
            <button
              v-if="!isJobActive"
              type="button"
              class="tb-btn tb-btn-primary full-btn"
              :disabled="submitting || !pdfAvailable"
              @click="startProcessing"
            >
              <Play :size="16" />开始内网处理
            </button>

            <div v-if="currentJob" class="job-card">
              <div class="job-row">
                <span>状态</span>
                <strong>
                  {{
                    currentJob.status === 'waiting'
                      ? `排队中（第 ${currentJob.queue_position ?? 1} 位）`
                      : currentJob.status === 'upload_ready'
                        ? '正在上传文件…'
                        : currentJob.status === 'processing'
                          ? '内网处理中…'
                          : currentJob.status === 'ready'
                            ? '处理完成，待下载'
                            : currentJob.status
                  }}
                </strong>
              </div>

              <template v-if="currentJob.status === 'ready' && currentJob.result">
                <div class="job-row">
                  <span>输出类型</span>
                  <span>{{ currentJob.result.output_extension.toUpperCase() }}</span>
                </div>
                <div v-if="currentJob.result.page_count != null" class="job-row">
                  <span>结果页数</span>
                  <span>{{ currentJob.result.page_count }} 页</span>
                </div>
                <div class="job-row">
                  <span>体积变化</span>
                  <span>{{ formatBytes(currentJob.result.input_bytes) }} → {{ formatBytes(currentJob.result.output_bytes) }}</span>
                </div>
                <p
                  v-if="operation === 'compress' && currentJob.result.compression_reduced === false"
                  class="compress-note"
                >
                  此文件已较紧凑，本次压缩未减小体积。
                </p>
                <div class="job-row">
                  <span>下载倒计时</span>
                  <strong class="countdown">{{ formatCountdown(resultSecondsLeft) }}</strong>
                </div>
                <div class="job-actions">
                  <button
                    type="button"
                    class="tb-btn tb-btn-primary full-btn"
                    :disabled="downloading || resultSecondsLeft <= 0"
                    @click="handleDownloadResult"
                  >
                    <Download :size="16" />{{ downloading ? '正在下载…' : '下载结果（下完即删）' }}
                  </button>
                  <button type="button" class="tb-btn tb-btn-sm full-btn" @click="handleCancelJob">
                    <XCircle :size="14" />立即删除结果
                  </button>
                </div>
              </template>

              <div v-else-if="isJobActive" class="job-actions">
                <button type="button" class="tb-btn tb-btn-danger tb-btn-sm full-btn" @click="handleCancelJob">
                  <XCircle :size="14" />取消任务
                </button>
              </div>
            </div>
          </div>
        </div>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.pdf-work {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 24px 20px;
}
.work-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 16px;
  border-radius: var(--si-radius-md);
  border: 1px solid var(--si-hair);
  background: var(--si-surface-1);
}
.bar-left, .bar-right {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
.work-bar h1 {
  margin: 0;
  font-size: 18px;
  line-height: 24px;
  font-weight: 600;
  color: var(--si-ink-1);
}
.hidden-picker {
  display: none;
}
.empty-stage {
  width: min(860px, 100%);
  margin: 40px auto 0;
}
.pdf-grid {
  flex: 1;
  min-height: 600px;
  display: grid;
  grid-template-columns: 270px minmax(0, 1fr) 320px;
  gap: 14px;
}
.pane {
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-radius: var(--si-radius-md);
  border: 1px solid var(--si-hair);
  background: var(--si-surface-1);
  overflow: hidden;
}
.pane-head {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 14px;
  border-bottom: 1px solid var(--si-hair);
  background: var(--si-card-2);
}
.pane-head strong {
  font-size: 14px;
  color: var(--si-ink-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pane-sub {
  font: var(--si-font-aux);
  color: var(--si-ink-3);
}
.file-list {
  list-style: none;
  margin: 0;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 260px;
  overflow: auto;
}
.file-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border-radius: var(--si-radius-sm);
  border: 1px solid transparent;
  cursor: pointer;
}
.file-row:hover {
  background: var(--si-hover-bg);
}
.file-row.is-active {
  background: var(--si-blue-tint);
  border-color: var(--si-brand-line);
}
.file-idx {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--si-surface-2);
  color: var(--si-ink-3);
  font: var(--si-font-label);
  display: grid;
  place-items: center;
  flex: none;
}
.file-meta {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}
.file-name {
  font-size: 13px;
  color: var(--si-ink-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.file-size {
  font-size: 12px;
  color: var(--si-ink-3);
}
.file-ops {
  display: flex;
  gap: 2px;
}
.icon-btn {
  width: 24px;
  height: 24px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--si-ink-3);
  display: grid;
  place-items: center;
  cursor: pointer;
}
.icon-btn:hover:not(:disabled) {
  background: var(--si-surface-2);
  color: var(--si-ink-1);
}
.icon-btn:disabled {
  opacity: 0.35;
  cursor: not-allowed;
}
.thumb-section {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  border-top: 1px solid var(--si-hair);
}
.thumb-grid {
  flex: 1;
  overflow: auto;
  padding: 10px;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  align-content: start;
}
.thumb-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding: 6px;
  border-radius: var(--si-radius-xs);
  border: 1px solid var(--si-hair);
  background: var(--si-card-2);
  cursor: pointer;
  font-size: 12px;
  color: var(--si-ink-2);
}
.thumb-card.is-active {
  border-color: var(--si-brand);
  background: var(--si-blue-tint);
}
.thumb-card img {
  width: 100%;
  height: auto;
  border-radius: 4px;
  background: var(--si-paper);
}
.page-nav {
  display: flex;
  align-items: center;
  gap: 8px;
  font: var(--si-font-aux);
}
.stage {
  flex: 1;
  min-height: 0;
  overflow: auto;
  display: grid;
  place-items: center;
  padding: 20px;
  background: var(--si-stage);
}
.stage-tip {
  color: var(--si-ink-3);
}
.paper-wrap {
  position: relative;
  display: inline-block;
  background: var(--si-paper);
  box-shadow: var(--si-paper-shadow);
  border-radius: var(--si-radius-xs);
  overflow: hidden;
}
.pdf-canvas {
  display: block;
  max-width: 100%;
  height: auto;
}
.wm-overlay {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  pointer-events: none;
  overflow: hidden;
}
.wm-text {
  font-weight: 600;
  white-space: nowrap;
  user-select: none;
}
.wm-img {
  max-width: 45%;
  max-height: 45%;
  object-fit: contain;
}
.img-preview {
  max-width: 100%;
  max-height: 68vh;
  border-radius: var(--si-radius-xs);
  box-shadow: var(--si-paper-shadow);
}
.ops-body {
  flex: 1;
  overflow: auto;
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 13px;
  color: var(--si-ink-2);
}
.field-sub {
  font-size: 12px;
  color: var(--si-ink-3);
}
.select-input, .text-input {
  height: 36px;
  padding: 0 10px;
  border-radius: var(--si-radius-sm);
  border: 1px solid var(--si-hair-strong);
  background: var(--si-field);
  color: var(--si-ink-1);
  font: var(--si-font-body);
}
.color-input {
  height: 36px;
  width: 100%;
  padding: 2px 4px;
  border: 1px solid var(--si-hair-strong);
  border-radius: var(--si-radius-sm);
  background: var(--si-field);
}
.two-col {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.seg-row {
  display: flex;
  gap: 8px;
}
.param-hint, .pwd-note {
  padding: 10px 12px;
  border-radius: var(--si-radius-sm);
  background: var(--si-card-2);
  border: 1px solid var(--si-hair);
  font: var(--si-font-aux);
  color: var(--si-ink-2);
  display: flex;
  align-items: flex-start;
  gap: 6px;
}
.submit-box {
  margin-top: auto;
  padding-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.full-btn {
  width: 100%;
}
.job-card {
  padding: 12px;
  border-radius: var(--si-radius-sm);
  border: 1px solid var(--si-brand-line);
  background: var(--si-blue-tint);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.job-row {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
  color: var(--si-ink-2);
}
.countdown {
  font-family: var(--si-font-mono);
  color: var(--si-blue-ink);
}
.compress-note {
  margin: 0;
  font-size: 12px;
  color: var(--si-warn-ink);
}
.job-actions {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 4px;
}
@media (max-width: 1120px) {
  .pdf-grid {
    grid-template-columns: 1fr;
  }
}
</style>
