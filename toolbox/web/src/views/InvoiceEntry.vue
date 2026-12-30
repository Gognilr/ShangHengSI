<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { localSources } from '@/components/invoice/localSources'
import InvoiceLayout from '@/components/invoice/print/InvoiceLayout.vue'
import InvoicePrintPreview from '@/components/invoice/print/InvoicePrintPreview.vue'
import type { InvoiceFace } from '@/components/invoice/print/faces'
import { arrangeInvoiceSheets, defaultPrintLayout, type PrintLayout } from '@/components/invoice/print/layout'
import { faceKey } from '@/components/invoice/print/selection'
import { useInvoicePrint } from '@/components/invoice/print/useInvoicePrint'
import ToolboxIcon from '../components/ToolboxIcon.vue'
import { formatBytes } from '../api/toolbox'
import { useToolboxState } from '../composables/useToolboxState'
import { getFileBadgeStyle, getFileExtension } from '../utils/fileRouting'

const { capabilities, selectedFiles, state, goHome, setSelectedFiles } = useToolboxState()
const engine = useInvoicePrint()

const backLabel = computed(() => {
  if (state.returnOrigin === 'match') return '适用工具'
  if (state.returnOrigin === 'all') return '全部工具'
  return '首页'
})

const fileInputRef = ref<HTMLInputElement>()
const dragOver = ref(false)

const originals = shallowRef<File[]>([])
const printSources = shallowRef(new Map<string, File>())
const names = shallowRef(new Map<string, string>())
const removed = ref(new Set<string>())
const overrides = ref(new Map<string, boolean>())
const printLocked = ref(false)
const readingFiles = ref(false)
const exporting = ref(false)
const error = ref('')
const notice = ref('')

// D6 主界面快捷排版设置（映射到原组件行列配置）
const perPage = ref<1 | 2 | 4>(2)
const showCutLines = ref(true)
const currentPageIdx = ref(0)
const advancedOpen = ref(false)

let localOffset = 0
let localSession = new AbortController()

const invoiceLimits = computed(() => capabilities.value.limits.invoice)
const allowedExts = computed(() =>
  new Set(invoiceLimits.value.accepted_extensions.map(item => item.replace(/^\./, '').toLowerCase())),
)
const hiddenFaces = computed(() => new Set(removed.value))
const selectedFaces = computed(() =>
  engine.faces.value.filter(face => {
    const key = faceKey(face)
    if (removed.value.has(key)) return false
    return overrides.value.get(key) ?? true
  }),
)
const totalBytes = computed(() => originals.value.reduce((sum, f) => sum + f.size, 0))

const firstBadge = computed(() => {
  const first = originals.value[0]
  return first ? getFileBadgeStyle(first.name) : { label: 'OFD', color: '#b45a2d' }
})

const quickLayout = computed<PrintLayout>(() => {
  const rows = perPage.value === 1 ? 1 : 2
  const columns = perPage.value === 4 ? 2 : 1
  return {
    ...defaultPrintLayout,
    paperWidthMm: 210,
    paperHeightMm: 297,
    rows,
    columns,
    margins: { top: 8, right: 8, bottom: 8, left: 8 },
    fit: 'shrink',
    cutLines: showCutLines.value,
  }
})

const quickSheets = computed(() => {
  if (!selectedFaces.value.length) return []
  return arrangeInvoiceSheets(selectedFaces.value, quickLayout.value)
})

const activeSheet = computed(() => quickSheets.value[currentPageIdx.value])

watch(quickSheets, list => {
  if (currentPageIdx.value >= list.length) {
    currentPageIdx.value = Math.max(0, list.length - 1)
  }
})

