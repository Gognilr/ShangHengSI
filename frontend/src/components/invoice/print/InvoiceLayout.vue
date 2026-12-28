<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, shallowRef, watch } from 'vue'
import {
  ArrowDown, ArrowUp, ChevronLeft, ChevronRight, Download, Filter, Grid2x2, Minus, Plus, Printer,
  RefreshCw, RotateCw, ScanSearch, SlidersHorizontal, Table2, Trash2, Undo2,
} from '@lucide/vue'
import type { InvoiceRow } from '@/api/invoice'
import SiNotice from '@/components/ui/SiNotice.vue'
import { platform, type PrinterInfo } from '@/platform'
import InvoicePrintPreview from './InvoicePrintPreview.vue'
import InvoiceSummaryModal from './InvoiceSummaryModal.vue'
import type { InvoiceFace } from './faces'
import { faceKey } from './selection'
import {
  CATEGORY_LABELS, extractLocalTicketMeta, resolveTicketMeta, summarizeLogicalAmounts,
  type InvoiceCategory, type TicketMeta,
} from './localMeta'
import {
  createAllGroupSettings, defaultVoucherLayout, formatPaperSize, fullSheetLayout, groupInvoicePages,
  invoicePreviewPages, label, outputs, paperOptions, preferredPaperTab, suggestedPaper,
  type Output, type Paper, type PaperGroup, type PreviewPage, type PreviewPaper, type Ticket,
} from './paperGroups'
import type { InvoicePrint } from './useInvoicePrint'

const props = defineProps<{
  engine: InvoicePrint
  selected: readonly InvoiceFace[]
  names: ReadonlyMap<string, string>
  sources: ReadonlyMap<string, File>
  rows: readonly InvoiceRow[]
  visible: boolean
  hiddenFaces: ReadonlySet<string>
  /** 匿名工具箱模式：所有偏好仅留存当前页面内存，不读写 localStorage。 */
  ephemeralPrefs?: boolean
}>()
const locked = defineModel<boolean>('locked', { required: true })
const emit = defineEmits<{ select: [face: InvoiceFace, selected: boolean]; remove: [face: InvoiceFace] }>()

const isDesktop = platform.isDesktop
const busy = ref('')
const error = ref('')
const notice = ref('')
const frozen = shallowRef<PaperGroup>()
const disabled = computed(() => !!busy.value || !!frozen.value)
watch(disabled, value => { locked.value = value }, { flush: 'sync' })

// 仅编辑本次打印队列的副本，不改原件和清单。批次清空时随组件释放。
const tickets = ref<Ticket[]>([])
const overrides = reactive(new Map<string, Paper>())
const printedKeys = reactive(new Set<string>())
const localMetaMap = reactive(new Map<string, Partial<TicketMeta>>())
const editedMetaMap = reactive(new Map<string, Partial<TicketMeta>>())

let metaToken = 0
const paperOf = (face: Ticket): PreviewPaper => overrides.get(faceKey(face)) ?? suggestedPaper(face) ?? 'pending'
const tabs: PreviewPaper[] = [...paperOptions, 'pending']
const tab = ref<PreviewPaper | 'all'>('all')
const userPickedAll = ref(false)

const counts = computed(() => {
  const result = {
    a4: 0, landscape: 0, voucher210: 0, voucher: 0, a5: 0, b5: 0, letter: 0, legal: 0, custom: 0,
    pending: 0, all: tickets.value.length,
  } as Record<PreviewPaper | 'all', number>
  for (const f of tickets.value) result[paperOf(f)]++
  return result
})

function switchTab(next: PreviewPaper | 'all') {
  userPickedAll.value = next === 'all'
  tab.value = next
}

watch([props.engine.faces, () => props.hiddenFaces], ([faces, hidden]) => {
  const existing = new Set(tickets.value.map(faceKey))
  const visible = faces.filter(face => !hidden.has(faceKey(face)))
  const next = new Set(visible.map(faceKey))
  tickets.value = [...tickets.value.filter(face => next.has(faceKey(face))),
    ...visible.filter(face => !existing.has(faceKey(face))).map(face => ({ ...face, copies: 1 }))]
  if (faces.length) {
    // 保留已调纸型、排序、份数和手改字段；新票只追加，未完成的提取重新排上。
    void runLocalMetaExtraction(visible.filter(face => !localMetaMap.has(faceKey(face))))
  } else {
    metaToken++
    userPickedAll.value = false
    localMetaMap.clear()
    editedMetaMap.clear()
    printedKeys.clear()
    overrides.clear()
    tab.value = 'all'
  }
}, { immediate: true })

watch(counts, value => {
  if (frozen.value) return
  if (tab.value === 'all') {
    if (!userPickedAll.value && value.all > 0) tab.value = preferredPaperTab(value)
    return
  }
  if (!value[tab.value]) {
    userPickedAll.value = false
    tab.value = preferredPaperTab(value)
  }
})

// 桌面端与票据汇总：零上传本机提取 PDF 文字层与 XML 字段
async function runLocalMetaExtraction(faces: readonly InvoiceFace[]) {
  const token = ++metaToken
  for (const face of faces) {
    if (token !== metaToken) return
    const file = props.sources.get(face.sourceId)
    if (!file || (face.kind !== 'pdf' && face.kind !== 'xml')) continue
    const meta = await extractLocalTicketMeta(file, face.kind, face.page)
    if (token !== metaToken) return
    if (Object.keys(meta).length) localMetaMap.set(faceKey(face), meta)
  }
}

// 关联服务端清单行
const rowsByFace = computed(() => {
  const map = new Map<string, Set<InvoiceRow>>()
  for (const f of tickets.value) {
    const matched = props.rows.filter(row => row.sources?.some(r =>
      r.source_id === f.sourceId && (r.page === null || r.page === f.page)))
    if (matched.length) map.set(faceKey(f), new Set(matched))
  }
  return map
})

function metaOf(f: Ticket): TicketMeta {
  const key = faceKey(f)
  const rows = rowsByFace.value.get(key)
  const serverRow = rows?.size === 1 ? [...rows][0] : undefined
  return resolveTicketMeta(
    f,
    props.names.get(f.sourceId) ?? '票面',
    localMetaMap.get(key),
    serverRow,
    editedMetaMap.get(key),
  )
}

function updateMeta(key: string, field: keyof TicketMeta, value: string) {
  const prev = editedMetaMap.get(key) ?? {}
  editedMetaMap.set(key, { ...prev, [field]: value })
}

// 筛选与排序（对齐原版 OCR 客户端）
const filterOpen = ref(false)
const categoryFilter = ref<InvoiceCategory | 'all'>('all')
const formatFilter = ref<'all' | InvoiceFace['kind']>('all')
const printedFilter = ref<'all' | 'unprinted' | 'printed'>('all')
const hasActiveFilter = computed(() =>
  categoryFilter.value !== 'all' || formatFilter.value !== 'all' || printedFilter.value !== 'all',
)
function resetFilters() {
  categoryFilter.value = 'all'
  formatFilter.value = 'all'
  printedFilter.value = 'all'
}

const scope = computed(() => {
  return tickets.value.filter(f => {
    if (tab.value !== 'all' && tab.value !== paperOf(f)) return false
    if (formatFilter.value !== 'all' && f.kind !== formatFilter.value) return false
    if (printedFilter.value === 'printed' && !printedKeys.has(faceKey(f))) return false
    if (printedFilter.value === 'unprinted' && printedKeys.has(faceKey(f))) return false
    if (categoryFilter.value !== 'all' && metaOf(f).category !== categoryFilter.value) return false
    return true
  })
})

