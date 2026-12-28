<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { ArrowLeft, Eraser, FilePlus2, HardDrive } from '@lucide/vue'
import { localSources } from '@/components/invoice/localSources'
import InvoiceLayout from '@/components/invoice/print/InvoiceLayout.vue'
import type { InvoiceFace } from '@/components/invoice/print/faces'
import { faceKey } from '@/components/invoice/print/selection'
import { useInvoicePrint } from '@/components/invoice/print/useInvoicePrint'
import SiNotice from '@/components/ui/SiNotice.vue'
import FilePicker from '../components/FilePicker.vue'
import { formatBytes } from '../api/toolbox'
import { useToolboxState } from '../composables/useToolboxState'
import { getFileExtension } from '../utils/fileRouting'

const props = defineProps<{
  initialFiles?: File[]
}>()

const emit = defineEmits<{
  back: []
}>()

const { capabilities, state } = useToolboxState()
const engine = useInvoicePrint()

const originals = shallowRef<File[]>([])
const printSources = shallowRef(new Map<string, File>())
const names = shallowRef(new Map<string, string>())
const removed = ref(new Set<string>())
const overrides = ref(new Map<string, boolean>())
const printLocked = ref(false)
const readingFiles = ref(false)
const error = ref('')
const notice = ref('')
const pickerRef = ref<InstanceType<typeof FilePicker>>()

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

function precheckGuestInvoiceFiles(incoming: readonly File[]): string {
  if (!incoming.length) return '没有可读取的文件。'
  const limits = invoiceLimits.value
  const allowed = allowedExts.value
  for (const file of incoming) {
    const ext = getFileExtension(file.name)
    if (!allowed.has(ext)) {
      return `“${file.name}”不是匿名发票打印支持的散件格式（仅支持 PDF、OFD、XML、JPG/JPEG、PNG）。`
    }
    if (file.size > limits.max_single_bytes) {
      return `“${file.name}”超过单件上限 ${formatBytes(limits.max_single_bytes)}，请拆分后重选（不转服务器处理）。`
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
  error.value = ''
  notice.value = ''
}

watch(() => state.clearVersion, () => {
  clearBatch()
})

onMounted(() => {
  if (props.initialFiles?.length) {
    void appendFiles(props.initialFiles)
  }
})

onBeforeUnmount(() => {
  clearBatch()
})
</script>

<template>
  <section class="inv-entry">
    <header class="work-bar">
      <div class="bar-left">
        <button type="button" class="tb-btn tb-btn-sm" @click="emit('back')">
          <ArrowLeft :size="15" />返回首页
        </button>
        <h1>发票打印</h1>
        <span class="tb-pill tb-pill-local"><HardDrive :size="12" />仅本机排版 · 不上传</span>
      </div>
      <div class="bar-right">
        <span v-if="originals.length" class="batch-stat">
          已载入 {{ originals.length }} / {{ invoiceLimits.max_files }} 件 · {{ formatBytes(totalBytes) }} / {{ formatBytes(invoiceLimits.max_total_bytes) }}
        </span>
        <button
          v-if="originals.length"
          type="button"
          class="tb-btn tb-btn-sm"
          :disabled="readingFiles || printLocked"
          @click="pickerRef?.openPicker()"
        >
          <FilePlus2 :size="15" />追加票据
        </button>
        <button
          type="button"
          class="tb-btn tb-btn-sm"
          :disabled="!originals.length && !error"
          @click="clearBatch"
        >
          <Eraser :size="15" />清空本次文件
        </button>
      </div>
    </header>

    <SiNotice v-if="error" type="error" title="本机发票读取或校验未通过" :description="error" />
    <SiNotice v-if="notice" type="info" :title="notice" />

    <div v-if="!originals.length" class="empty-stage">
      <FilePicker
        ref="pickerRef"
        accept=".pdf,.ofd,.xml,.jpg,.jpeg,.png"
        :multiple="true"
        title="拖入或选择电子发票散件（仅本机排版）"
        :hint="`支持 PDF、OFD、XML、JPG/JPEG、PNG。单件 ≤ ${formatBytes(invoiceLimits.max_single_bytes)}，累计 ≤ ${invoiceLimits.max_files} 件且合计 ≤ ${formatBytes(invoiceLimits.max_total_bytes)}。导出为 300 DPI 排版副本，不覆盖原件。`"
        button-label="选择发票文件"
        @select="appendFiles"
      />
    </div>

    <div v-else class="layout-host">
      <div class="hidden-picker">
        <FilePicker
          ref="pickerRef"
          accept=".pdf,.ofd,.xml,.jpg,.jpeg,.png"
          :multiple="true"
          :compact="true"
          @select="appendFiles"
        />
      </div>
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
  </section>
</template>

<style scoped>
.inv-entry {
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
.batch-stat {
  font: var(--si-font-aux);
  color: var(--si-ink-3);
}
.empty-stage {
  width: min(860px, 100%);
  margin: 40px auto 0;
}
.layout-host {
  flex: 1;
  min-height: 620px;
  display: flex;
  flex-direction: column;
}
.hidden-picker {
  display: none;
}
</style>
