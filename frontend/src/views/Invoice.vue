<script setup lang="ts">
import { useRoute } from 'vue-router'
import { batchPage } from '@/utils/permissions'
import InvoicePageHead from '@/components/invoice/InvoicePageHead.vue'
// 本页持有一批原件和排版状态。浏览器只记服务器批次 ID，供刷新后查询清单。
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { ChevronDown, ChevronRight, Download, Eraser, FileUp, LockKeyhole } from '@lucide/vue'
import { ElMessage } from 'element-plus'
import { invoiceApi, type InvoiceBatch, type InvoiceRow } from '@/api/invoice'
import { ApiError, http } from '@/api/http'
import SiIllus from '@/components/brand/illus/SiIllus.vue'
import MoneyRoll from '@/components/invoice/MoneyRoll.vue'
import { localSources, precheck } from '@/components/invoice/localSources'
import { money } from '@/components/invoice/money'
import InvoiceLayout from '@/components/invoice/print/InvoiceLayout.vue'
import type { InvoiceFace } from '@/components/invoice/print/faces'
import { defaultCandidate, faceKey, rowCandidates } from '@/components/invoice/print/selection'
import { useInvoicePrint } from '@/components/invoice/print/useInvoicePrint'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import SiSegmented from '@/components/ui/SiSegmented.vue'
import SiStagger from '@/components/ui/SiStagger.vue'
import SiTrip from '@/components/ui/SiTrip.vue'
import { useAuthStore } from '@/stores/auth'
import { transferFiles, usePasteFiles } from '@/composables/usePasteFiles'
import { matchesRemoval, rowMatchesFace, summarizeInvoiceRows, type InvoiceRemoval } from '@/components/invoice/liveSnapshot'
import { useFx } from '@/utils/motion'
import { saveBlob } from '@/utils/save'
import { formatClock } from '@/utils/time'
import { invoiceTrip } from '@/utils/trip'

const auth = useAuthStore()
const route = useRoute()
const fx = useFx()
const windowsVersion = ref('')
const engine = useInvoicePrint()
const originals = shallowRef<File[]>([])
const printSources = shallowRef(new Map<string, File>())
const names = shallowRef(new Map<string, string>())
const needsExtract = ref(0)
const readingFiles = ref(false)
const view = ref<'layout' | 'list'>('layout')
const viewOptions: { value: 'layout' | 'list'; label: string }[] = [
  { value: 'layout', label: '排版打印' },
  { value: 'list', label: '发票清单' },
]
const printLocked = ref(false)
const removed = ref(new Set<string>())
const printable = computed(() => engine.faces.value.filter(f => !removed.value.has(faceKey(f))))
const overrides = ref(new Map<string, boolean>())
const manual = ref(new Map<number, string>())
const resumed = ref(false)
// 即使旧批到期或提交失败，本次换批的文件仍使用原有排版勾选。
const workspaceMode = ref<'server' | 'local'>('server')
const hiddenFaces = computed(() => new Set(removed.value))
let localSession = new AbortController()
let active = true

function releaseLocal() {
  localSession.abort()
  localSession = new AbortController()
  engine.clear()
  originals.value = []
  printSources.value = new Map()
  names.value = new Map()
  needsExtract.value = 0
  readingFiles.value = false
  drops.value = []
  dropMore.value = 0
  overrides.value.clear()
  removed.value.clear()
  manual.value.clear()
  printLocked.value = false
  if (picker.value) picker.value.value = ''
}

/* ================= 批次 ================= */
const storeKey = computed(() => `si.invoice.batch.${auth.user?.id ?? ''}`)
function remember(id: string | null) {
  try { if (id) localStorage.setItem(storeKey.value, id); else localStorage.removeItem(storeKey.value) } catch { /* 只影响回到本页时能否接上 */ }
}
function recalled(): string | null { try { return localStorage.getItem(storeKey.value) } catch { return null } }

const batch = shallowRef<InvoiceBatch | null>(null)
const stable = shallowRef<InvoiceBatch | null>(null)
const upload = ref<number | null>(null)
const clearing = ref(false)
const error = ref('')
const notice = ref('')
const added = ref(0)
const expectedInputs = ref(0)
const staged = shallowRef<File[]>([])
const retryableUpload = ref(false)
const pendingRemoval = shallowRef<InvoiceRemoval[]>([])
const removing = ref(false)
const removalFailed = ref(false)
type StagedRequest = { files: File[]; token: string; appendTo?: string }
let request: StagedRequest | null = null
let localOnlyInputs = 0

const work = computed(() => originals.value.length > 0 || !!batch.value)
const finished = computed(() => batch.value?.status === 'done')
const pollUnavailable = ref(false)
const waiting = computed(() => batch.value?.status === 'queued' || batch.value?.progress.phase === 'waiting_ocr')
const processing = computed(() => upload.value != null || staged.value.length > 0
  || batch.value?.status === 'queued' || batch.value?.status === 'running')
const canAdd = computed(() => !clearing.value && !readingFiles.value && !printLocked.value
  && !retryableUpload.value && (!batch.value || !!stable.value?.input_count || !resumed.value))
const trip = computed(() => invoiceTrip({ upload: upload.value, status: batch.value?.status, done: batch.value?.progress.done, total: batch.value?.progress.total, phase: batch.value?.progress.phase }))

let poll: ReturnType<typeof setTimeout> | undefined, expiry: ReturnType<typeof setTimeout> | undefined
let refreshRequest = 0
function stopTimers() { clearTimeout(poll); clearTimeout(expiry) }
onBeforeUnmount(() => {
  active = false
  stopTimers()
  releaseLocal()
})
watch(() => auth.user?.id, () => {
  active = false
  stopTimers()
  releaseLocal()
  batch.value = stable.value = null
  staged.value = []
  request = null
  pendingRemoval.value = []
  upload.value = null
}, { flush: 'sync' })

function forgetBatch() {
  pollUnavailable.value = false
  stopTimers()
  batch.value = stable.value = null
  staged.value = []
  pendingRemoval.value = []
  removalFailed.value = retryableUpload.value = false
  request = null
  expectedInputs.value = 0
  localOnlyInputs = 0
  onlyHinted.value = false
  manual.value.clear()
  resumed.value = false
  remember(null)
}

function batchUnavailable() {
  if (stable.value && batch.value?.id !== stable.value.id) {
    batch.value = stable.value
    remember(stable.value.id)
    retryableUpload.value = !!request
    error.value = '未能取得新增结果，仍显示上一批已确认清单。'
    return
  }
  forgetBatch()
  if (originals.value.length) workspaceMode.value = 'local'
  notice.value = '上次清单已到期或已清除。已读的本机票面不受影响。'
}