function sortTickets(mode: 'date-asc' | 'date-desc' | 'type') {
  const list = [...tickets.value]
  if (mode === 'type') {
    const order: InvoiceCategory[] = ['special', 'plain', 'ticket', 'toll', 'medical', 'nontax', 'other']
    list.sort((a, b) => order.indexOf(metaOf(a).category) - order.indexOf(metaOf(b).category))
  } else {
    const dir = mode === 'date-asc' ? 1 : -1
    list.sort((a, b) => (metaOf(a).invoiceDate || '9999-99-99').localeCompare(metaOf(b).invoiceDate || '9999-99-99') * dir)
  }
  tickets.value = list
  notice.value = mode === 'type' ? '已按发票类型分组排序。' : mode === 'date-asc' ? '已按开票日期从旧到新排序。' : '已按开票日期从新到旧排序。'
}

const selected = computed(() => new Set(props.selected.map(faceKey)))
const checked = computed(() => scope.value.filter(f => selected.value.has(faceKey(f))))

// 纸型分组设置
const config = reactive(createAllGroupSettings())
const settings = computed(() => tab.value === 'all' || tab.value === 'pending' ? undefined : config[tab.value])
const layout = computed(() => settings.value?.layout)
const groups = computed(() => groupInvoicePages(checked.value, paperOf, config))
const group = computed(() => frozen.value ?? groups.value.find(g => g.paper === tab.value))
const pages = computed(() => invoicePreviewPages(scope.value, frozen.value ? [frozen.value] : groups.value, paperOf))

// 打印设备与打印参数（持久化常用偏好）
const PRINT_PREFS_KEY = 'si-invoice-print-prefs-v1'
const PARAMS_OPEN_KEY = 'si-invoice-params-open-v1'
interface PrintPrefs {
  printerName: string
  printMode: 'confirm' | 'pdfium' | 'system'
  duplex: boolean
  collate: boolean
  compatFlat: boolean
  strictPaper: boolean
}
function loadPrintPrefs(): PrintPrefs {
  if (!props.ephemeralPrefs) {
    try {
      const raw = localStorage.getItem(PRINT_PREFS_KEY)
      if (raw) return { printerName: '', printMode: 'confirm', duplex: false, collate: true, compatFlat: false, strictPaper: false, ...JSON.parse(raw) }
    } catch { /* ignore */ }
  }
  return { printerName: '', printMode: 'confirm', duplex: false, collate: true, compatFlat: false, strictPaper: false }
}
const printPrefs = reactive<PrintPrefs>(loadPrintPrefs())
watch(printPrefs, val => {
  if (props.ephemeralPrefs) return
  try { localStorage.setItem(PRINT_PREFS_KEY, JSON.stringify(val)) } catch { /* ignore */ }
}, { deep: true })

const printers = ref<PrinterInfo[]>([])
const defaultPrinter = ref<string | null>(null)
const pdfiumAvailable = ref(false)
const loadingPrinters = ref(false)

async function refreshPrinters() {
  if (!isDesktop || loadingPrinters.value) return
  loadingPrinters.value = true
  try {
    const state = await platform.print.listPrinters()
    printers.value = state.printers
    defaultPrinter.value = state.defaultPrinter
    pdfiumAvailable.value = state.pdfiumAvailable
    if (printPrefs.printerName && !state.printers.some(p => p.name === printPrefs.printerName)) {
      printPrefs.printerName = ''
    }
  } finally {
    loadingPrinters.value = false
  }
}

// 宽屏右侧常驻参数面板，窄屏自动用抽屉
const isWide = ref(typeof window !== 'undefined' ? window.innerWidth >= 1280 : true)
const paramsOpen = ref<boolean>((() => {
  if (!props.ephemeralPrefs) {
    try {
      const saved = localStorage.getItem(PARAMS_OPEN_KEY)
      if (saved !== null) return saved === '1'
    } catch { /* ignore */ }
  }
  return true
})())
const paramsTab = ref<'layout' | 'print'>('layout')

function onResize() { isWide.value = window.innerWidth >= 1280 }
onMounted(() => {
  window.addEventListener('resize', onResize)
  if (isDesktop) void refreshPrinters()
})
onUnmounted(() => window.removeEventListener('resize', onResize))
watch(paramsOpen, val => {
  if (props.ephemeralPrefs) return
  try { localStorage.setItem(PARAMS_OPEN_KEY, val ? '1' : '0') } catch { /* ignore */ }
})

const index = ref(0)
const active = ref('')
const page = computed(() => pages.value[index.value])
const grid = ref(false)
const zoom = ref(100)
const stage = ref<HTMLElement>()
const list = ref<HTMLElement>()
const batchCopies = ref(1)
const duplicates = ref(new Set<string>())
const removePrompt = ref<Ticket[]>([])
const summaryOpen = ref(false)
const confirmOpen = ref(false)
const edges = { top: '上', right: '右', bottom: '下', left: '左' } as const
const presets = [[1, 1], [2, 1], [1, 2], [2, 2], [3, 2], [3, 3]]
const caption = (f: Ticket) => `${props.names.get(f.sourceId) ?? '票面'} · 第 ${f.page} 页`

function pageLabel(p: PreviewPage) {
  if (!p.sheet) return label(p.paper) + (p.paper === 'pending' ? ' · 原页' : ' · 未排版')
  const { paperWidthMm, paperHeightMm } = p.sheet.layout
  const out = config[p.paper as Paper].output
  return (out === 'custom' ? '自定义' : outputs[out].label) + ' · ' + formatPaperSize(paperWidthMm, paperHeightMm)
}

function go(i: number, key?: string) {
  index.value = Math.max(0, Math.min(i, pages.value.length - 1))
  const faces = page.value?.faces ?? []
  active.value = key && faces.some(f => faceKey(f) === key) ? key : faces.length ? faceKey(faces[0]) : ''
}
watch(pages, () => go(index.value, active.value))
watch(tab, () => {
  go(0)
  duplicates.value.clear()
  error.value = notice.value = ''
  if (stage.value) stage.value.scrollTop = 0
})

function locate(f: Ticket) {
  go(pages.value.findIndex(p => p.faces.some(item => faceKey(item) === faceKey(f))), faceKey(f))
  if (grid.value) stage.value?.querySelectorAll('article')[index.value]?.scrollIntoView({ block: 'nearest' })
}
function assign(faces: Ticket[], output: string) {
  for (const f of faces) {
    if (output === 'auto') overrides.delete(faceKey(f))
    else overrides.set(faceKey(f), output as Paper)
  }
  duplicates.value.clear()
  notice.value = ''
}
function move(f: Ticket, direction: number) {
  const other = scope.value.filter(t => paperOf(t) === paperOf(f))
  const peer = other[other.indexOf(f) + direction]
  if (!peer) return
  duplicates.value.clear()
  notice.value = ''
  const i = tickets.value.indexOf(f), j = tickets.value.indexOf(peer)
  tickets.value[i] = peer
  tickets.value[j] = f
  locate(f)
}
function remove() {
  const items = new Set(removePrompt.value.map(faceKey))
  tickets.value = tickets.value.filter(f => !items.has(faceKey(f)))
  removePrompt.value.forEach(f => emit('remove', f))
  removePrompt.value = []
  duplicates.value.clear()
  notice.value = ''
}
function outputPaper(output: Output) {
  const s = settings.value!
  s.output = output
  if (output === 'custom') return
  const { width, height } = outputs[output]
  const base = output === 'voucher' || output === 'voucher210'
    ? defaultVoucherLayout(width, height)
    : fullSheetLayout(width, height)
  Object.assign(s.layout, { paperWidthMm: width, paperHeightMm: height, margins: base.margins })
}
function preset(rows: number, columns: number) {
  if (!layout.value) return
  Object.assign(layout.value, { rows, columns, fit: rows * columns === 1 ? 'shrink' : 'contain' })
  go(0)
}
function setMarginsAll(mm: number) {
  if (!layout.value) return
  layout.value.margins = { top: mm, right: mm, bottom: mm, left: mm }
}

