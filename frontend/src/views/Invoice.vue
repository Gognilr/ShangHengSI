<script setup lang="ts">
import InvoiceModeTabs from '@/components/invoice/InvoiceModeTabs.vue'
// 本页持有一批原件和排版状态。浏览器只记服务器批次 ID，供刷新后查询清单。
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { ChevronRight, Download, Eraser, FileUp } from '@lucide/vue'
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
import { useFx } from '@/utils/motion'
import { saveBlob } from '@/utils/save'
import { formatClock } from '@/utils/time'
import { invoiceTrip } from '@/utils/trip'

const auth = useAuthStore()
const fx = useFx()
const windowsVersion = ref('')
const windowsSetup = '/downloads/windows/ShanghengInvoice-x64-setup.exe'
const otherWindowsPackages = [
  { label: '标准便携版', file: 'ShanghengInvoice-x64-portable.zip' },
  { label: 'OCR 安装版', file: 'ShanghengInvoice-x64-ocr-setup.exe' },
  { label: 'OCR 便携版', file: 'ShanghengInvoice-x64-ocr-portable.zip' },
]

const engine = useInvoicePrint()
const originals = shallowRef<File[]>([])
const names = shallowRef(new Map<string, string>())
const needsExtract = ref(0)
const readingFiles = ref(false)
const view = ref<'layout' | 'list'>('layout')
const viewOptions: { value: 'layout' | 'list'; label: string }[] = [
  { value: 'layout', label: '排版打印' },
  { value: 'list', label: '发票清单' },
]
const printLocked = ref(false)
const overrides = ref(new Map<string, boolean>())
const manual = ref(new Map<number, string>())
const resumed = ref(false)
// 即使旧批到期或提交失败，本次换批的文件仍使用原有排版勾选。
const replacing = ref(false)
let localSession = new AbortController()
let active = true

function releaseLocal() {
  localSession.abort()
  localSession = new AbortController()
  engine.clear()
  originals.value = []
  names.value = new Map()
  needsExtract.value = 0
  readingFiles.value = false
  drops.value = []
  dropMore.value = 0
  overrides.value.clear()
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
const upload = ref<number | null>(null)
const clearing = ref(false)
const error = ref('')
const notice = ref('')
const added = ref(0)
const work = computed(() => originals.value.length > 0 || !!batch.value)
const finished = computed(() => batch.value?.status === 'done')
const canGenerate = computed(() => originals.value.length > 0 && upload.value == null && !clearing.value
  && (!batch.value || resumed.value || batch.value.status === 'failed' || !!error.value))
const generateLabel = computed(() => replacing.value
  ? `用本次 ${originals.value.length} 个文件重新生成`
  : batch.value?.status === 'failed' || error.value ? '重新生成清单' : '生成清单')
const pollUnavailable = ref(false)
const waiting = computed(() => batch.value?.status === 'queued' || batch.value?.progress.phase === 'waiting_ocr')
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
  batch.value = null
  upload.value = null
}, { flush: 'sync' })

function forgetBatch() {
  pollUnavailable.value = false
  stopTimers()
  batch.value = null
  onlyHinted.value = false
  manual.value.clear()
  resumed.value = false
  remember(null)
}

function batchUnavailable() {
  forgetBatch()
  notice.value = '上次清单已到期或已清除。'
}

function watchBatch(id: string) {
  pollUnavailable.value = false
  stopTimers()
  batch.value = { id, status: 'queued', progress: { done: 0, total: 0 }, expires_at: '' }
  void refresh(id)
}

async function refresh(id: string) {
  if (!active || batch.value?.id !== id || clearing.value) return
  const request = ++refreshRequest
  const isCurrent = () => active && batch.value?.id === id && !clearing.value && request === refreshRequest
  try {
    const b = await invoiceApi.get(id)
    if (!isCurrent()) return
    const left = Date.parse(b.expires_at) - Date.now()
    if (left <= 0) { batchUnavailable(); return }
    pollUnavailable.value = false
    batch.value = b
    if (b.status === 'queued' || b.status === 'running') { poll = setTimeout(() => void refresh(id), 1000); return }
    if (Number.isFinite(left)) expiry = setTimeout(() => {
      if (isCurrent()) watchBatch(id)
    }, left)
  } catch (e) {
    if (!isCurrent()) return
    if ((e instanceof ApiError && e.status === 404) || Date.parse(batch.value?.expires_at ?? '') <= Date.now()) {
      batchUnavailable()
      return
    }
    pollUnavailable.value = true
    // 网络抖动：稍后再取，不重新提交批次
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
  window.addEventListener('paste', onPaste)
})
onBeforeUnmount(() => window.removeEventListener('paste', onPaste))