function watchBatch(id: string, previous?: string) {
  pollUnavailable.value = false
  stopTimers()
  batch.value = { id, status: 'queued', progress: { done: 0, total: 0 }, expires_at: '', previous_batch_id: previous }
  void refresh(id)
}

async function refresh(id: string) {
  if (!active || batch.value?.id !== id || clearing.value || removing.value) return
  const version = ++refreshRequest
  const isCurrent = () => active && batch.value?.id === id && !clearing.value && version === refreshRequest
  try {
    const b = await invoiceApi.get(id)
    if (!isCurrent()) return
    const left = Date.parse(b.expires_at) - Date.now()
    if (left <= 0) { batchUnavailable(); return }
    const previous = b.previous_batch_id || batch.value?.previous_batch_id
    b.previous_batch_id = previous
    if (stable.value && stable.value.id !== id && Date.parse(stable.value.expires_at) <= Date.now()) stable.value = null
    if (!stable.value && previous && b.status !== 'done') {
      try {
        const old = await invoiceApi.get(previous)
        if (!isCurrent()) return
        if (old.status === 'done' && Date.parse(old.expires_at) > Date.now()) stable.value = old
      } catch { if (!isCurrent()) return }
    }
    pollUnavailable.value = false
    batch.value = b
    expectedInputs.value = Math.max(expectedInputs.value, b.input_count ?? 0)
    if (b.status === 'queued' || b.status === 'running') {
      poll = setTimeout(() => void refresh(id), 1000)
      return
    }
    if (b.status === 'done') {
      if (stable.value?.id !== b.id) manual.value.clear()
      stable.value = b
      request = null
      retryableUpload.value = false
      // 先处理 OCR 期间已要求的移除，之后才扩展该快照。
      await nextTick()
      if (isCurrent()) pump()
    } else {
      retryableUpload.value = !!request
      error.value = b.error || '这一批未能完成识别。'
      if (!request) {
        batch.value = stable.value
        remember(stable.value?.id ?? null)
        if (!stable.value) expectedInputs.value = 0
      }
    }
    if (Number.isFinite(left) && isCurrent()) expiry = setTimeout(() => {
      if (isCurrent()) void refresh(id)
    }, left)
  } catch (e) {
    if (!isCurrent()) return
    if ((e instanceof ApiError && e.status === 404) || Date.parse(batch.value?.expires_at ?? '') <= Date.now()) {
      batchUnavailable()
      return
    }
    pollUnavailable.value = true
    // 网络抖动只查询原批次，不重新上传。
    poll = setTimeout(() => void refresh(id), 3000)
  }
}

onMounted(() => {
  const id = recalled()
  if (id && /^[0-9a-f]{32}$/.test(id)) {
    resumed.value = true
    view.value = 'list'
    watchBatch(id)
  }
  else if (id) remember(null)
})
usePasteFiles(files => void start(files, workspaceMode.value), () => route.path === batchPage.path && canAdd.value)

/* ================= 收票：明确选择上传，或只做本机排版 ================= */
const picker = ref<HTMLInputElement>()
const pickerMode = ref<'server' | 'local'>('server')
const dragging = ref(false)
let dragDepth = 0
const drops = ref<{ k: number; i: number }[]>([])
const dropMore = ref(0)

function chooseFiles(mode = workspaceMode.value) {
  if (clearing.value || readingFiles.value || printLocked.value || (mode === 'server' && !canAdd.value)) return
  pickerMode.value = mode
  picker.value?.click()
}

async function start(list: File[], mode: 'server' | 'local') {
  if (!active || readingFiles.value || clearing.value || printLocked.value || (mode === 'server' && !canAdd.value)) return
  const msg = precheck([...originals.value, ...list])
  if (msg) { error.value = msg; return }
  if (mode === 'server' && expectedInputs.value + list.length > 100) {
    error.value = '本批累计最多接收 100 个原始文件，请分批整理。'
    return
  }
  error.value = ''
  notice.value = ''
  const wasEmpty = !work.value
  if (wasEmpty) workspaceMode.value = mode
  const owner = localSession.signal
  const offset = mode === 'server' ? expectedInputs.value : localOnlyInputs
  added.value = list.length
  readingFiles.value = true
  if (fx.value === 'full' && wasEmpty) {
    drops.value = list.slice(0, 8).map((_, i) => ({ k: Date.now() + i, i }))
    dropMore.value = Math.max(0, list.length - 8)
  }
  if (wasEmpty) view.value = 'layout'
  if (mode === 'server') {
    expectedInputs.value += list.length
    staged.value = [...staged.value, ...list]
    // 用户在明确标注的内网上传区投票即开始识别，和排版读取并行。
    pump()
  } else localOnlyInputs += list.length
  originals.value = [...originals.value, ...list]
  try {
    const { sources, needsExtract: count } = await localSources(list, owner, offset, mode === 'local' ? 'local-' : '')
    if (owner.aborted) return
    printSources.value = new Map([...printSources.value, ...sources.map(source => [source.id, source.file] as const)])
    names.value = new Map([...names.value, ...sources.map(source => [source.id, source.file.name] as const)])
    needsExtract.value += count
    await engine.appendSources(sources)
  } catch (e) {
    if (!owner.aborted) {
      if (mode === 'local') {
        originals.value = originals.value.slice(0, -list.length)
        localOnlyInputs -= list.length
      }
      notice.value = e instanceof Error ? e.message : '部分本机票面无法打开。'
    }
  } finally {
    if (!owner.aborted) {
      readingFiles.value = false
      drops.value = []
      dropMore.value = 0
    }
  }
}

function pump() {
  if (!active || clearing.value || removing.value || upload.value != null || removalFailed.value || retryableUpload.value) return
  if (batch.value && batch.value.status !== 'done') return
  if (pendingRemoval.value.length && stable.value) {
    void flushRemoval()
  } else if (staged.value.length) {
    const files = staged.value
    staged.value = []
    request = { files, appendTo: stable.value?.id, token: crypto.randomUUID().replaceAll('-', '') }
    void submitRequest()
  }
}

async function submitRequest() {
  if (!active || !request || upload.value != null || clearing.value || removing.value) return
  const submitted = request
  const owner = localSession.signal
  upload.value = 0
  retryableUpload.value = false
  error.value = ''
  try {
    const { id } = await invoiceApi.upload(submitted.files, (loaded, total) => {
      if (!owner.aborted) upload.value = total ? Math.round(loaded / total * 100) : 0
    }, { appendTo: submitted.appendTo, requestId: submitted.token })
    if (owner.aborted || request !== submitted) return
    ticked.value = 0
    remember(id)
    watchBatch(id, submitted.appendTo)
  } catch (e) {
    if (!owner.aborted && request === submitted) {
      retryableUpload.value = true
      error.value = e instanceof ApiError ? e.message : '暂未收到上传结果。重试将继续使用原请求，不重复识别。'
    }
  } finally {
    if (!owner.aborted) upload.value = null
  }
}