const slot = computed(() => page.value?.sheet && tickets.value.find(f => faceKey(f) === active.value))
function adjust(key: string, dx: number, dy: number) {
  const f = slot.value
  if (!f || disabled.value || faceKey(f) !== key || (!dx && !dy)) return
  f.offsetXMm = +((f.offsetXMm ?? 0) + dx).toFixed(1)
  f.offsetYMm = +((f.offsetYMm ?? 0) + dy).toFixed(1)
}
function scale(step: number) {
  const f = slot.value
  if (f) f.scale = Math.min(3, Math.max(.1, +((f.scale ?? 1) + step).toFixed(2)))
}
function applySlotToGroup() {
  const f = slot.value
  if (!f) return
  for (const item of scope.value) {
    item.scale = f.scale ?? 1
    item.offsetXMm = f.offsetXMm ?? 0
    item.offsetYMm = f.offsetYMm ?? 0
  }
  notice.value = '已将当前票面的缩放与偏移应用到本组全部票面。'
}

// 票据汇总数据（融合本机提取、服务端清单与手工编辑）
// 核算全批已勾选票据，不随纸型或显示筛选切换；打印仍按所在纸型输出。
const checkedSummaryItems = computed(() =>
  tickets.value.filter(ticket => selected.value.has(faceKey(ticket))).map(ticket => ({ ticket, meta: metaOf(ticket) })),
)
const amount = computed(() => {
  const res = summarizeLogicalAmounts(checkedSummaryItems.value.map(i => ({ face: i.ticket, meta: i.meta })))
  return {
    text: res.amountCount ? `¥${res.totalTax}` : '未取得金额',
    count: res.amountCount,
    logicalCount: res.logicalCount,
    missing: Math.max(0, res.logicalCount - res.amountCount),
  }
})

// 只比较本批原件，不上传。相同字节必须是同一页；同号多页不互判为重复。
async function checkDuplicates() {
  busy.value = '正在本机查重'
  error.value = notice.value = ''
  duplicates.value.clear()
  const seen = new Map<string, string>()
  const hashes = new Map<string, string>()
  const extras = new Set<string>()
  try {
    for (const f of scope.value) {
      if (!hashes.has(f.sourceId)) {
        const file = props.sources.get(f.sourceId)
        if (!file) throw new Error()
        const bytes = await crypto.subtle.digest('SHA-256', await file.arrayBuffer())
        hashes.set(f.sourceId, Array.from(new Uint8Array(bytes)).join('.'))
      }
      const keys = [`file:${hashes.get(f.sourceId)}:${f.page}`]
      const m = metaOf(f)
      if (m.invoiceNo) keys.push(`no:${m.invoiceCode}:${m.invoiceNo}:${f.page}`)
      if (keys.some(key => seen.has(key) && seen.get(key) !== f.sourceId)) extras.add(faceKey(f))
      for (const key of keys) if (!seen.has(key)) seen.set(key, f.sourceId)
    }
    duplicates.value = extras
    notice.value = (extras.size ? `标记 ${extras.size} 个疑似重复票面，请核对后移除。` : '未发现重复票面。')
      + '按同文件或同票号的相同页序比对。'
  } catch {
    error.value = '未能完成本机查重，请重新选择原件。'
  } finally { busy.value = '' }
}

const activePrinterLabel = computed(() =>
  printPrefs.printerName || (defaultPrinter.value ? `${defaultPrinter.value}（默认）` : '系统默认打印机'),
)

function triggerPrint() {
  const current = group.value
  if (busy.value || !current?.sheets.length || current.error || !settings.value) return
  if (isDesktop && printPrefs.printMode === 'confirm' && pdfiumAvailable.value && !frozen.value) {
    confirmOpen.value = true
    return
  }
  void output(true)
}

async function output(print: boolean, forceMode?: 'pdfium' | 'system') {
  const current = group.value
  if (busy.value || !current?.sheets.length || current.error || !settings.value) return
  const retry = !!frozen.value
  busy.value = print ? '正在本机准备打印' : '正在本机生成 PDF'
  error.value = notice.value = ''
  try {
    if (print) {
      frozen.value = current
      const mode: 'pdfium' | 'system' = forceMode
        ?? (!isDesktop || !pdfiumAvailable.value || printPrefs.printMode === 'system' ? 'system' : 'pdfium')
      const res = await props.engine.print(current.sheets, {
        copies: current.copies,
        printerName: printPrefs.printerName || null,
        duplex: printPrefs.duplex,
        collate: printPrefs.collate,
        colorMode: settings.value.layout.colorMode ?? 'color',
        compatFlat: printPrefs.compatFlat,
        strictPaper: printPrefs.strictPaper,
        forceCustom: settings.value.output === 'custom' || settings.value.output === 'voucher' || settings.value.output === 'voucher210',
        printMode: mode,
      })
      for (const sheet of current.sheets) {
        for (const face of sheet.placements) printedKeys.add(faceKey(face))
      }
      notice.value = res.warnings ? `${res.message}（${res.warnings}）` : res.message
    } else {
      await props.engine.savePdf(current.sheets, `发票排版-${label(current.paper)}.pdf`)
    }
  } catch (e) {
    if (!retry) frozen.value = undefined
    if (!(e instanceof DOMException && e.name === 'AbortError')) {
      error.value = e instanceof Error ? e.message : '输出失败，请重试'
    }
  } finally { busy.value = '' }
}

function confirmDesktopPrint() {
  confirmOpen.value = false
  void output(true, 'pdfium')
}

function finish(confirmed: boolean) {
  frozen.value = undefined
  notice.value = confirmed ? '已确认本组出纸。' : '已结束跟踪，请核对是否出纸，避免重复打印。'
}

watch(active, async () => {
  await nextTick()
  if (props.visible) list.value?.querySelector('.is-active')?.scrollIntoView({ block: 'nearest' })
})
</script>