/* ================= 收票：拖入、点击、粘贴 ================= */
const picker = ref<HTMLInputElement>()
const dragging = ref(false)
let dragDepth = 0
const drops = ref<{ k: number; i: number }[]>([])
const dropMore = ref(0)

async function start(list: File[]) {
  if (!active || readingFiles.value || clearing.value || originals.value.length) return
  const msg = precheck(list)
  if (msg) { error.value = msg; return }
  error.value = ''
  notice.value = ''
  // 完整档：文件化作小票卡依次落进票夹（每张晚 45 ms，最多 8 张，其余写 +n），落完再收成窄带
  const anim = fx.value === 'full' && !work.value
  if (anim) {
    drops.value = list.slice(0, 8).map((_, i) => ({ k: Date.now() + i, i }))
    dropMore.value = Math.max(0, list.length - 8)
  }
  added.value = list.length
  readingFiles.value = true
  const hadBatch = !!batch.value
  const owner = localSession.signal
  const landed = anim ? new Promise(r => setTimeout(r, 560 + Math.min(list.length, 8) * 45)) : Promise.resolve()
  try {
    const { sources, needsExtract: count } = await localSources(list, owner)
    await landed
    if (owner.aborted) return
    replacing.value = hadBatch
    originals.value = list
    names.value = new Map(sources.map(source => [source.id, source.file.name]))
    needsExtract.value = count
    if (!hadBatch) view.value = 'layout'
    void engine.setSources(sources)
  } catch (e) {
    if (!owner.aborted) error.value = e instanceof Error ? e.message : '无法读取本批文件，请重新选择'
  } finally {
    if (!owner.aborted) {
      readingFiles.value = false
      drops.value = []
      dropMore.value = 0
    }
  }
}

async function generate() {
  if (!active || !canGenerate.value) return
  const owner = localSession.signal
  const previousId = batch.value?.id
  upload.value = 0
  error.value = ''
  notice.value = ''
  try {
    const { id } = await invoiceApi.upload(originals.value, (loaded, total) => {
      if (!owner.aborted) upload.value = total ? Math.round(loaded / total * 100) : 0
    })
    if (owner.aborted) return
    resumed.value = false
    onlyHinted.value = false
    manual.value.clear()
    ticked.value = 0
    notice.value = ''
    remember(id)
    watchBatch(id)
  } catch (e) {
    if (!owner.aborted) {
      error.value = e instanceof ApiError ? e.message : '上传失败，请稍后重试'
      // 失败可能发生在旧批已经被替换之后，重新确认旧批是否还在。
      if (previousId && batch.value?.id === previousId) watchBatch(previousId)
    }
  } finally {
    if (!owner.aborted) upload.value = null
  }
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
  if (files.length) void start(files)
}
function onDragEnter(e: DragEvent) { if (!e.dataTransfer?.types.includes('Files')) return; dragDepth++; dragging.value = true }
function onDragLeave() { dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) dragging.value = false }
function onDrop(e: DragEvent) {
  dragDepth = 0; dragging.value = false
  const files = Array.from(e.dataTransfer?.files ?? [])
  if (files.length) void start(files)
}
function onPaste(e: ClipboardEvent) {
  if (originals.value.length || readingFiles.value || clearing.value) return
  const t = e.target as HTMLElement | null
  if (t && (t.isContentEditable || /^(INPUT|TEXTAREA)$/.test(t.tagName))) return
  const files = Array.from(e.clipboardData?.files ?? [])
  if (!files.length) return
  e.preventDefault()
  void start(files)
}