function retryRecognition() {
  if (!request || !retryableUpload.value) return
  if (batch.value?.status === 'failed') {
    request = { ...request, token: crypto.randomUUID().replaceAll('-', '') }
    batch.value = stable.value
  }
  void submitRequest()
}

const showEntry = computed(() => !work.value || drops.value.length > 0)
onMounted(async () => {
  try {
    const { version } = await http.get<{ version: string }>('/invoice/windows-client')
    windowsVersion.value = version
  } catch {
    // 本地或尚未放置客户端包的环境仍可导入发票。
  }
})

function pick(e: Event) {
  const input = e.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  input.value = ''
  if (files.length) void start(files, pickerMode.value)
}
function onDragEnter(e: DragEvent) { if (!e.dataTransfer?.types.includes('Files')) return; dragDepth++; dragging.value = true }
function onDragLeave() { dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) dragging.value = false }
function onDrop(e: DragEvent) {
  dragDepth = 0; dragging.value = false
  if (route.path !== batchPage.path) return
  const files = transferFiles(e.dataTransfer)
  if (files.length) void start(files, workspaceMode.value)
}

/* ================= 结果 ================= */
const rows = computed<InvoiceRow[]>(() => {
  const b = stable.value
  return b?.rows?.filter(row => !pendingRemoval.value.some(removal => matchesRemoval(b.id, row, removal))) ?? []
})
const candidates = computed(() => new Map(rows.value.map(row => [
  row.seq, rowCandidates(row, printable.value),
])))
const selected = computed(() => {
  const suppressed = new Set<string>()
  const preferred = new Set<string>()
  for (const groups of candidates.value.values()) {
    const first = defaultCandidate(groups)
    for (const group of groups) {
      for (const face of group) (group === first ? preferred : suppressed).add(faceKey(face))
    }
  }
  return printable.value.filter(face => {
    const key = faceKey(face)
    return overrides.value.get(key) ?? (preferred.has(key) || !suppressed.has(key))
  })
})

const sourceLabels = computed(() => {
  const counts = new Map<string, number>()
  const positions = new Map<string, number>()
  for (const name of names.value.values()) counts.set(name, (counts.get(name) ?? 0) + 1)
  return new Map([...names.value].map(([id, name]) => {
    if (counts.get(name) === 1) return [id, name]
    const position = (positions.get(name) ?? 0) + 1
    positions.set(name, position)
    return [id, `${name}（同名第 ${position} 项）`]
  }))
})

function faceLabel(group: readonly InvoiceFace[]) {
  return `${sourceLabels.value.get(group[0].sourceId) ?? '票面'} · 第 ${group.map(face => face.page).join('、')} 页`
}
function pickOptions(row: InvoiceRow) {
  const groups = candidates.value.get(row.seq) ?? []
  if (groups.length) return groups.map(group => ({
    key: faceKey(group[0]),
    group,
    label: faceLabel(group),
  }))
  const hints = new Set(row.files)
  return printable.value.map(face => ({
    key: faceKey(face), group: [face], label: faceLabel([face]), hinted: hints.has(names.value.get(face.sourceId) ?? ''),
  })).sort((a, b) => Number(b.hinted) - Number(a.hinted))
}
const optionsByRow = computed(() => new Map(rows.value.filter(row => row.sources?.some(ref => printSources.value.has(ref.source_id))).map(row => [row.seq, pickOptions(row)])))
const selectedKeys = computed(() => new Set(selected.value.map(faceKey)))

function chooseRow(row: InvoiceRow, key: string) {
  const groups = candidates.value.get(row.seq) ?? []
  const options = optionsByRow.value.get(row.seq) ?? []
  const previous = manual.value.get(row.seq)
  for (const option of options) {
    if (groups.length || option.key === key || option.key === previous) {
      for (const face of option.group) overrides.value.set(faceKey(face), option.key === key)
    }
  }
  manual.value.set(row.seq, key)
}
function chosenRow(row: InvoiceRow) {
  const options = optionsByRow.value.get(row.seq) ?? []
  const selectedOptions = options.filter(option => option.group.every(face => selectedKeys.value.has(faceKey(face))))
  const first = defaultCandidate(candidates.value.get(row.seq) ?? [])?.[0]
  const preferred = manual.value.get(row.seq) ?? (first ? faceKey(first) : '')
  if (selectedOptions.some(option => option.key === preferred)) return preferred
  return (candidates.value.get(row.seq)?.length && selectedOptions.length === 1) ? selectedOptions[0].key : ''
}
const onlyHinted = ref(false)
const shownRows = computed(() => onlyHinted.value ? rows.value.filter(r => r.hints.length) : rows.value)
const summary = computed(() => summarizeInvoiceRows(rows.value))
const fileCount = computed(() => expectedInputs.value || stable.value?.input_count || batch.value?.progress.total || originals.value.length)
const unrecognized = computed(() => stable.value?.unrecognized ?? [])

function requestRemoval(row: InvoiceRow, removeAllFaces = true) {
  const current = stable.value
  if (!current || clearing.value || pendingRemoval.value.some(removal => matchesRemoval(current.id, row, removal))) return
  if (removeAllFaces) {
    for (const face of engine.faces.value) if (rowMatchesFace(row, face)) removed.value.add(faceKey(face))
  }
  pendingRemoval.value = [...pendingRemoval.value, { batch: current.id, row }]
  void nextTick(pump)
}

function removeFace(face: InvoiceFace) { removed.value.add(faceKey(face)) }

watch([stable, engine.faces, hiddenFaces], () => {
  const current = stable.value
  if (!current) return
  for (const row of rows.value) {
    if (!row.sources?.length || !row.sources.every(ref => printSources.value.has(ref.source_id))) continue
    const faces = engine.faces.value.filter(face => rowMatchesFace(row, face))
    if (faces.length && faces.every(face => hiddenFaces.value.has(faceKey(face)))) requestRemoval(row, false)
  }
})

async function flushRemoval() {
  const current = stable.value
  if (!current || removing.value) return
  const intents = pendingRemoval.value
  const seqs = current.rows?.filter(row => intents.some(removal => matchesRemoval(current.id, row, removal))).map(row => row.seq) ?? []
  if (!seqs.length) {
    pendingRemoval.value = pendingRemoval.value.filter(item => !intents.includes(item))
    void nextTick(pump)
    return
  }
  const owner = localSession.signal
  ++refreshRequest
  clearTimeout(expiry)
  removing.value = true
  try {
    const updated = await invoiceApi.exclude(current.id, seqs)
    if (owner.aborted || stable.value?.id !== current.id) return
    stable.value = updated
    if (batch.value?.id === current.id) {
      batch.value = updated
      const left = Date.parse(updated.expires_at) - Date.now()
      if (Number.isFinite(left)) expiry = setTimeout(() => void refresh(current.id), Math.max(0, left))
    }
    pendingRemoval.value = pendingRemoval.value.filter(item => !intents.includes(item))
  } catch {
    if (!owner.aborted) {
      removalFailed.value = true
      error.value = '清单移除尚未同步。当前预览保留你的选择，请重试后再下载。'
    }
  } finally {
    if (!owner.aborted) { removing.value = false; void nextTick(pump) }
  }
}