function precheckGuestInvoiceFiles(incoming: readonly File[]): string {
  if (!incoming.length) return '没有可读取的文件。'
  const limits = invoiceLimits.value
  const allowed = allowedExts.value
  for (const file of incoming) {
    const ext = getFileExtension(file.name)
    if (!allowed.has(ext)) {
      return `“${file.name}”不是发票打印支持的格式（支持 PDF、OFD、XML、JPG/JPEG、PNG）。`
    }
    if (file.size > limits.max_single_bytes) {
      return `“${file.name}”超过单件上限 ${formatBytes(limits.max_single_bytes)}，请拆分后重选。`
    }
  }
  const combinedCount = originals.value.length + incoming.length
  if (combinedCount > limits.max_files) {
    return `累计文件数已达 ${combinedCount} 件，超过本机上限 ${limits.max_files} 件，请分批打印。`
  }
  const combinedBytes = totalBytes.value + incoming.reduce((sum, f) => sum + f.size, 0)
  if (combinedBytes > limits.max_total_bytes) {
    return `累计大小已达 ${formatBytes(combinedBytes)}，超过本机上限 ${formatBytes(limits.max_total_bytes)}，请分批打印。`
  }
  return ''
}

async function appendFiles(list: File[]) {
  if (readingFiles.value || printLocked.value) return
  const msg = precheckGuestInvoiceFiles(list)
  if (msg) {
    error.value = msg
    return
  }
  error.value = ''
  notice.value = ''
  readingFiles.value = true
  const owner = localSession.signal
  const startOffset = localOffset
  localOffset += list.length
  originals.value = [...originals.value, ...list]

  try {
    const { sources } = await localSources(list, owner, startOffset, 'guest-')
    if (owner.aborted) return
    printSources.value = new Map([...printSources.value, ...sources.map(s => [s.id, s.file] as const)])
    names.value = new Map([...names.value, ...sources.map(s => [s.id, s.file.name] as const)])
    await engine.appendSources(sources)
  } catch (e) {
    if (!owner.aborted) {
      originals.value = originals.value.slice(0, -list.length)
      localOffset -= list.length
      error.value = e instanceof Error ? e.message : '本机读取票面失败，请检查文件格式。'
    }
  } finally {
    if (!owner.aborted) readingFiles.value = false
  }
}

function triggerPick() {
  fileInputRef.value?.click()
}

function onFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const picked = input.files ? Array.from(input.files) : []
  input.value = ''
  if (picked.length) void appendFiles(picked)
}

function onDrop(event: DragEvent) {
  dragOver.value = false
  const dropped = event.dataTransfer?.files ? Array.from(event.dataTransfer.files) : []
  if (dropped.length) void appendFiles(dropped)
}

function onSelectFace(face: InvoiceFace, selected: boolean) {
  const next = new Map(overrides.value)
  next.set(faceKey(face), selected)
  overrides.value = next
}

function onRemoveFace(face: InvoiceFace) {
  const next = new Set(removed.value)
  next.add(faceKey(face))
  removed.value = next
}

async function handlePrintSheets() {
  if (!quickSheets.value.length || exporting.value) return
  exporting.value = true
  error.value = ''
  notice.value = ''
  try {
    const res = await engine.print(quickSheets.value, 1)
    notice.value = res.message || '已打开浏览器打印预览（原件不变）。'
  } catch (e) {
    error.value = e instanceof Error ? e.message : '生成排版副本失败，请重试。'
  } finally {
    exporting.value = false
  }
}

async function handleDownloadCopy() {
  if (!quickSheets.value.length || exporting.value) return
  exporting.value = true
  error.value = ''
  try {
    await engine.savePdf(quickSheets.value, '发票排版.pdf')
    notice.value = '已开始下载排版副本（发票排版.pdf），原件不变。'
  } catch (e) {
    error.value = e instanceof Error ? e.message : '导出排版副本失败。'
  } finally {
    exporting.value = false
  }
}

function clearBatch() {
  localSession.abort()
  localSession = new AbortController()
  engine.clear()
  originals.value = []
  printSources.value = new Map()
  names.value = new Map()
  removed.value = new Set()
  overrides.value = new Map()
  printLocked.value = false
  readingFiles.value = false
  localOffset = 0
  currentPageIdx.value = 0
  advancedOpen.value = false
  error.value = ''
  notice.value = ''
}

function handleBack() {
  clearBatch()
  setSelectedFiles([])
  goHome(true)
}

watch(() => state.clearVersion, () => clearBatch())

onMounted(() => {
  const compatible = selectedFiles.value.filter(f => /\.(pdf|ofd|xml|jpg|jpeg|png)$/i.test(f.name))
  if (compatible.length) void appendFiles(compatible)
})