<template>
  <div class="layout">
    <SiNotice v-for="failure in engine.errors.value" :key="failure.sourceId" type="error"
      :title="(names.get(failure.sourceId) ?? '票面') + ' · ' + failure.message" />
    <template v-if="tickets.length">
      <header class="bar">
        <nav aria-label="纸型分组">
          <button :aria-pressed="tab === 'all'" :disabled="disabled" @click="switchTab('all')">全部 {{ counts.all }}</button>
          <template v-for="key in tabs" :key="key">
            <button v-if="counts[key]" :aria-pressed="tab === key" :disabled="disabled" @click="switchTab(key)">
              {{ label(key) }} {{ counts[key] }}
            </button>
          </template>
        </nav>
        <div v-if="frozen" class="tools">
          <span>请核对 {{ label(frozen.paper) }}组是否出纸</span>
          <el-button :disabled="!!busy" @click="finish(false)">结束跟踪</el-button>
          <el-button :disabled="!!busy" @click="output(true)">重试本组</el-button>
          <el-button type="primary" :disabled="!!busy" @click="finish(true)">确认本组出纸</el-button>
        </div>
        <div v-else-if="layout && settings" class="tools">
          <select aria-label="输出纸型" :value="settings.output" :disabled="disabled"
            @change="outputPaper(($event.target as HTMLSelectElement).value as Output)">
            <option v-for="(spec, id) in outputs" :key="id" :value="id">{{ spec.label }}</option>
            <option value="custom">自定义</option>
          </select>
          <template v-if="settings.output === 'custom'">
            <input type="number" aria-label="自定义宽度" v-model.number="layout.paperWidthMm" min="10" max="1000" :disabled="disabled" />
            × <input type="number" aria-label="自定义高度" v-model.number="layout.paperHeightMm" min="10" max="1000" :disabled="disabled" /> mm
          </template>
          <el-button size="small" :disabled="disabled || !group?.sheets.length" @click="output(false)"><Download />另存 PDF</el-button>
          <el-button type="primary" size="small" :disabled="disabled || !group?.sheets.length" @click="triggerPrint"><Printer />打印本组</el-button>
          <el-button size="small" :type="paramsOpen ? 'primary' : 'default'" :plain="paramsOpen" @click="paramsOpen = !paramsOpen">
            <SlidersHorizontal />打印参数
          </el-button>
        </div>
        <div v-else class="tools">
          <span>{{ tab === 'all' ? '切换到具体纸型组，分别打印或另存 PDF' : '请先在左侧分配纸型' }}</span>
          <el-button size="small" @click="paramsOpen = !paramsOpen"><SlidersHorizontal />打印参数</el-button>
        </div>
      </header>

      <SiNotice v-if="error || group?.error" type="error" :title="error || group?.error || ''" />
      <div v-if="notice || busy" class="message" role="status">
        {{ busy || notice }}
        <button v-if="duplicates.size" :disabled="disabled" @click="scope.forEach(f => emit('select', f, duplicates.has(faceKey(f))))">仅勾选重复项</button>
        <button v-if="!busy" @click="notice = ''">关闭</button>
      </div>

      <div class="workspace" :class="{ 'with-params': isWide && paramsOpen }">
        <!-- 左侧：票面队列 -->
        <section class="queue" aria-label="排版票面">
          <div class="bulk tools">
            <label><input type="checkbox" :checked="scope.length > 0 && checked.length === scope.length"
              :indeterminate="checked.length > 0 && checked.length < scope.length" :disabled="disabled"
              @change="scope.forEach(f => emit('select', f, ($event.target as HTMLInputElement).checked))" />全选 {{ checked.length }}/{{ scope.length }}</label>
            <button :disabled="disabled" @click="checkDuplicates"><ScanSearch />查重</button>
            <button class="danger" :disabled="disabled || !checked.length" @click="removePrompt = checked"><Trash2 />删除</button>
            <input aria-label="批量份数" v-model.number="batchCopies" type="number" min="1" max="100" :disabled="disabled" />
            <button :disabled="disabled || !checked.length || !Number.isInteger(batchCopies) || batchCopies < 1 || batchCopies > 100"
              @click="checked.forEach(f => f.copies = batchCopies)">应用份数</button>
            <select aria-label="批量改纸型" :disabled="disabled || !checked.length"
              @change="assign(checked, ($event.target as HTMLSelectElement).value); ($event.target as HTMLSelectElement).value = ''">
              <option value="" disabled selected>批量改组</option>
              <option value="auto">自动识别</option>
              <option v-for="p in paperOptions" :key="p" :value="p">{{ label(p) }}</option>
            </select>
          </div>

          <!-- 筛选与排序条（桌面端默认可用，对齐原版 OCR 版） -->
          <div class="filter-bar">
            <button type="button" class="filter-toggle" :aria-expanded="filterOpen" @click="filterOpen = !filterOpen">
              <Filter :size="14" />筛选与排序
              <span v-if="hasActiveFilter" class="dot" />
            </button>
            <select aria-label="列表排序" class="sort-sel" :disabled="disabled"
              @change="sortTickets(($event.target as HTMLSelectElement).value as 'date-asc' | 'date-desc' | 'type'); ($event.target as HTMLSelectElement).value = ''">
              <option value="" disabled selected>排序</option>
              <option value="date-asc">日期 旧→新</option>
              <option value="date-desc">日期 新→旧</option>
              <option value="type">按发票类型</option>
            </select>
            <button v-if="hasActiveFilter" type="button" class="clear-filter" @click="resetFilters">重置</button>
          </div>
          <div v-if="filterOpen" class="filter-panel">
            <div class="chip-row">
              <button v-for="(txt, k) in CATEGORY_LABELS" :key="k" type="button" class="chip"
                :aria-pressed="categoryFilter === k" @click="categoryFilter = k as InvoiceCategory | 'all'">{{ txt }}</button>
            </div>
            <div class="chip-row">
              <button v-for="[k, txt] in [['all','全部格式'],['pdf','PDF'],['ofd','OFD'],['image','图片'],['xml','XML']]" :key="k"
                type="button" class="chip" :aria-pressed="formatFilter === k"
                @click="formatFilter = k as 'all' | InvoiceFace['kind']">{{ txt }}</button>
            </div>
            <div class="chip-row">
              <button v-for="[k, txt] in [['all','全部状态'],['unprinted','未打印'],['printed','已打印']]" :key="k"
                type="button" class="chip" :aria-pressed="printedFilter === k"
                @click="printedFilter = k as 'all' | 'unprinted' | 'printed'">{{ txt }}</button>
            </div>
          </div>

          <div ref="list" class="face-list">
            <div v-for="(f, i) in scope" :key="faceKey(f)" class="face" :class="{ 'is-active': active === faceKey(f) }">
              <div class="name">
                <input type="checkbox" :aria-label="'勾选 ' + caption(f)" :checked="selected.has(faceKey(f))" :disabled="disabled"
                  @change="emit('select', f, ($event.target as HTMLInputElement).checked)" />
                <button :title="caption(f)" @click="locate(f)">{{ caption(f) }}</button>
                <span v-if="printedKeys.has(faceKey(f))" class="tag-printed">已打</span>
              </div>
              <div class="meta">
                {{ formatPaperSize(+f.widthMm.toFixed(1), +f.heightMm.toFixed(1)) }} · {{ f.copies }} 份 · {{ f.rotation || 0 }}°
                <span v-if="metaOf(f).amountTax" class="amt-pill">¥{{ metaOf(f).amountTax }}</span>
                <b v-if="duplicates.has(faceKey(f))">疑似重复</b>
              </div>
              <div class="actions">
                <select :aria-label="caption(f) + '的所属纸型'" :disabled="disabled" :value="overrides.get(faceKey(f)) || 'auto'"
                  @change="assign([f], ($event.target as HTMLSelectElement).value)">
                  <option value="auto">自动 · {{ label(suggestedPaper(f) ?? 'pending') }}</option>
                  <option v-for="p in paperOptions" :key="p" :value="p">{{ label(p) }}</option>
                </select>
                <button aria-label="上移" title="同组上移" :disabled="disabled || !scope.slice(0,i).some(t => paperOf(t) === paperOf(f))" @click="move(f,-1)"><ArrowUp /></button>
                <button aria-label="下移" title="同组下移" :disabled="disabled || !scope.slice(i+1).some(t => paperOf(t) === paperOf(f))" @click="move(f,1)"><ArrowDown /></button>
                <button aria-label="旋转 90°" title="旋转 90°" :disabled="disabled" @click="f.rotation = (((f.rotation || 0) + 90) % 360) as Ticket['rotation']"><RotateCw /></button>
                <button aria-label="删除本票面" class="danger" title="从排版移除" :disabled="disabled" @click="removePrompt = [f]"><Trash2 /></button>
              </div>
            </div>
            <p v-if="!scope.length" class="empty-scope">当前筛选条件下没有票面</p>
          </div>

          <div class="amount">
            <div class="amount-head">
              <span>全批已选价税合计<span v-if="amount.logicalCount"> · {{ amount.count }}/{{ amount.logicalCount }} 张有金额</span></span>
              <button type="button" class="summary-btn" :disabled="!checkedSummaryItems.length" @click="summaryOpen = true">
                <Table2 :size="14" />票据汇总
              </button>
            </div>
            <strong>{{ amount.text }}</strong>
            <span v-if="amount.missing">{{ amount.missing }} 张未取得金额，待识别或人工核对；未当作 0 元。</span>
          </div>
        </section>

        <!-- 中间：纸张预览 -->
        <section class="preview" aria-label="纸张预览">
          <div class="bar">
            <div class="tools">
              <button :aria-pressed="!grid" @click="grid = false">单页</button>
              <button :aria-pressed="grid" @click="grid = true"><Grid2x2 />全部</button>
            </div>
            <div class="tools">
              <button aria-label="缩小预览" :disabled="zoom <= 50" @click="zoom -= 25"><Minus /></button>
              <button title="适合页面" @click="zoom = 100">{{ zoom }}%</button>
              <button aria-label="放大预览" :disabled="zoom >= 300" @click="zoom += 25"><Plus /></button>
            </div>
            <div class="tools">
              <button aria-label="上一页" :disabled="!index" @click="go(index-1)"><ChevronLeft /></button>
              {{ pages.length ? index + 1 : 0 }} / {{ pages.length }}
              <button aria-label="下一页" :disabled="index >= pages.length-1" @click="go(index+1)"><ChevronRight /></button>
            </div>
          </div>
          <div ref="stage" class="stage" :class="{ grid }" :style="{ '--zoom': zoom / 100 }">
            <template v-if="visible">
              <article v-for="{ p, i } in (grid ? pages.map((p,i) => ({p,i})) : page ? [{p:page,i:index}] : [])" :key="i"
                :class="{ current: grid && i === index }" :tabindex="grid ? 0 : undefined" :role="grid ? 'button' : undefined"
                @click="grid && go(i)" @dblclick="go(i); grid = false" @keydown.enter="go(i); grid = false">
                <InvoicePrintPreview :engine="engine" :sheet="p.sheet" :face="p.sheet ? undefined : p.faces[0]"
                  :index="i" :reading="false" :editable="!disabled && !grid && !!settings" :active-face-key="active"
                  @select="active = $event" @move="adjust" />
                <span>第 {{ i + 1 }} 页 · {{ pageLabel(p) }}</span>
              </article>
            </template>
          </div>
          <div v-if="slot && !grid && settings && !disabled" class="fine tools" aria-label="选中票面微调">
            <span>拖动微调</span>
            <button aria-label="缩小票面" @click="scale(-.05)"><Minus /></button>
            {{ Math.round((slot.scale ?? 1) * 100) }}%
            <button aria-label="放大票面" @click="scale(.05)"><Plus /></button>
            <button aria-label="左移一毫米" @click="adjust(active,-1,0)"><ChevronLeft /></button>
            <button aria-label="右移一毫米" @click="adjust(active,1,0)"><ChevronRight /></button>
            <button aria-label="上移一毫米" @click="adjust(active,0,-1)"><ArrowUp /></button>
            <button aria-label="下移一毫米" @click="adjust(active,0,1)"><ArrowDown /></button>
            <button @click="Object.assign(slot,{offsetXMm:0,offsetYMm:0})">居中</button>
            <button @click="applySlotToGroup">应用到本组</button>
            <button @click="Object.assign(slot,{scale:1,offsetXMm:0,offsetYMm:0})"><Undo2 />重置</button>
          </div>
          <footer class="tools">
            <span>快捷布局</span>
            <button v-for="[r,c] in presets" :key="r+'x'+c" :disabled="disabled || !layout"
              :aria-pressed="layout?.rows === r && layout.columns === c" @click="preset(r,c)">{{ r }}×{{ c }}</button>
            <label v-if="settings && layout && layout.rows * layout.columns > 1">
              <input type="checkbox" v-model="settings.cutLines" :disabled="disabled" />裁切线
            </label>
          </footer>
        </section>

        <!-- 右侧：宽屏常驻打印参数面板 -->
        <aside v-if="isWide && paramsOpen" class="params-pane" aria-label="打印参数">
          <div class="params-head">
            <strong>打印参数</strong>
            <button type="button" @click="paramsOpen = false">收起</button>
          </div>
          <div class="params-tabs">
            <button type="button" :aria-pressed="paramsTab === 'layout'" @click="paramsTab = 'layout'">纸张与排版</button>
            <button type="button" :aria-pressed="paramsTab === 'print'" @click="paramsTab = 'print'">打印设置</button>
          </div>
          <div class="params-body">
            <template v-if="paramsTab === 'layout'">
              <template v-if="settings && layout">
                <div class="p-sec">
                  <h4>网格与缩放</h4>
                  <div class="p-row"><label>每页行数</label><el-input-number size="small" v-model="layout.rows" :min="1" :max="20" :precision="0" :disabled="disabled" /></div>
                  <div class="p-row"><label>每页列数</label><el-input-number size="small" v-model="layout.columns" :min="1" :max="20" :precision="0" :disabled="disabled" /></div>
                  <div class="p-row"><label>行距 (mm)</label><el-input-number size="small" v-model="layout.rowGapMm" :min="0" :precision="1" :disabled="disabled" /></div>
                  <div class="p-row"><label>列距 (mm)</label><el-input-number size="small" v-model="layout.columnGapMm" :min="0" :precision="1" :disabled="disabled" /></div>
                  <div class="p-row">
                    <label>票面适配</label>
                    <el-select size="small" v-model="layout.fit" :disabled="disabled">
                      <el-option value="shrink" label="过大时缩小" />
                      <el-option value="contain" label="适合槽位" />
                      <el-option value="original" label="原始大小" />
                      <el-option value="fill" label="填满槽位" />
                      <el-option value="custom" label="自定义比例" />
                    </el-select>
                  </div>
                  <div v-if="layout.fit === 'custom'" class="p-row">
                    <label>缩放比例</label>
                    <el-input-number size="small" v-model="layout.customScale" :min="0.2" :max="2" :step="0.05" :precision="2" :disabled="disabled" />
                  </div>
                  <div class="p-row">
                    <label>全局旋转</label>
                    <el-select size="small" v-model="layout.globalRotation" :disabled="disabled">
                      <el-option :value="0" label="不旋转" />
                      <el-option :value="90" label="顺时针 90°" />
                      <el-option :value="180" label="180°" />
                      <el-option :value="270" label="逆时针 90°" />
                      <el-option value="auto" label="自动适配" />
                    </el-select>
                  </div>
                </div>
                <div class="p-sec">
                  <div class="p-sec-head">
                    <h4>页边距 (mm)</h4>
                    <div class="mini-btns">
                      <button type="button" :disabled="disabled" @click="setMarginsAll(0)">0</button>
                      <button type="button" :disabled="disabled" @click="setMarginsAll(5)">5</button>
                      <button type="button" :disabled="disabled" @click="setMarginsAll(10)">10</button>
                    </div>
                  </div>
                  <div class="p-grid2">
                    <label v-for="(name, key) in edges" :key="key">{{ name }}
                      <el-input-number size="small" v-model="layout.margins[key]" :min="0" :precision="1" :disabled="disabled" />
                    </label>
                  </div>
                </div>
                <div class="p-sec">
                  <h4>辅助与水印</h4>
                  <div class="p-checks">
                    <el-checkbox v-model="settings.cutLines" :disabled="disabled">裁切线</el-checkbox>
                    <el-checkbox v-model="layout.border" :disabled="disabled">票面边框</el-checkbox>
                    <el-checkbox v-model="layout.numberTickets" :disabled="disabled">票面编号</el-checkbox>
                  </div>
                  <div class="p-row"><label>水印文字</label><el-input size="small" v-model="layout.watermark" maxlength="80" placeholder="留空不显示" :disabled="disabled" /></div>
                </div>
              </template>
              <p v-else class="p-empty">切换到具体纸型组后可调整本组排版参数</p>
            </template>

            <template v-else>
              <div v-if="isDesktop" class="p-sec">
                <div class="p-sec-head">
                  <h4>打印设备</h4>
                  <button type="button" class="icon-link" :disabled="loadingPrinters" @click="refreshPrinters">
                    <RefreshCw :size="13" />刷新
                  </button>
                </div>
                <div class="p-row">
                  <label>打印机</label>
                  <select class="native-sel" v-model="printPrefs.printerName" :disabled="disabled">
                    <option value="">{{ defaultPrinter ? `默认 (${defaultPrinter})` : '系统默认打印机' }}</option>
                    <option v-for="p in printers" :key="p.name" :value="p.name">{{ p.name }}{{ p.isDefault ? '（默认）' : '' }}</option>
                  </select>
                </div>
                <div class="p-row">
                  <label>打印模式</label>
                  <select class="native-sel" v-model="printPrefs.printMode" :disabled="disabled">
                    <option value="confirm" :disabled="!pdfiumAvailable">弹窗确认（PDFium）</option>
                    <option value="pdfium" :disabled="!pdfiumAvailable">静默直打（PDFium）</option>
                    <option value="system">系统打印对话框</option>
                  </select>
                </div>
                <div class="p-checks">
                  <el-checkbox v-model="printPrefs.duplex" :disabled="disabled">双面打印</el-checkbox>
                  <el-checkbox v-model="printPrefs.collate" :disabled="disabled">逐份打印</el-checkbox>
                  <el-checkbox v-model="printPrefs.compatFlat" :disabled="disabled">老打印机兼容（位图模式）</el-checkbox>
                  <el-checkbox v-model="printPrefs.strictPaper" :disabled="disabled">严格校验驱动纸型</el-checkbox>
                </div>
                <p v-if="!pdfiumAvailable" class="p-tip">未检测到 pdfium.dll，已自动切换为系统 PDF 打印对话框。</p>
              </div>
              <div v-if="settings && layout" class="p-sec">
                <h4>份数与输出</h4>
                <div class="p-row"><label>整组份数</label><el-input-number size="small" v-model="settings.copies" :min="1" :max="100" :precision="0" :disabled="disabled" /></div>
                <div class="p-row">
                  <label>颜色模式</label>
                  <el-select size="small" v-model="layout.colorMode" :disabled="disabled">
                    <el-option value="color" label="彩色" />
                    <el-option value="grayscale" label="灰度" />
                    <el-option value="bw" label="黑白" />
                  </el-select>
                </div>
                <div class="p-row">
                  <label>页面顺序</label>
                  <el-select size="small" v-model="layout.pageOrder" :disabled="disabled">
                    <el-option value="normal" label="正向（1 → N）" />
                    <el-option value="reverse" label="反向（N → 1）" />
                  </el-select>
                </div>
                <div class="p-checks">
                  <el-checkbox v-model="layout.pageNumbers" :disabled="disabled">显示页码</el-checkbox>
                  <el-checkbox v-model="layout.printDate" :disabled="disabled">打印日期</el-checkbox>
                </div>
                <div class="p-row"><label>页脚文字</label><el-input size="small" v-model="layout.footer" maxlength="80" placeholder="留空不显示" :disabled="disabled" /></div>
              </div>
              <p v-else class="p-empty">切换到具体纸型组后可设置本组份数与页脚</p>
            </template>
          </div>
        </aside>
      </div>

      <!-- 窄屏抽屉版打印参数 -->
      <el-drawer v-if="!isWide" v-model="paramsOpen" title="打印参数" size="360px">
        <div class="params-tabs drawer-tabs">
          <button type="button" :aria-pressed="paramsTab === 'layout'" @click="paramsTab = 'layout'">纸张与排版</button>
          <button type="button" :aria-pressed="paramsTab === 'print'" @click="paramsTab = 'print'">打印设置</button>
        </div>
        <div class="params-body">
          <template v-if="paramsTab === 'layout' && settings && layout">
            <div class="p-sec">
              <h4>网格与缩放</h4>
              <div class="p-row"><label>每页行数</label><el-input-number size="small" v-model="layout.rows" :min="1" :max="20" :precision="0" :disabled="disabled" /></div>
              <div class="p-row"><label>每页列数</label><el-input-number size="small" v-model="layout.columns" :min="1" :max="20" :precision="0" :disabled="disabled" /></div>
              <div class="p-row"><label>行距 (mm)</label><el-input-number size="small" v-model="layout.rowGapMm" :min="0" :precision="1" :disabled="disabled" /></div>
              <div class="p-row"><label>列距 (mm)</label><el-input-number size="small" v-model="layout.columnGapMm" :min="0" :precision="1" :disabled="disabled" /></div>
              <div class="p-row">
                <label>票面适配</label>
                <el-select size="small" v-model="layout.fit" :disabled="disabled">
                  <el-option value="shrink" label="过大时缩小" />
                  <el-option value="contain" label="适合槽位" />
                  <el-option value="original" label="原始大小" />
                  <el-option value="fill" label="填满槽位" />
                  <el-option value="custom" label="自定义比例" />
                </el-select>
              </div>
              <div v-if="layout.fit === 'custom'" class="p-row">
                <label>缩放比例</label>
                <el-input-number size="small" v-model="layout.customScale" :min="0.2" :max="2" :step="0.05" :precision="2" :disabled="disabled" />
              </div>
              <div class="p-row">
                <label>全局旋转</label>
                <el-select size="small" v-model="layout.globalRotation" :disabled="disabled">
                  <el-option :value="0" label="不旋转" />
                  <el-option :value="90" label="顺时针 90°" />
                  <el-option :value="180" label="180°" />
                  <el-option :value="270" label="逆时针 90°" />
                  <el-option value="auto" label="自动适配" />
                </el-select>
              </div>
            </div>
            <div class="p-sec">
              <div class="p-sec-head">
                <h4>页边距 (mm)</h4>
                <div class="mini-btns">
                  <button type="button" :disabled="disabled" @click="setMarginsAll(0)">0</button>
                  <button type="button" :disabled="disabled" @click="setMarginsAll(5)">5</button>
                  <button type="button" :disabled="disabled" @click="setMarginsAll(10)">10</button>
                </div>
              </div>
              <div class="p-grid2">
                <label v-for="(name, key) in edges" :key="key">{{ name }}
                  <el-input-number size="small" v-model="layout.margins[key]" :min="0" :precision="1" :disabled="disabled" />
                </label>
              </div>
            </div>
            <div class="p-sec">
              <h4>辅助与水印</h4>
              <div class="p-checks">
                <el-checkbox v-model="settings.cutLines" :disabled="disabled">裁切线</el-checkbox>
                <el-checkbox v-model="layout.border" :disabled="disabled">票面边框</el-checkbox>
                <el-checkbox v-model="layout.numberTickets" :disabled="disabled">票面编号</el-checkbox>
              </div>
              <div class="p-row"><label>水印文字</label><el-input size="small" v-model="layout.watermark" maxlength="80" :disabled="disabled" /></div>
            </div>
          </template>
          <template v-else-if="paramsTab === 'print'">
            <div v-if="isDesktop" class="p-sec">
              <div class="p-sec-head">
                <h4>打印设备</h4>
                <button type="button" class="icon-link" :disabled="loadingPrinters" @click="refreshPrinters"><RefreshCw :size="13" />刷新</button>
              </div>
              <div class="p-row">
                <label>打印机</label>
                <select class="native-sel" v-model="printPrefs.printerName" :disabled="disabled">
                  <option value="">{{ defaultPrinter ? `默认 (${defaultPrinter})` : '系统默认打印机' }}</option>
                  <option v-for="p in printers" :key="p.name" :value="p.name">{{ p.name }}{{ p.isDefault ? '（默认）' : '' }}</option>
                </select>
              </div>
              <div class="p-row">
                <label>打印模式</label>
                <select class="native-sel" v-model="printPrefs.printMode" :disabled="disabled">
                  <option value="confirm" :disabled="!pdfiumAvailable">弹窗确认（PDFium）</option>
                  <option value="pdfium" :disabled="!pdfiumAvailable">静默直打（PDFium）</option>
                  <option value="system">系统打印对话框</option>
                </select>
              </div>
              <div class="p-checks">
                <el-checkbox v-model="printPrefs.duplex" :disabled="disabled">双面打印</el-checkbox>
                <el-checkbox v-model="printPrefs.collate" :disabled="disabled">逐份打印</el-checkbox>
                <el-checkbox v-model="printPrefs.compatFlat" :disabled="disabled">老打印机兼容（位图模式）</el-checkbox>
                <el-checkbox v-model="printPrefs.strictPaper" :disabled="disabled">严格校验驱动纸型</el-checkbox>
              </div>
            </div>
            <div v-if="settings && layout" class="p-sec">
              <h4>份数与输出</h4>
              <div class="p-row"><label>整组份数</label><el-input-number size="small" v-model="settings.copies" :min="1" :max="100" :precision="0" :disabled="disabled" /></div>
              <div class="p-row">
                <label>颜色模式</label>
                <el-select size="small" v-model="layout.colorMode" :disabled="disabled">
                  <el-option value="color" label="彩色" />
                  <el-option value="grayscale" label="灰度" />
                  <el-option value="bw" label="黑白" />
                </el-select>
              </div>
              <div class="p-row">
                <label>页面顺序</label>
                <el-select size="small" v-model="layout.pageOrder" :disabled="disabled">
                  <el-option value="normal" label="正向（1 → N）" />
                  <el-option value="reverse" label="反向（N → 1）" />
                </el-select>
              </div>
              <div class="p-checks">
                <el-checkbox v-model="layout.pageNumbers" :disabled="disabled">显示页码</el-checkbox>
                <el-checkbox v-model="layout.printDate" :disabled="disabled">打印日期</el-checkbox>
              </div>
              <div class="p-row"><label>页脚文字</label><el-input size="small" v-model="layout.footer" maxlength="80" :disabled="disabled" /></div>
            </div>
          </template>
          <p v-else class="p-empty">切换到具体纸型组后可调整排版参数</p>
        </div>
      </el-drawer>

      <!-- 桌面端打印确认弹窗（与原版 OCR 版一致） -->
      <el-dialog v-model="confirmOpen" title="确认打印本组" width="440px">
        <div v-if="group && layout && settings" class="confirm-grid">
          <div><span>打印机</span><strong>{{ activePrinterLabel }}</strong></div>
          <div><span>打印引擎</span><strong>PDFium 原生{{ printPrefs.compatFlat ? '（位图兼容）' : '矢量' }}</strong></div>
          <div><span>打印任务</span><strong>{{ checked.length }} 票面 × {{ settings.copies }} 份 → {{ group.sheets.length }} 页</strong></div>
          <div><span>纸张与布局</span><strong>{{ formatPaperSize(layout.paperWidthMm, layout.paperHeightMm) }} · {{ layout.rows }}×{{ layout.columns }}</strong></div>
          <div><span>打印选项</span><strong>{{ layout.colorMode === 'grayscale' ? '灰度' : layout.colorMode === 'bw' ? '黑白' : '彩色' }} · {{ printPrefs.duplex ? '双面' : '单面' }}{{ printPrefs.collate ? ' · 逐份' : '' }}</strong></div>
        </div>
        <template #footer>
          <el-button @click="confirmOpen = false">取消</el-button>
          <el-button @click="confirmOpen = false; output(true, 'system')">改用系统弹窗</el-button>
          <el-button type="primary" @click="confirmDesktopPrint">立即打印</el-button>
        </template>
      </el-dialog>

      <el-dialog :model-value="!!removePrompt.length" title="从本次排版中删除？" width="420px" @close="removePrompt = []">
        将移除 {{ removePrompt.length }} 个票面；本批同一张发票的关联票面均移除时，识别清单与合计同步更新。原件不变。
        <template #footer>
          <el-button @click="removePrompt = []">取消</el-button>
          <el-button type="danger" @click="remove">删除</el-button>
        </template>
      </el-dialog>

      <InvoiceSummaryModal v-model="summaryOpen" :items="checkedSummaryItems" :ephemeral-prefs="props.ephemeralPrefs"
        @edit-meta="updateMeta" @edit-copies="(t, n) => { t.copies = n }" />
    </template>
    <p v-else-if="engine.reading.value" role="status">正在本机读取票面</p>
    <p v-else>本批没有可排版的票面，请清除本批后重新选择。</p>
  </div>