function retryRemoval() {
  removalFailed.value = false
  error.value = ''
  pump()
}
// 识别中：每识别完一个文件弹入一行占位，正在识别的那一行带扫描光条（预览行在全部识别完后才有内容，V36Q-22）
const pending = computed(() => {
  const p = batch.value?.progress
  if (!p || finished.value || batch.value?.status === 'failed' || (batch.value?.status === 'queued' && !p.done)) return [] as { i: number; cur: boolean }[]
  const n = Math.min(p.total, p.done + (waiting.value || pollUnavailable.value ? 0 : 1))
  return Array.from({ length: n }, (_, i) => ({ i, cur: i === p.done }))
})
const SHORT: [RegExp, string][] = [
  [/数电票.*专用/, '数电专票'], [/数电票.*普通/, '数电普票'], [/电子专用/, '电子专票'], [/通行费/, '通行费电子普票'],
  [/卷票/, '普票（卷票）'], [/电子普通/, '电子普票'], [/专用发票/, '增值税专票'], [/普通发票/, '增值税普票'],
  [/铁路/, '铁路电子客票'], [/航空|行程单/, '机票行程单'],
]
const shortKind = (k: string) => SHORT.find(([re]) => re.test(k))?.[1] ?? (k || '—')
const expiresAt = computed(() => stable.value?.expires_at ? formatClock(stable.value.expires_at) : '')
// 只在第一次看到这一批的结果时滚动金额；从别处回来直接显示
const rolled = ref(false)
watch(finished, (on, was) => {
  rolled.value = on && was === false && !resumed.value
  if (rolled.value) setTimeout(() => { rolled.value = false }, 2500)
})

const downloadingId = ref<string>()
const downloading = computed(() => !!stable.value && downloadingId.value === stable.value.id)
const canDownload = computed(() => !!stable.value && !processing.value && !retryableUpload.value
  && !pendingRemoval.value.length && !removing.value && !clearing.value)
const ticked = ref(0)
async function download() {
  const id = stable.value?.id
  if (!id || !canDownload.value || downloading.value) return
  downloadingId.value = id
  try {
    const { blob, filename } = await invoiceApi.excel(id)
    if (!active || stable.value?.id !== id || !canDownload.value) return
    const res = await saveBlob(blob, filename)
    if (!active || stable.value?.id !== id) return
    if (res !== 'cancelled') {
      if (res === 'downloaded') ElMessage.success('发票清单已下载')
      if (fx.value === 'full') ticked.value++
    }
  } catch (e) {
    if (!active || stable.value?.id !== id || clearing.value) return
    if (e instanceof ApiError && e.status === 404) batchUnavailable()
    else ElMessage.error(e instanceof ApiError ? e.message : '下载失败，请稍后重试')
  } finally {
    if (downloadingId.value === id) downloadingId.value = undefined
  }
}
async function clear() {
  const id = batch.value?.id
  if (clearing.value || upload.value != null || removing.value) return
  const ids = new Set([id, stable.value?.id, batch.value?.previous_batch_id].filter((value): value is string => !!value))
  stopTimers()
  clearing.value = true
  try {
    for (const target of ids) {
      try { await invoiceApi.clear(target) }
      catch (e) { if (!(e instanceof ApiError) || e.status !== 404) throw e }
    }
  } catch (e) {
    clearing.value = false
    if (!active) return
    ElMessage.error(e instanceof ApiError ? e.message : '清除失败，请稍后重试')
    if (id) watchBatch(id)
    return
  }
  clearing.value = false
  if (!active) return
  forgetBatch()
  releaseLocal()
  workspaceMode.value = 'server'
  added.value = 0
  error.value = ''
  notice.value = ''
  view.value = 'layout'
  ElMessage.success('已清除这一批')
  await nextTick()
  folder.value?.focus()
}
const folder = ref<HTMLElement>()
</script>