onBeforeUnmount(() => {
  clearBatch()
  setSelectedFiles([])
})
</script>

<template>
  <div>
    <input
      ref="fileInputRef"
      type="file"
      multiple
      accept=".pdf,.ofd,.xml,.jpg,.jpeg,.png"
      class="si-hidden-input"
      aria-label="选择发票文件"
      @change="onFileChange"
    />

    <!-- 顶栏（D6 1:1） -->
    <div class="si-bar si-head">
      <div class="si-line">
        <button type="button" class="si-return" @click="handleBack">
          <ToolboxIcon name="arrow-left" />{{ backLabel }}
        </button>
        <h1>发票打印</h1>
      </div>
      <span class="si-tag si-teal">
        <ToolboxIcon name="monitor" />仅在本机
      </span>
    </div>

    <!-- 空状态：选择发票 -->
    <div
      v-if="!originals.length"
      class="si-box si-result"
      :class="{ 'is-dragover': dragOver }"
      @dragover.prevent="dragOver = true"
      @dragleave.prevent="dragOver = false"
      @drop.prevent="onDrop"
    >
      <svg class="si-art" style="width:120px;margin:0 auto 12px" viewBox="0 0 155 110" aria-hidden="true">
        <use href="#si-inv" />
      </svg>
      <h2>选择要排版打印的发票</h2>
      <div class="si-desc">
        支持 PDF、OFD、XML、JPG/JPEG、PNG（单件 ≤ {{ formatBytes(invoiceLimits.max_single_bytes) }}，累计 ≤ {{ invoiceLimits.max_files }} 件）。
      </div>
      <div v-if="error" class="si-error">{{ error }}</div>
      <div class="si-line" style="margin-top:20px">
        <button type="button" class="si-action" @click="triggerPick">选择发票文件</button>
      </div>
      <div class="si-mini" style="margin-top:12px">文件不上传，离开后清空本次选择</div>
    </div>

    <!-- 高级票据管理与原组件完整排版区（点击“调整票据”展开，保留去重/勾选/纸型/边距/份数等全部原能力） -->
    <div v-else-if="advancedOpen" class="si-box">
      <div class="si-bar" style="margin-bottom:14px">
        <div class="si-line">
          <h2>调整票据与完整排版</h2>
          <span class="si-mini">已载入 {{ originals.length }} 件 · {{ formatBytes(totalBytes) }}</span>
        </div>
        <div class="si-line">
          <button type="button" class="si-outline" :disabled="readingFiles || printLocked" @click="triggerPick">
            <ToolboxIcon name="plus" />追加票据
          </button>
          <button type="button" class="si-outline" @click="clearBatch">清空本次文件</button>
          <button type="button" class="si-action" @click="advancedOpen = false">返回快捷预览</button>
        </div>
      </div>

      <div v-if="error" class="si-warn-box" style="margin-bottom:12px">{{ error }}</div>

      <InvoiceLayout
        v-model:locked="printLocked"
        :engine="engine"
        :selected="selectedFaces"
        :names="names"
        :sources="printSources"
        :rows="[]"
        :visible="true"
        :hidden-faces="hiddenFaces"
        :ephemeral-prefs="true"
        @select="onSelectFace"
        @remove="onRemoveFace"
      />
    </div>

    <!-- D6 快捷双栏工作区（1:1 对齐 D6 原图） -->
    <div v-else class="si-split">
      <div class="si-box">
        <div class="si-line">
          <span class="si-type" :style="{ '--c': firstBadge.color }">{{ firstBadge.label }}</span>
          <div class="si-text">
            <b>已选 {{ selectedFaces.length || originals.length }} 张发票</b>
            <small>A4 排版预览</small>
          </div>
          <button type="button" class="si-return" @click="advancedOpen = true">
            <ToolboxIcon name="swap" />调整票据
          </button>
        </div>

        <div v-if="error" class="si-warn-box" style="margin-top:10px">{{ error }}</div>

        <div class="si-stage inv-stage">
          <div v-if="readingFiles && !activeSheet" class="si-mini" style="padding:40px">
            正在本机解析票面…
          </div>
          <div v-else-if="activeSheet" class="inv-preview-shell">
            <InvoicePrintPreview
              :engine="engine"
              :sheet="activeSheet"
              :index="currentPageIdx"
              :reading="readingFiles"
            />
          </div>
          <div v-else class="si-mini" style="padding:32px">当前没有勾选可排版的票面，请点击“调整票据”。</div>
        </div>

        <div class="si-line" style="justify-content:center;margin-top:8px">
          <button
            type="button"
            class="si-sm"
            aria-label="上一页"
            :disabled="currentPageIdx <= 0"
            @click="currentPageIdx -= 1"
          >
            <ToolboxIcon name="chevron-left" />
          </button>
          <span class="si-mini">排版预览　{{ quickSheets.length ? currentPageIdx + 1 : 0 }} / {{ quickSheets.length }}</span>
          <button
            type="button"
            class="si-sm"
            aria-label="下一页"
            :disabled="currentPageIdx >= quickSheets.length - 1"
            @click="currentPageIdx += 1"
          >
            <ToolboxIcon name="chevron-right" />
          </button>
        </div>
      </div>

      <!-- 右侧：排版设置（D6 1:1） -->
      <aside class="si-box si-side">
        <div class="si-bar">
          <h2>排版设置</h2>
        </div>

        <div>
          <span class="si-label">每张 A4 放几张票</span>
          <div class="si-line si-tiny">
            <button type="button" class="si-switch" :aria-pressed="perPage === 2" @click="perPage = 2">2 张</button>
            <button type="button" class="si-switch" :aria-pressed="perPage === 1" @click="perPage = 1">1 张</button>
            <button type="button" class="si-switch" :aria-pressed="perPage === 4" @click="perPage = 4">4 张</button>
          </div>
        </div>

        <div>
          <span class="si-label">裁切线</span>
          <div class="si-line si-tiny">
            <button type="button" class="si-switch" :aria-pressed="showCutLines" @click="showCutLines = true">显示</button>
            <button type="button" class="si-switch" :aria-pressed="!showCutLines" @click="showCutLines = false">隐藏</button>
          </div>
        </div>

        <div class="si-explain">打印和导出均使用排版副本，原件不变。</div>

        <details class="si-more">
          <summary>更多设置</summary>
          <div class="si-more-body">
            <button type="button" class="si-outline" style="width:100%" @click="triggerPick">
              <ToolboxIcon name="plus" />追加票据
            </button>
            <button type="button" class="si-outline" style="width:100%" @click="handleDownloadCopy">
              <ToolboxIcon name="download" />下载排版副本 PDF
            </button>
            <button type="button" class="si-outline" style="width:100%" @click="advancedOpen = true">
              打开完整排版与去重设置
            </button>
          </div>
        </details>

        <div v-if="notice" class="si-mini" style="color:var(--accent)">{{ notice }}</div>

        <section>
          <div class="si-bar">
            <b>输出副本</b>
            <span class="si-mini">PDF</span>
          </div>
          <div style="overflow-wrap:anywhere;margin:5px 0 15px" class="si-mini">发票排版.pdf</div>
          <button
            type="button"
            class="si-action"
            :disabled="exporting || !quickSheets.length"
            @click="handlePrintSheets"
          >
            <ToolboxIcon name="print" />{{ exporting ? '正在生成副本…' : '预览打印' }}
          </button>
          <div class="si-note">
            <ToolboxIcon name="monitor" />文件不上传，离开后清空本次选择。
          </div>
        </section>
      </aside>
    </div>
  </div>
</template>

<style scoped>
/* 外框与等比 A4 分离，仅在快捷预览中覆盖内层纸面装饰。 */
.inv-stage {
  min-height: 375px;
  padding: 20px 10px;
}
.inv-preview-shell {
  --preview-height: 335px;
  width: min(100%, 257px);
  min-height: 335px;
  background: var(--paper);
  box-shadow: var(--si-paper-shadow);
  border-radius: 2px;
  display: grid;
  place-items: center;
}
.inv-preview-shell :deep(.invoice-print-preview) {
  background: transparent;
}
.inv-preview-shell :deep(.sheet) {
  border-radius: 0;
  box-shadow: none;
}
</style>