/* ================= 结果 ================= */
const rows = computed<InvoiceRow[]>(() => batch.value?.rows ?? [])
const candidates = computed(() => new Map(rows.value.map(row => [
  row.seq, resumed.value ? [] : rowCandidates(row, engine.faces.value),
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
  return engine.faces.value.filter(face => {
    const key = faceKey(face)
    return overrides.value.get(key) ?? (replacing.value || preferred.has(key) || !suppressed.has(key))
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
  return engine.faces.value.map(face => ({
    key: faceKey(face), group: [face], label: faceLabel([face]), hinted: hints.has(names.value.get(face.sourceId) ?? ''),
  })).sort((a, b) => Number(b.hinted) - Number(a.hinted))
}
const optionsByRow = computed(() => new Map((resumed.value ? [] : rows.value).map(row => [row.seq, pickOptions(row)])))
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
const summary = computed(() => batch.value?.summary)
const fileCount = computed(() => upload.value != null || (resumed.value && originals.value.length)
  ? originals.value.length
  : batch.value?.progress.total || originals.value.length)
const unrecognized = computed(() => batch.value?.unrecognized ?? [])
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
const expiresAt = computed(() => batch.value?.expires_at ? formatClock(batch.value.expires_at) : '')
// 只在第一次看到这一批的结果时滚动金额；从别处回来直接显示
const rolled = ref(false)
watch(finished, (on, was) => {
  rolled.value = on && was === false && !resumed.value
  if (rolled.value) setTimeout(() => { rolled.value = false }, 2500)
})

const downloadingId = ref<string>()
const downloading = computed(() => !!batch.value && downloadingId.value === batch.value.id)
const ticked = ref(0)
async function download() {
  const id = batch.value?.id
  if (!id || !finished.value || downloading.value || clearing.value || upload.value != null) return
  downloadingId.value = id
  try {
    const { blob, filename } = await invoiceApi.excel(id)
    if (!active || batch.value?.id !== id || !finished.value || clearing.value || upload.value != null) return
    const res = await saveBlob(blob, filename)
    if (!active || batch.value?.id !== id) return
    if (res !== 'cancelled') {
      if (res === 'downloaded') ElMessage.success('发票清单已下载')
      if (fx.value === 'full') ticked.value++
    }
  } catch (e) {
    if (!active || batch.value?.id !== id || clearing.value) return
    if (e instanceof ApiError && e.status === 404) batchUnavailable()
    else ElMessage.error(e instanceof ApiError ? e.message : '下载失败，请稍后重试')
  } finally {
    if (downloadingId.value === id) downloadingId.value = undefined
  }
}
async function clear() {
  const id = batch.value?.id
  if (clearing.value || upload.value != null) return
  stopTimers()
  clearing.value = true
  try {
    if (id) await invoiceApi.clear(id)
  } catch (e) {
    if (!(e instanceof ApiError && e.status === 404)) {
      clearing.value = false
      if (!active) return
      ElMessage.error(e instanceof ApiError ? e.message : '清除失败，请稍后重试')
      if (id) watchBatch(id)
      return
    }
  }
  clearing.value = false
  if (!active) return
  forgetBatch()
  releaseLocal()
  replacing.value = false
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
  <section v-if="showEntry" class="inv-entry invoice-page si-stagger" @dragenter.prevent="onDragEnter" @dragover.prevent @dragleave="onDragLeave" @drop.prevent="onDrop">
    <header class="invoice-page-head">
      <div>
        <h1 class="entry-title">发票管家</h1>
        <p class="entry-lede">选一次发票，即可排版打印，也可生成 Excel 清单。</p>
      </div>
      <InvoiceModeTabs />
    </header>
    <SiNotice v-if="notice" class="note" type="info" :title="notice" closable @close="notice = ''" />
    <SiNotice v-if="error" class="note" type="error" :title="error" />
    <div ref="folder" class="folder si-hov" :class="{ drag: dragging, busy: drops.length > 0 }" role="button" tabindex="0"
      aria-label="选择发票文件，也可以拖入或按 Ctrl+V 粘贴" @click="picker?.click()" @keydown.enter.self="picker?.click()" @keydown.space.self.prevent="picker?.click()">
      <div class="clip-wrap">
        <SiIllus kind="folder" class="illus" :open="dragging" />
        <span v-for="d in drops" :key="d.k" class="drop" :style="{ '--i': d.i }" aria-hidden="true"><i /><i /></span>
        <span v-if="dropMore" class="drop-more" aria-hidden="true">+{{ dropMore }}</span>
      </div>
      <b class="f-t">{{ dragging ? '松开即可加入' : readingFiles ? `正在本机读取 ${added} 个文件` : '拖入发票，或点击选择' }}</b>
      <span class="f-h">也可以按 Ctrl+V 粘贴</span>
      <span class="f-b" aria-hidden="true"><FileUp :size="15" :stroke-width="1.75" />选择文件</span>
    </div>
    <p class="foot">PDF、OFD、XML、JPG、PNG 或 ZIP · 解开后每批最多 100 个文件 · 点击生成清单时才上传</p>
    <section v-if="windowsVersion" class="windows-download" aria-label="Windows 客户端">
      <div class="windows-actions">
        <a class="el-button" :href="windowsSetup" download>
          <Download :size="16" aria-hidden="true" />下载 Windows 客户端
        </a>
        <span class="windows-meta">标准安装版 · Windows x64 · {{ windowsVersion }}</span>
      </div>
      <details class="windows-other">
        <summary>其他版本</summary>
        <ul>
          <li v-for="item in otherWindowsPackages" :key="item.file">
            <a :href="'/downloads/windows/' + item.file" download>{{ item.label }}</a>
          </li>
        </ul>
      </details>
    </section>
  </section>

  <!-- 识别中与结果：票夹收成上方一条窄带，下方是清单预览 -->
  <section v-else class="inv-work" aria-label="发票管家">
    <InvoiceModeTabs class="invoice-work-modes" />
    <header class="band">
      <div class="band-t">
        <h1>发票管家</h1>
        <span class="num">{{ fileCount }} 个文件</span>
      </div>
      <SiSegmented v-model="view" class="views" :options="viewOptions" ariaLabel="工作视图" />
      <el-button class="band-clear" :disabled="clearing || upload != null" @click="clear"><Eraser :size="15" :stroke-width="1.75" />清除本批</el-button>
    </header>

    <div class="body" :class="{ 'layout-body': view === 'layout' }">
      <div v-if="batch || upload != null" class="batch-state">
        <SiTrip v-if="!pollUnavailable" :trip="trip" scale="bar" />
        <span v-else class="sum-t wait" role="status">暂时未取得批次状态，正在重新连接；无需重新上传。</span>
        <span v-if="upload != null" class="sum-t wait" role="status">正在把文件送进内存盘…</span>
      </div>
      <SiNotice v-if="notice" class="note" type="info" :title="notice" closable @close="notice = ''" />
      <SiNotice v-if="error" class="note" type="error" :title="error" />
      <SiNotice v-if="view === 'layout' && needsExtract" class="note" type="info"
        :title="`${needsExtract} 个条目的压缩方式无法在浏览器展开。要打印这些票面，请先解压，再选择原件。`" />
      <SiNotice v-if="resumed && !originals.length" class="note" type="info" title="清单已从服务器恢复。排版打印请重新选择原件。">
        <template #actions><el-button :loading="readingFiles" :disabled="clearing" @click="picker?.click()">重新选择原件</el-button></template>
      </SiNotice>
      <InvoiceLayout v-if="originals.length" v-show="view === 'layout'" :visible="view === 'layout'"
        :engine="engine" :selected="selected" :names="sourceLabels"
        v-model:locked="printLocked" @select="(face, checked) => overrides.set(faceKey(face), checked)" />
      <template v-if="view === 'list'">
        <SiNotice v-if="upload == null && batch?.status === 'failed'" class="note" type="error"
          :title="batch.error || '清单识别失败。可重新生成清单。'" />
        <div v-if="canGenerate" class="sum">
          <p v-if="!replacing && !batch && !error" class="sum-t">生成清单时上传本批文件，由服务器在本机识别。</p>
          <el-button type="primary" @click="generate">{{ generateLabel }}</el-button>
        </div>
        <template v-if="upload == null && batch && batch.status !== 'failed'">
        <section v-if="finished && summary" class="list-summary" aria-labelledby="total-label">
          <div v-if="resumed" class="sum-t">上次清单</div>
          <div id="total-label" class="total-label">价税合计（元）</div>
          <strong class="total-value num">{{ money(summary.total) }}</strong>
          <div class="sum list-actions">
            <span class="sum-t"><b class="num">{{ summary.count }}</b> 张</span>
            <div v-if="summary.hinted" class="hint-actions">
              <button type="button" class="hinted" :class="{ on: onlyHinted }" :aria-pressed="onlyHinted" @click="onlyHinted = !onlyHinted">有核对提示 <b class="num">{{ summary.hinted }}</b> 张</button>
              <button v-if="onlyHinted" type="button" class="all" @click="onlyHinted = false">显示全部</button>
            </div>
            <el-button v-if="summary.count" class="acts" :type="canGenerate ? 'default' : 'primary'" :disabled="clearing" :loading="downloading" @click="download">
              <span v-if="!downloading" class="dl-ic" aria-hidden="true"><Download :size="15" :stroke-width="1.75" class="ic-a" :class="{ gone: ticked }" /><svg v-if="ticked" :key="ticked" class="tick" viewBox="0 0 16 16"><path d="M3 8.5l3.2 3L13 4.5" /><rect class="tick-m" x="1" y="1" width="14" height="14" /></svg></span>
              下载 Excel 清单
            </el-button>
          </div>
        </section>
        <p v-else-if="!finished" v-show="!pollUnavailable" class="sum-t wait" role="status">{{ resumed && !batch.progress.total ? '正在查询上次批次…' : waiting ? '本批已接收，轮到后自动识别。可以先去排版，也可以清除本批。' : '正在本机识别，可以先去排版' }}</p>

        <div class="tbl-wrap" role="region" aria-label="发票清单预览" tabindex="0">
          <table class="tbl">
            <thead><tr>
              <th class="c-seq">序号</th><th class="c-kind">票种</th><th class="c-no">发票号码</th><th class="c-date">开票日期</th>
              <th>销售方</th><th class="c-amt">价税合计</th><th class="c-rate">税率</th><th class="c-amt c-tax">税额</th><th class="c-hint">核对提示</th>
            </tr></thead>
            <SiStagger v-if="finished" tag="tbody">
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
              </tr>
            </SiStagger>
            <SiStagger v-else tag="tbody">
              <tr v-for="p in pending" :key="p.i" :data-i="0" class="ph" :class="{ cur: p.cur }">
                <td class="c-seq num">{{ p.i + 1 }}</td>
                <td colspan="7" class="ph-c"><span v-if="p.cur" class="scan" aria-hidden="true" /><span class="ph-t">{{ p.cur ? `正在识别第 ${p.i + 1} 个文件` : `第 ${p.i + 1} 个文件已识别` }}</span><span class="ph-bars" aria-hidden="true"><i /><i /><i /></span></td>
                <td class="c-hint"><span class="ok">—</span></td>
              </tr>
            </SiStagger>
          </table>
          <p v-if="finished && !rows.length" class="none">这一批没有识别出发票，原因见下方“未识别”。</p>
        </div>

        <details v-if="finished && unrecognized.length" class="unrec">
          <summary><ChevronRight :size="15" :stroke-width="2" class="chev" />未识别 <b class="num">{{ unrecognized.length }}</b> 个文件</summary>
          <ul><li v-for="(u, i) in unrecognized" :key="i"><b :title="u.name">{{ u.name }}</b><span>{{ u.reason }}</span></li></ul>
        </details>

        <p class="keep">服务器识别完成后释放原件。<template v-if="finished && expiresAt">这一批的清单将在 {{ expiresAt }} 清除。</template></p>
        </template>
      </template>
    </div>
  </section>
</template>

<style scoped>
/* 本页的排版区和清单在窄窗独立适配，保留其他页面的桌面尺寸约束。 */
:global(body:has(.inv-entry, .inv-work)) { min-width: 0; }

/* ---- 入口：票夹（内容宽 1040） ---- */
.invoice-work-modes { padding: 12px 16px; }
.note { margin-bottom: 16px; }
.folder { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px; height: 340px; padding: 0 24px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-sheet); background: var(--si-surface-1); box-shadow: var(--si-shadow-1); cursor: pointer; transition: transform var(--si-d3) var(--si-ease-out), box-shadow var(--si-d3) var(--si-ease-out), border-color var(--si-d3) var(--si-ease-out); }
.folder:hover { box-shadow: var(--si-shadow-2); }
.folder:focus-visible { outline: 3px solid var(--si-ring); outline-offset: 2px; }
.folder.drag { border-color: var(--si-m-inv); box-shadow: 0 0 0 4px var(--si-m-inv-soft), var(--si-shadow-2); transform: scale(1.01); }
.clip-wrap { position: relative; width: min(300px, 100%); height: 164px; margin-bottom: 8px; }
.illus { width: 100%; height: 100%; }
.f-t { color: var(--si-ink-1); font: var(--si-font-h3); }
.f-h { color: var(--si-ink-3); font: var(--si-font-meta); }
.f-b { display: inline-flex; align-items: center; gap: 6px; margin-top: 10px; padding: 0 14px; min-height: 36px; border: 1px solid var(--si-hair); border-radius: var(--el-border-radius-base); color: var(--si-ink-2); font: var(--si-font-body); }
.acts :deep(.el-button > span) { gap: 6px; }
.foot { margin: 20px 0 0; color: var(--si-ink-3); font: var(--si-font-meta); text-align: center; }
.windows-download { display: grid; justify-items: center; gap: 8px; margin-top: 24px; }
.windows-actions { display: flex; align-items: center; justify-content: center; flex-wrap: wrap; gap: 8px 12px; }
.windows-actions a { gap: 6px; text-decoration: none; }
.windows-meta, .windows-other { color: var(--si-ink-3); font: var(--si-font-meta); }
.windows-other summary { cursor: pointer; text-align: center; }
.windows-other ul { display: flex; justify-content: center; flex-wrap: wrap; gap: 4px 16px; margin: 8px 0 0; padding: 0; list-style: none; }
.windows-other a { color: var(--si-blue-ink); }
.windows-download :is(a, summary):focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; }
/* 落入：小票卡从上方依次落进夹口 */
.drop { position: absolute; left: 50%; top: 40%; width: 46px; height: 32px; margin: -16px 0 0 -23px; box-sizing: border-box; padding: 8px 7px; border: 1.5px solid var(--si-m-inv); border-radius: 4px; background: var(--si-paper); box-shadow: var(--si-shadow-1); opacity: 0; animation: inv-drop 520ms var(--si-ease-out) both; animation-delay: calc(var(--i) * 45ms); }
.drop i { display: block; height: 3px; margin-bottom: 5px; border-radius: 2px; background: color-mix(in srgb, var(--si-m-inv) 38%, var(--si-surface-1)); }
.drop i + i { width: 60%; }
@keyframes inv-drop { 0% { opacity: 0; transform: translate(calc((var(--i) - 3.5) * 14px), -120px) rotate(calc((var(--i) - 3.5) * 4deg)); } 30% { opacity: 1; } 85% { opacity: 1; transform: translate(0, 8px) scale(.9); } 100% { opacity: 0; transform: translate(0, 14px) scale(.8); } }
.drop-more { position: absolute; right: 18px; top: 8px; padding: 0 8px; border-radius: var(--si-radius-badge); background: var(--si-m-inv-soft); color: var(--si-m-inv); font: var(--si-font-badge); line-height: 22px; }

/* ---- 工作区：窄带 + 清单预览 ---- */
.inv-work { display: flex; flex-direction: column; height: 100%; min-height: 0; min-width: 0; container-type: inline-size; }
.band { flex: none; display: flex; align-items: center; flex-wrap: wrap; gap: 4px 16px; min-height: 48px; padding: 4px 16px; border-bottom: 1px solid var(--si-hair); background: var(--si-surface-1); }
.band-t { display: flex; align-items: baseline; flex-wrap: wrap; gap: 0 8px; }
.band-t h1 { margin: 0; color: var(--si-ink-1); font: var(--si-font-h2); }
.band-t span { color: var(--si-ink-3); font: var(--si-font-meta); white-space: nowrap; }
.band-clear { margin-left: auto; }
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
.hint-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; }
.list-actions .acts { margin-left: auto; }
.sum-t { flex: 1; margin: 0; color: var(--si-ink-2); font: var(--si-font-body); font-size: calc(15px * var(--si-fs)); }
.sum-t b { color: var(--si-ink-1); font-weight: 600; }
.sum-t.wait { color: var(--si-ink-3); }
.hinted { padding: 2px 10px; border: 0; border-radius: var(--si-radius-badge); background: var(--si-warn-soft); color: var(--si-warn-ink); font: inherit; cursor: pointer; transition: box-shadow var(--si-d2) var(--si-ease-out); }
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
.tbl { width: 100%; min-width: 1010px; border-collapse: collapse; table-layout: fixed; font: var(--si-font-body); }
.tbl th, .tbl td { box-sizing: border-box; }
.tbl th { height: 44px; padding: 0 14px; border-bottom: 1px solid var(--si-hair); color: var(--si-ink-3); font: var(--si-font-meta); font-weight: 500; text-align: left; white-space: nowrap; }
.tbl td { position: relative; height: 56px; padding: 0 14px; border-bottom: 1px solid var(--si-hair-faint); overflow: hidden; color: var(--si-ink-2); text-overflow: ellipsis; white-space: nowrap; }
.tbl tbody tr:last-child td { border-bottom: 0; }
.tbl tbody tr:hover td { background: var(--si-hover-bg); }
.c-seq { width: 64px; } .c-kind { width: 112px; } .c-no { width: 204px; } .c-date { width: 116px; }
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
@container (max-width: 640px) {
  .band { column-gap: 8px; padding-inline: 12px; }
  .body { padding-inline: 12px; }
  .sum { flex-wrap: wrap; gap: 8px; }
  .sum:not(.list-actions) .sum-t { flex-basis: 100%; }
}
</style>