<template>
  <input ref="picker" type="file" multiple accept=".pdf,.ofd,.xml,.jpg,.jpeg,.png,.zip" hidden @change="pick">
  <!-- 入口：票夹 -->
  <section v-if="showEntry" class="inv-entry invoice-page" @dragenter.prevent="onDragEnter" @dragover.prevent @dragleave="onDragLeave" @drop.prevent="onDrop">
    <InvoicePageHead mode="print" />
    <SiNotice v-if="notice" class="note" type="info" :title="notice" closable @close="notice = ''" />
    <SiNotice v-if="error" class="note" type="error" :title="error">
      <template v-if="retryableUpload" #actions><el-button @click="retryRecognition">重试识别</el-button></template>
    </SiNotice>
    <div ref="folder" class="folder invoice-drop-surface si-hov" :class="{ drag: dragging, busy: drops.length > 0 }" role="button" tabindex="0"
      aria-label="上传发票到公司服务器识别，也可以拖入或按 Ctrl+V 粘贴" @click="chooseFiles('server')"
      @keydown.enter.self="chooseFiles('server')" @keydown.space.self.prevent="chooseFiles('server')">
      <div class="clip-wrap">
        <SiIllus kind="folder" class="illus" :open="dragging" />
        <span v-for="d in drops" :key="d.k" class="drop" :style="{ '--i': d.i }" aria-hidden="true"><i /><i /></span>
        <span v-if="dropMore" class="drop-more" aria-hidden="true">+{{ dropMore }}</span>
      </div>
      <b class="f-t">{{ dragging ? '松开即上传到公司服务器识别' : readingFiles ? `正在读取 ${added} 个文件` : '拖入发票，或点击上传识别' }}</b>
      <span class="f-h">直接按 Ctrl+V 也会上传识别，仅在公司内网处理</span>
      <span class="f-b" aria-hidden="true"><FileUp :size="15" :stroke-width="1.75" />上传发票</span>
    </div>
    <div class="entry-local">
      <button type="button" class="local-print" @click="chooseFiles('local')">
        <LockKeyhole :size="15" aria-hidden="true" />仅本机排版，不上传
      </button>
      <p class="foot">PDF、OFD、XML、JPG、PNG 或 ZIP · 解开后每批最多 100 个文件</p>
      <el-popover v-if="windowsVersion" placement="bottom-end" trigger="click" :width="232">
        <template #reference>
          <el-button size="small" aria-label="下载发票管家">
            <Download :size="15" aria-hidden="true" />下载发票管家<ChevronDown :size="13" aria-hidden="true" />
          </el-button>
        </template>
        <div class="windows-download" aria-label="Windows 客户端">
          <span class="windows-meta">Windows x64 · {{ windowsVersion }}</span>
          <a href="/downloads/windows/ShanghengInvoice-x64-ocr-setup.exe" download>OCR 安装版 <small>EXE</small></a>
          <a href="/downloads/windows/ShanghengInvoice-x64-ocr-portable.zip" download>OCR 便携版（免安装） <small>ZIP</small></a>
        </div>
      </el-popover>
    </div>
  </section>

  <!-- 识别中与结果：票夹收成上方一条窄带，下方是清单预览 -->
  <section v-else class="inv-work" aria-label="发票管家"
    @dragenter.prevent="onDragEnter" @dragover.prevent @dragleave="onDragLeave" @drop.prevent="onDrop">
    <div class="invoice-page inv-work-head"><InvoicePageHead mode="print" /></div>
    <header class="band">
      <div class="band-t">
        <strong>本批发票</strong>
        <span class="num">{{ fileCount }} 个文件</span>
      </div>
      <SiSegmented v-model="view" class="views" :options="viewOptions" ariaLabel="工作视图" />
      <div class="band-summary" role="status" aria-live="polite">
        <template v-if="stable">
          <span>{{ summary.count }} 张 · 含税 <b class="num">{{ summary.total !== null ? '¥' + money(summary.total) : '待确认' }}</b></span>
          <span v-if="summary.amountCount < summary.count"> · {{ summary.count - summary.amountCount }} 张金额待确认</span>
          <span v-if="processing"> · 新票识别中</span>
        </template>
        <span v-else-if="workspaceMode === 'local'">仅本机排版 · 未上传</span>
        <span v-else-if="processing">{{ fileCount }} 个文件已选 · 正在识别</span>
      </div>
      <div class="band-actions">
        <el-button :disabled="!canAdd" @click="chooseFiles()">
          <FileUp :size="15" :stroke-width="1.75" />{{ workspaceMode === 'local' ? '添加本机票面' : '上传更多发票' }}
        </el-button>
        <el-button class="band-clear" :disabled="clearing || upload != null || removing" @click="clear">
          <Eraser :size="15" :stroke-width="1.75" />清除本批
        </el-button>
      </div>
    </header>

    <div class="body" :class="{ 'layout-body': view === 'layout', 'long-list': view === 'list' && !!stable && shownRows.length > 8 }">
      <div v-if="batch || upload != null" class="batch-state">
        <SiTrip v-if="!pollUnavailable" :trip="trip" scale="bar" />
        <span v-else class="sum-t wait" role="status">暂时未取得批次状态，正在重新连接；无需重新上传。</span>
        <span v-if="upload != null" class="sum-t wait" role="status">正在把文件送进内存盘…</span>
      </div>
      <SiNotice v-if="notice" class="note" type="info" :title="notice" closable @close="notice = ''" />
      <SiNotice v-if="error" class="note" type="error" :title="error">
        <template v-if="retryableUpload || removalFailed" #actions>
          <el-button v-if="retryableUpload" @click="retryRecognition">重试识别</el-button>
          <el-button v-if="removalFailed" @click="retryRemoval">重试同步移除</el-button>
        </template>
      </SiNotice>
      <SiNotice v-if="view === 'layout' && needsExtract" class="note" type="info"
        :title="`${needsExtract} 个条目的压缩方式无法在浏览器展开。要打印这些票面，请先解压，再选择原件。`" />
      <SiNotice v-if="resumed && !originals.length && stable" class="note" type="info" title="已恢复上次清单。服务器未保留票面原件；需要打印时可在本机重新选择文件。">
        <template #actions><el-button :loading="readingFiles" :disabled="clearing" @click="chooseFiles('local')">添加本机票面，不上传</el-button></template>
      </SiNotice>
      <SiNotice v-if="resumed && stable && !stable.input_count" class="note" type="info"
        title="本批由旧版生成，可查看、移除和下载；需继续收票时请清除本批后重新上传。" />
      <InvoiceLayout v-if="originals.length" v-show="view === 'layout'" :visible="view === 'layout'"
        :engine="engine" :selected="selected" :names="sourceLabels" :sources="printSources" :rows="rows" :hidden-faces="hiddenFaces"
        v-model:locked="printLocked" @remove="removeFace" @select="(face, checked) => overrides.set(faceKey(face), checked)" />
      <template v-if="view === 'list'">
        <SiNotice v-if="workspaceMode === 'local'" class="note" type="info"
          title="当前仅在本机排版，未上传。不支持的票面金额显示待确认；已取金额可在排版页的票据汇总查看。" />
        <template v-if="batch || stable">
        <section v-if="stable" class="list-summary" aria-labelledby="total-label">
          <div v-if="processing" class="sum-t">先显示已确认结果，新票识别后自动补入</div>
          <div id="total-label" class="total-label">价税合计（元）</div>
          <strong class="total-value num">{{ summary.total !== null ? money(summary.total) : '待确认' }}</strong>
          <div class="sum list-actions">
            <span class="sum-t"><b class="num">{{ summary.count }}</b> 张 · {{ summary.amountCount }} 张有金额<span v-if="unrecognized.length"> · {{ unrecognized.length }} 项未识别</span></span>
            <el-button v-if="summary.count" class="acts" type="primary" :disabled="!canDownload" :loading="downloading" @click="download">
              <span v-if="!downloading" class="dl-ic" aria-hidden="true"><Download :size="15" :stroke-width="1.75" class="ic-a" :class="{ gone: ticked }" /><svg v-if="ticked" :key="ticked" class="tick" viewBox="0 0 16 16"><path d="M3 8.5l3.2 3L13 4.5" /><rect class="tick-m" x="1" y="1" width="14" height="14" /></svg></span>
              下载本批全部 Excel
            </el-button>
          </div>
        </section>
        <p v-else-if="processing" v-show="!pollUnavailable" class="sum-t wait" role="status">{{ resumed ? '正在查询上次清单…' : waiting ? '本批已接收，轮到后自动识别。可以先去排版。' : '正在公司内网识别，结果将在这里自动出现。' }}</p>

        <div v-if="stable && summary.hinted" class="hint-actions si-sticky-controls" role="group" aria-label="筛选发票清单">
          <button type="button" class="hinted" :class="{ on: onlyHinted }" :aria-pressed="onlyHinted" @click="onlyHinted = !onlyHinted">有核对提示 <b class="num">{{ summary.hinted }}</b> 张</button>
          <button v-if="onlyHinted" type="button" class="all" @click="onlyHinted = false">显示全部</button>
          <span v-if="onlyHinted" class="preview-scope">预览 {{ shownRows.length }} / {{ summary.count }} 张；Excel 下载整个当前批次。</span>
        </div>
        <div class="tbl-wrap" role="region" aria-label="发票清单预览" tabindex="0">
          <table class="tbl">
            <thead><tr>
              <th class="c-seq">序号</th><th class="c-kind">票种</th><th class="c-no">发票号码</th><th class="c-date">开票日期</th>
              <th>销售方</th><th class="c-amt">价税合计</th><th class="c-rate">税率</th><th class="c-amt c-tax">税额</th><th class="c-hint">核对提示</th><th class="c-op">操作</th>
            </tr></thead>
            <SiStagger v-if="stable" tag="tbody">
              <tr v-for="(r, i) in shownRows" :key="r.seq" :data-i="i" :class="{ hint: r.hints.length }">
                <td class="c-seq num">{{ r.seq }}</td>
                <td class="c-kind" :title="r.kind">{{ shortKind(r.kind) }}</td>
                <td class="c-no">
                  <div class="mono">{{ r.number || '—' }}</div>
                  <el-select v-if="optionsByRow.get(r.seq)?.length" class="row-face" size="small"
                    :aria-label="`第 ${r.seq} 行的票面`" :model-value="chosenRow(r)" :disabled="printLocked"
                    :fit-input-width="false" placeholder="手动选择票面" @change="(key: string) => chooseRow(r, key)">
                    <el-option v-for="option in optionsByRow.get(r.seq)" :key="option.key" :value="option.key" :label="option.label">
                      <span class="row-face-option" :title="option.label">{{ option.label }}</span>
                    </el-option>
                  </el-select>
                  <span v-else-if="r.files.length" class="row-source" :title="r.files.join('、')">{{ r.files.join('、') }}</span>
                </td>
                <td class="c-date num">{{ r.date || '—' }}</td>
                <td class="c-seller" :title="r.seller_name">{{ r.seller_name || '—' }}</td>
                <td class="c-amt"><MoneyRoll :value="r.total" :roll="rolled" :delay="Math.min(i, 7) * 45" /></td>
                <td class="c-rate num" :title="r.rates">{{ r.rates || '—' }}</td>
                <td class="c-amt c-tax"><MoneyRoll :value="r.tax" :roll="rolled" :delay="Math.min(i, 7) * 45" /></td>
                <td class="c-hint">
                  <el-tooltip v-if="r.hints.length" placement="top-end" :show-after="200">
                    <template #content><div class="hint-full"><p v-for="h in r.hints" :key="h">{{ h }}</p></div></template>
                    <span tabindex="0" class="hint-b"><SiBadge tone="warn">{{ r.hints[0] }}</SiBadge><span v-if="r.hints.length > 1" class="more">等 {{ r.hints.length }} 条</span></span>
                  </el-tooltip>
                  <span v-else class="ok">—</span>
                </td>
                <td class="c-op">
                  <el-button link type="primary" :disabled="clearing || printLocked" :aria-label="`移出本批第 ${r.seq} 张发票`" @click="requestRemoval(r)">移出本批</el-button>
                </td>
              </tr>
            </SiStagger>
            <SiStagger v-else tag="tbody">
              <tr v-for="p in pending" :key="p.i" :data-i="0" class="ph" :class="{ cur: p.cur }">
                <td class="c-seq num">{{ p.i + 1 }}</td>
                <td colspan="7" class="ph-c"><span v-if="p.cur" class="scan" aria-hidden="true" /><span class="ph-t">{{ p.cur ? `正在识别第 ${p.i + 1} 个文件` : `第 ${p.i + 1} 个文件已识别` }}</span><span class="ph-bars" aria-hidden="true"><i /><i /><i /></span></td>
                <td class="c-hint"><span class="ok">—</span></td><td />
              </tr>
            </SiStagger>
          </table>
          <p v-if="stable && !rows.length" class="none">{{ unrecognized.length ? '当前清单没有可计入的发票，原因见下方“未识别”。' : '当前清单没有发票，可继续上传。' }}</p>
        </div>

        <details v-if="stable && unrecognized.length" class="unrec">
          <summary><ChevronRight :size="15" :stroke-width="2" class="chev" />未识别 <b class="num">{{ unrecognized.length }}</b> 个文件</summary>
          <ul><li v-for="(u, i) in unrecognized" :key="i"><b :title="u.name">{{ u.name }}</b><span>{{ u.reason }}</span></li></ul>
        </details>

        <p class="keep">服务器识别完成后释放原件。<template v-if="stable && expiresAt">清单会在 {{ expiresAt }} 到期。</template></p>
        </template>
      </template>
    </div>
  </section>