</template>

<style scoped>
.layout, .queue, .preview, .params-pane { display:flex; flex-direction:column; min-height:0; min-width:0 }
.layout { flex:1; gap:8px; font:var(--si-font-body); color:var(--si-ink-2); font-variant-numeric:tabular-nums }
.workspace { display:grid; grid-template-columns:clamp(288px,26%,340px) minmax(0,1fr); gap:12px; flex:1; min-height:0 }
.workspace.with-params { grid-template-columns:clamp(276px,24%,328px) minmax(0,1fr) 308px }
.queue, .preview, .params-pane, .layout > .bar { border:1px solid var(--si-hair); border-radius:var(--si-radius-md); background:var(--si-surface-1); overflow:hidden }
.bar, .tools, .name, .actions, nav { display:flex; gap:4px; align-items:center }
.bar, .tools, nav { flex-wrap:wrap }
.bar, footer, .bulk { flex:none; padding:8px 12px; justify-content:space-between }
button:not(.el-button), select, input[type=number] { display:inline-flex; align-items:center; justify-content:center; gap:4px; min-height:30px; padding:0 6px; border-radius:10px; font:inherit; color:inherit; cursor:pointer; background:transparent; border:1px solid transparent }
select, input[type=number] { background:var(--si-surface-1); border-color:var(--si-hair); min-width:0 }
input[type=number] { width:64px }
.bar > .tools :deep(.el-button:not(.el-button--primary):enabled) { background:var(--si-surface-1); color:var(--si-ink-1); border-color:var(--si-hair) }
input[type=checkbox] { accent-color:var(--si-brand); vertical-align:middle }
button:not(.el-button):enabled:hover { background:var(--si-stage) }
button[aria-pressed=true] { color:var(--si-blue-ink); background:var(--si-blue-tint); font-weight:600 }
nav button:not(.el-button) { border-radius:0 }
nav button[aria-pressed=true] { border-bottom-color:var(--si-brand); background:transparent }
button:disabled, select:disabled { opacity:.5; cursor:default }
:is(button,select,input,article):focus-visible { outline:2px solid var(--si-focus); outline-offset:-2px }
.layout :deep(svg.lucide) { width:16px; height:16px; stroke-width:1.75 }
.layout :deep(.el-button + .el-button) { margin-left:0 }
.layout :deep(.el-button > span) { gap:4px }
.bulk { display:grid; grid-template-columns:auto 1fr auto; border-bottom:1px solid var(--si-hair); gap:6px }
.bulk input[type=number] { width:100%; max-width:88px; box-sizing:border-box }
.bulk button { white-space:nowrap }
.filter-bar { display:flex; align-items:center; gap:6px; padding:4px 10px; border-bottom:1px solid var(--si-hair); background:var(--si-stage); font-size:12px }
.filter-toggle { min-height:24px; padding:0 6px; font-size:12px }
.filter-toggle .dot { width:6px; height:6px; border-radius:50%; background:var(--si-brand) }
.sort-sel { margin-left:auto; min-height:24px; font-size:12px; padding:0 4px }
.clear-filter { min-height:24px; font-size:12px; color:var(--si-brand) }
.filter-panel { padding:8px 10px; border-bottom:1px solid var(--si-hair); display:flex; flex-direction:column; gap:6px; background:var(--si-surface-1) }
.chip-row { display:flex; flex-wrap:wrap; gap:4px }
.chip { min-height:24px; padding:0 7px; font-size:12px; border:1px solid var(--si-hair); border-radius:6px }
.face-list, .stage, .params-body { min-height:0; flex:1; overflow:auto }
.face { padding:10px; border-bottom:1px solid var(--si-hair); border-left:3px solid transparent }
.face.is-active { border-left-color:var(--si-brand); background:var(--si-zone-l) }
.name button { display:block; text-overflow:ellipsis; white-space:nowrap; overflow:hidden; font-weight:600; color:var(--si-ink-1); flex:1; text-align:left }
.tag-printed { flex:none; font-size:11px; padding:1px 5px; border-radius:4px; background:var(--si-blue-tint); color:var(--si-blue-ink) }
.meta { font:var(--si-font-meta); color:var(--si-ink-3); margin:2px 0 6px 6px; display:flex; flex-wrap:wrap; gap:6px; align-items:center }
.meta b { color:var(--si-warn-ink) }
.amt-pill { color:var(--si-brand); font-weight:600; font-family:var(--si-font-mono) }
.actions select { flex:1 }
.actions button { padding:4px }
.empty-scope { padding:24px 12px; text-align:center; color:var(--si-ink-3); font-size:13px }
button.danger { color:var(--si-danger-ink) }
.message, .amount { padding:8px 12px; background:var(--si-blue-tint); color:var(--si-blue-ink) }
.amount { border-top:1px solid var(--si-brand-line) }
.amount-head { display:flex; align-items:center; justify-content:space-between; gap:8px }
.summary-btn { min-height:26px; padding:2px 8px; border:1px solid var(--si-brand-line); border-radius:6px; background:var(--si-surface-1); color:var(--si-brand); font-size:12px; font-weight:600 }
.amount strong { display:block; font:var(--si-font-h2); font-family:var(--si-font-mono); overflow-wrap:anywhere }
.stage { background:var(--si-stage); padding:12px; container-type:size; display:grid; grid-template-columns:minmax(0,1fr) }
article { display:flex; flex-direction:column; align-items:center; justify-content:center; gap:8px; min-width:0; padding:8px; box-sizing:border-box }
.stage:not(.grid) article { width:calc(100% * var(--zoom)); margin:auto; --preview-height:calc((100cqh - 52px) * var(--zoom)) }
.stage.grid { grid-template-columns:repeat(auto-fill,minmax(calc(224px * var(--zoom)),1fr)); align-content:start; gap:12px }
.grid article { --preview-height:calc(252px * var(--zoom)); border:2px solid transparent; border-radius:10px; cursor:pointer }
.grid article > span { text-align:center; text-wrap:balance; font:var(--si-font-meta) }
.params-head { display:flex; align-items:center; justify-content:space-between; padding:8px 12px; border-bottom:1px solid var(--si-hair); color:var(--si-ink-1) }
.params-tabs { display:grid; grid-template-columns:1fr 1fr; border-bottom:1px solid var(--si-hair); padding:4px; gap:4px; background:var(--si-stage) }
.params-tabs.drawer-tabs { margin-bottom:10px; border-radius:8px; border:1px solid var(--si-hair) }
.params-tabs button { min-height:28px; border-radius:6px; font-size:13px }
.params-body { padding:10px 12px; display:flex; flex-direction:column; gap:12px }
.p-sec { display:flex; flex-direction:column; gap:8px; padding-bottom:10px; border-bottom:1px solid var(--si-hair) }
.p-sec:last-child { border-bottom:0 }
.p-sec h4 { margin:0; font-size:13px; font-weight:600; color:var(--si-ink-1) }
.p-sec-head { display:flex; align-items:center; justify-content:space-between }
.mini-btns { display:flex; gap:4px }
.mini-btns button { min-height:22px; padding:0 6px; font-size:12px; border:1px solid var(--si-hair); border-radius:6px }
.icon-link { min-height:24px; padding:0 6px; font-size:12px; color:var(--si-brand) }
.p-row { display:flex; align-items:center; justify-content:space-between; gap:8px; font-size:13px }
.p-row > label { flex:none; color:var(--si-ink-2) }
.p-row :deep(.el-select), .p-row :deep(.el-input), .native-sel { width:168px; max-width:65% }
.native-sel { min-height:28px; border-radius:6px; padding:0 6px; font-size:12px }
.p-grid2 { display:grid; grid-template-columns:1fr 1fr; gap:8px }
.p-grid2 label { display:flex; flex-direction:column; gap:4px; font-size:12px }
.p-grid2 :deep(.el-input-number) { width:100% }
.p-checks { display:flex; flex-direction:column; gap:4px }
.p-checks :deep(.el-checkbox) { margin-right:0; height:26px }
.p-empty, .p-tip { margin:0; font-size:12px; color:var(--si-ink-3) }
.confirm-grid { display:flex; flex-direction:column; gap:8px; font-size:13px }
.confirm-grid > div { display:flex; justify-content:space-between; gap:12px; padding-bottom:6px; border-bottom:1px solid var(--si-hair) }
.confirm-grid span { color:var(--si-ink-3) }
.confirm-grid strong { color:var(--si-ink-1); text-align:right }
</style>