</template>

<style scoped>
/* 本页的排版区和清单在窄窗独立适配，保留其他页面的桌面尺寸约束。 */
:global(body:has(.inv-entry, .inv-work)) { min-width: 0; }

/* ---- 入口：票夹（内容宽 1040） ---- */
.invoice-page.inv-work-head { flex: none; width: 100%; margin-block: 0; padding-bottom: 0; }
.note { margin-bottom: 16px; }
.folder { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px; cursor: pointer; transition: transform var(--si-d3) var(--si-ease-out), box-shadow var(--si-d3) var(--si-ease-out), border-color var(--si-d3) var(--si-ease-out); }
.folder:hover { box-shadow: var(--si-shadow-2); }
.folder:focus-visible { outline: 3px solid var(--si-ring); outline-offset: 2px; }
.folder.drag { border-color: var(--si-m-inv); box-shadow: 0 0 0 4px var(--si-m-inv-soft), var(--si-shadow-2); transform: scale(1.01); }
.clip-wrap { position: relative; width: min(300px, 100%); height: 164px; margin-bottom: 8px; }
.illus { width: 100%; height: 100%; }
.f-t { color: var(--si-ink-1); font: var(--si-font-h3); }
.f-h { color: var(--si-ink-3); font: var(--si-font-meta); }
.f-b { display: inline-flex; align-items: center; gap: 6px; margin-top: 10px; padding: 0 14px; min-height: 36px; border: 1px solid var(--si-hair); border-radius: var(--el-border-radius-base); color: var(--si-ink-2); font: var(--si-font-body); }
.acts :deep(.el-button > span) { gap: 6px; }
.entry-local { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px 12px; padding: 12px 4px 0; }
.entry-local :deep(.el-button > span) { gap: 6px; }
.foot, .local-print, .windows-meta { margin: 0; color: var(--si-ink-3); font: var(--si-font-meta); }
.local-print { display: inline-flex; align-items: center; gap: 7px; min-height: 32px; padding: 0; background: none; border: 0; cursor: pointer; text-align: start; }
.local-print svg { color: var(--si-blue-ink); flex: none; }
.local-print:hover { color: var(--si-blue-ink); text-decoration: underline; }
.local-print:focus-visible, .windows-download a:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; }
.windows-download { display: grid; gap: 4px; }
.windows-meta { padding: 0 8px 6px; border-bottom: 1px solid var(--si-hair-faint); }
.windows-download a { display: flex; align-items: center; justify-content: space-between; gap: 8px; min-height: 36px; padding-inline: 8px; border-radius: var(--si-radius-control); color: var(--si-ink-1); font: var(--si-font-body); text-decoration: none; }
.windows-download a:hover { background: var(--si-hover-bg); color: var(--si-blue-ink); }
.windows-download small { font: var(--si-font-meta); color: var(--si-ink-3); }
/* 落入：小票卡从上方依次落进夹口 */
.drop { position: absolute; left: 50%; top: 40%; width: 46px; height: 32px; margin: -16px 0 0 -23px; box-sizing: border-box; padding: 8px 7px; border: 1.5px solid var(--si-m-inv); border-radius: 4px; background: var(--si-paper); box-shadow: var(--si-shadow-1); opacity: 0; animation: inv-drop 520ms var(--si-ease-out) both; animation-delay: calc(var(--i) * 45ms); }
.drop i { display: block; height: 3px; margin-bottom: 5px; border-radius: 2px; background: color-mix(in srgb, var(--si-m-inv) 38%, var(--si-surface-1)); }
.drop i + i { width: 60%; }
@keyframes inv-drop { 0% { opacity: 0; transform: translate(calc((var(--i) - 3.5) * 14px), -120px) rotate(calc((var(--i) - 3.5) * 4deg)); } 30% { opacity: 1; } 85% { opacity: 1; transform: translate(0, 8px) scale(.9); } 100% { opacity: 0; transform: translate(0, 14px) scale(.8); } }
.drop-more { position: absolute; right: 18px; top: 8px; padding: 0 8px; border-radius: var(--si-radius-badge); background: var(--si-m-inv-soft); color: var(--si-m-inv); font: var(--si-font-badge); line-height: 22px; }

/* ---- 工作区：窄带 + 清单预览 ---- */
.inv-work { display: flex; flex-direction: column; height: 100%; min-height: 0; min-width: 0; container-type: inline-size; }
.band { flex: none; inline-size: min(984px, calc(100% - 56px)); box-sizing: border-box; margin: 0 auto; border-radius: var(--si-radius-md); display: flex; align-items: center; flex-wrap: wrap; gap: 4px 16px; min-height: 48px; padding: 4px 16px; border-bottom: 1px solid var(--si-hair); background: var(--si-surface-1); }
.band-t { display: flex; align-items: baseline; flex-wrap: wrap; gap: 0 8px; }
.band-t strong { color: var(--si-ink-1); font: var(--si-font-h3); }
.band-t span { color: var(--si-ink-3); font: var(--si-font-meta); white-space: nowrap; }
.band-summary { color: var(--si-ink-2); font: var(--si-font-meta); }
.band-summary b { color: var(--si-blue-ink); }
.band-actions { display: flex; margin-inline-start: auto; flex-wrap: wrap; gap: 8px; }
.band-actions :deep(.el-button) { margin: 0; }
.band :deep(.el-button > span) { gap: 6px; }
.body { flex: 1; min-height: 0; overflow-y: auto; padding: 12px 16px 16px; }
.body > * { width: 100%; max-width: 1440px; box-sizing: border-box; margin-left: auto; margin-right: auto; }
.layout-body { display: flex; flex-direction: column; }
.layout-body > .note { flex: none; }
.views { padding: 0; background: transparent; }
.views :deep(.option) { height: 36px; border-radius: 0; padding-inline: 8px; }
.views :deep(.thumb) { top: auto; bottom: 0; height: 2px; box-shadow: none; background: var(--si-brand); }
.views :deep(.option.selected) { color: var(--si-blue-ink); }
.batch-state { flex: none; display: flex; align-items: center; flex-wrap: wrap; gap: 4px 12px; margin-bottom: 8px; }
.sum { display: flex; align-items: center; gap: 16px; min-height: 40px; margin-bottom: 12px; }
.list-summary { padding: 16px; margin-bottom: 12px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-surface-1); }
.total-label { color: var(--si-ink-2); font: var(--si-font-body); }
.total-value { display: block; margin: 4px 0 8px; color: var(--si-blue-ink); font: var(--si-font-display); font-family: var(--si-font-mono); overflow-wrap: anywhere; }
.list-actions { flex-wrap: wrap; gap: 8px 16px; margin: 0; }
.list-actions .sum-t { flex: none; }
.preview-scope { color: var(--si-ink-3); font: var(--si-font-meta); padding-inline-start: 8px; }
.hint-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; padding-block: 4px; margin-bottom: 8px; }
.list-actions .acts { margin-left: auto; }
.sum-t { flex: 1; margin: 0; color: var(--si-ink-2); font: var(--si-font-body); font-size: calc(15px * var(--si-fs)); }
.sum-t b { color: var(--si-ink-1); font-weight: 600; }
.sum-t.wait { color: var(--si-ink-3); }
.hinted { min-height: 30px; padding: 2px 10px; border: 0; border-radius: var(--si-radius-badge); background: var(--si-warn-soft); color: var(--si-warn-ink); font: inherit; cursor: pointer; transition: box-shadow var(--si-d2) var(--si-ease-out); }
.hinted b { color: inherit; }
.hinted:hover { box-shadow: inset 0 0 0 1px var(--si-warn-line); }
.hinted.on { box-shadow: inset 0 0 0 1.5px var(--si-warn); }
.hinted:focus-visible, .all:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; }
.all { margin-left: 6px; padding: 0; border: 0; background: none; color: var(--si-link, var(--si-brand)); font: var(--si-font-meta); cursor: pointer; }
.acts { flex: none; }
/* 下载完成：图标换成一枚勾，遮片从左向右退开（只动 transform） */
.dl-ic { position: relative; display: inline-grid; width: 15px; height: 15px; }
.dl-ic > * { grid-area: 1 / 1; }
.ic-a.gone { opacity: 0; }
.tick { width: 15px; height: 15px; overflow: visible; }
.tick path { fill: none; stroke: currentColor; stroke-width: 2.2; stroke-linecap: round; stroke-linejoin: round; }
.tick-m { fill: var(--el-color-primary); transform-box: fill-box; transform-origin: right; animation: inv-tick 420ms var(--si-ease-out) both; }
@keyframes inv-tick { to { transform: scaleX(0); } }
.el-button--primary:hover .tick-m { fill: var(--el-color-primary-light-3); }

/* 表格换皮：表头 13px 辅助色，行高 56，无竖线，无斑马纹 */
.tbl-wrap { overflow-x: auto; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-surface-1); }
.tbl-wrap:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; }
.tbl { width: 100%; min-width: 1100px; border-collapse: collapse; table-layout: fixed; font: var(--si-font-body); }
/* 窄窗的长清单由同一表格视口承接横、纵滚动，不必到最后一张票才能横拖。 */
@container (max-width: 1168px) {
  .long-list { display: flex; flex-direction: column; }
  .long-list > :not(.tbl-wrap) { flex: none; }
  .long-list > .list-summary { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 12px; padding: 8px 12px; }
  .long-list .list-summary > .sum-t { flex: none; }
  .long-list .total-value { margin: 0; font: var(--si-font-h2); font-family: var(--si-font-mono); }
  .long-list .list-actions { flex: 1 1 222px; min-height: 36px; }
  .long-list > .tbl-wrap { flex: 1 0 min(180px, 36dvh); min-height: 0; overflow: auto; scroll-padding-block-start: 44px; }
  .long-list .tbl { border-collapse: separate; border-spacing: 0; }
  .long-list .tbl th { position: sticky; inset-block-start: 0; z-index: 2; background: var(--si-surface-1); }
}
.tbl th, .tbl td { box-sizing: border-box; }
.tbl th { height: 44px; padding: 0 14px; border-bottom: 1px solid var(--si-hair); color: var(--si-ink-3); font: var(--si-font-meta); font-weight: 500; text-align: left; white-space: nowrap; }
.tbl td { position: relative; height: 56px; padding: 0 14px; border-bottom: 1px solid var(--si-hair-faint); overflow: hidden; color: var(--si-ink-2); text-overflow: ellipsis; white-space: nowrap; }
.tbl tbody tr:last-child td { border-bottom: 0; }
.tbl tbody tr:hover td { background: var(--si-hover-bg); }
.c-seq { width: 64px; } .c-kind { width: 112px; } .c-no { width: 204px; } .c-date { width: 116px; }
.c-op { width: 104px; }
.c-amt { width: 128px; text-align: right !important; } .c-tax { width: 112px; } .c-rate { width: 80px; white-space: nowrap; } .c-hint { width: 232px; }
.c-amt :deep(.money) { white-space: normal; overflow-wrap: anywhere; }
td.c-seller, td.c-amt { color: var(--si-ink-1); }
.mono { font-family: var(--si-font-mono); font-variant-numeric: tabular-nums; }
td.c-no { padding-block: 4px; }
.row-face { display: block; width: 100%; margin: 2px 0 4px; }
.row-face :deep(.el-select__placeholder) {
  position: static; transform: none; white-space: normal; overflow-wrap: anywhere; line-height: 1.4;
}
.row-face-option { display: block; max-inline-size: min(440px, 65vw); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.row-source { display: block; overflow: hidden; color: var(--si-ink-3); font: var(--si-font-meta); text-overflow: ellipsis; }
.num { font-variant-numeric: tabular-nums; }
.hint-b { display: inline-flex; align-items: center; gap: 6px; max-width: 100%; outline: none; }
.hint-b :deep(.si-badge) { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.hint-b:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; border-radius: var(--si-radius-badge); }
.more { flex: none; color: var(--si-warn-ink); font: var(--si-font-caption); }
.hint-full { max-width: 360px; }
.hint-full p { margin: 0; white-space: normal; }
.hint-full p + p { margin-top: 4px; }
.ok { color: var(--si-ink-4); }
.none { margin: 0; padding: 28px; color: var(--si-ink-3); text-align: center; font: var(--si-font-body); }
/* 识别中的占位行与扫描光条 */
.ph-t { color: var(--si-ink-3); font: var(--si-font-meta); }
.ph.cur .ph-t { color: var(--si-ink-1); }
.ph-bars { display: inline-flex; gap: 14px; margin-left: 24px; vertical-align: middle; }
.ph-bars i { display: block; width: 90px; height: 8px; border-radius: 4px; background: var(--si-surface-2); }
.ph-bars i:nth-child(2) { width: 140px; } .ph-bars i:nth-child(3) { width: 64px; }
.scan { position: absolute; inset: 0; overflow: hidden; pointer-events: none; }
.scan::after { content: ''; position: absolute; top: 0; bottom: 0; left: 0; width: 22%; background: linear-gradient(90deg, transparent, color-mix(in srgb, var(--si-brand-2) 22%, transparent) 60%, color-mix(in srgb, var(--si-brand-2) 55%, transparent) 96%, transparent); animation: inv-scan 1.4s var(--si-ease-io) infinite; }
.ph.cur td:first-child { box-shadow: inset 3px 0 0 var(--si-brand-2); }
@keyframes inv-scan { from { transform: translateX(-100%); } to { transform: translateX(560%); } }
html:is([data-fx="lite"], [data-fx="off"]) .scan { display: none; }

/* 未识别：折叠一行 */
.unrec { margin-top: 14px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-surface-1); }
.unrec summary { display: flex; align-items: center; gap: 6px; padding: 12px 16px; color: var(--si-ink-2); font: var(--si-font-body); list-style: none; cursor: pointer; }
.unrec summary::-webkit-details-marker { display: none; }
.unrec summary b { color: var(--si-ink-1); font-weight: 600; }
.chev { color: var(--si-ink-3); transition: transform var(--si-d2) var(--si-ease-out); }
.unrec[open] .chev { transform: rotate(90deg); }
.unrec ul { margin: 0; padding: 0 16px 12px 37px; list-style: none; }
.unrec li { display: flex; gap: 16px; padding: 6px 0; border-top: 1px solid var(--si-hair-faint); font: var(--si-font-meta); }
.unrec li b { flex: none; max-width: 40%; overflow: hidden; color: var(--si-ink-1); font-weight: 500; text-overflow: ellipsis; white-space: nowrap; }
.unrec li span { color: var(--si-ink-3); }
.keep { margin-top: 14px; color: var(--si-ink-3); font: var(--si-font-caption); }

/* 1366：号码不截断，让核对提示列窄一些（全文在悬停里） */
@media (max-width: 1400px) { .c-seq { width: 52px; } .c-kind { width: 96px; } .c-no { width: 206px; } .c-date { width: 106px; } .c-amt { width: 112px; } .c-tax { width: 96px; } .c-rate { width: 68px; } .c-hint { width: 172px; } }
@media (max-width: 640px) { .band { inline-size: calc(100% - 28px); } }
@container (max-width: 640px) {
  .band { column-gap: 8px; padding-inline: 12px; }
  .body { padding-inline: 12px; }
  .sum { flex-wrap: wrap; gap: 8px; }
  .sum:not(.list-actions) .sum-t { flex-basis: 100%; }
}
</style>
