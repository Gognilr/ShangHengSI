<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ArrowUp, CalendarDays, FileSearch, LockKeyhole } from '@lucide/vue'
import { invoiceSync, type FolderCoverage } from '@/api/invoiceSync'
import InvoiceQuickCheckResults from './InvoiceQuickCheckResults.vue'
import { transferFiles, usePasteFiles } from '@/composables/usePasteFiles'
import { useInvoiceQuickCheck } from '@/composables/useInvoiceQuickCheck'
import SiNotice from '@/components/ui/SiNotice.vue'
import { useAuthStore } from '@/stores/auth'
import { folderPage, quickCheckPage } from '@/utils/permissions'

const props = defineProps<{ scope?: FolderCoverage | null; standalone?: boolean }>()
const auth = useAuthStore(), route = useRoute()
const {
  allowed, busy, rows, count, processed, retrying, seconds, stage, paused, single, error,
  canRetry, retry, resume, start, clear, cancel,
} = useInvoiceQuickCheck()

const input = ref<HTMLInputElement>(), drop = ref<HTMLElement>()
const dragging = ref(false), invalidDrop = ref(false)
const pageActive = computed(() => route.path === (props.standalone ? quickCheckPage.path : folderPage.path))
const hasBatch = computed(() => count.value > 0)
const tickets = computed(() => rows.value.filter(item => item.kind === 'invoice').length)
const problems = computed(() => rows.value.length - tickets.value)
const readScope = ref<FolderCoverage | null>(null)
const currentScope = computed(() => props.standalone ? readScope.value : props.scope)
const currentRange = computed(() => {
  const v = currentScope.value
  return v?.live_allowed && v.ready && !v.failure_count && v.covered_from && v.covered_to
    ? `OA 共同覆盖 ${v.covered_from} 至 ${v.covered_to}` : ''
})
watch([pageActive, allowed, () => auth.user?.id], ([active, permission, owner], _, onCleanup) => {
  let ignore = false
  onCleanup(() => { ignore = true })
  readScope.value = null
  invalidDrop.value = dragging.value = false
  if (!active) clear()
  if (props.standalone && active && permission && owner) {
    void invoiceSync.coverage().then(data => { if (!ignore) readScope.value = data }, () => {})
  }
}, { immediate: true, flush: 'sync' })

function upload(files: File[]) {
  if (!pageActive.value || !allowed.value || busy.value || !files.length) return
  invalidDrop.value = false
  start(files)
  if (input.value) input.value.value = ''
}
function pick() {
  if (!allowed.value || busy.value || !pageActive.value || !input.value) return
  input.value.value = ''
  input.value.click()
}
function onPick(event: Event) {
  upload(Array.from((event.target as HTMLInputElement).files ?? []))
}
function isFileDrag(data: DataTransfer | null) {
  return !!data && (data.types.includes('Files') || Array.from(data.items).some(item => item.kind === 'file'))
}
function dragOver(event: DragEvent) {
  if (!isFileDrag(event.dataTransfer)) return
  event.preventDefault()
  const ready = pageActive.value && allowed.value && !busy.value
  if (event.dataTransfer) event.dataTransfer.dropEffect = ready ? 'copy' : 'none'
  dragging.value = ready
}
function dragLeave(event: DragEvent) {
  if (event.relatedTarget instanceof Node && drop.value?.contains(event.relatedTarget)) return
  dragging.value = false
}
function dropped(event: DragEvent) {
  dragging.value = false
  if (!isFileDrag(event.dataTransfer)) return
  event.preventDefault()
  if (!pageActive.value || !allowed.value || busy.value) return
  const files = transferFiles(event.dataTransfer)
  if (files.length) upload(files)
  else invalidDrop.value = true
}
function focusDrop(event: MouseEvent) {
  if (event.target instanceof Element && !event.target.closest('button')) drop.value?.focus()
}
usePasteFiles(upload, event => {
  // /invoice 的打印页也有粘贴监听。只接收当前核验页、明确聚焦拖入框内的文件，页面切换和输入框不抢粘贴。
  const target = event.target
  return pageActive.value && allowed.value && !busy.value && !hasBatch.value &&
    !!drop.value && target instanceof Node && drop.value.contains(target)
})
async function clearBatch() {
  clear()
  invalidDrop.value = dragging.value = false
  await nextTick()
  drop.value?.focus()
}
</script>

<template>
  <section v-if="allowed && pageActive" class="quick-check" :class="{ embedded: !standalone }" aria-label="发票报销核验">
    <input ref="input" type="file" multiple hidden accept=".pdf,.ofd,.xml,.jpg,.jpeg,.png,.zip,.rar,.7z" aria-label="选择待核验发票或压缩包" @change="onPick" />
    <div v-if="!hasBatch" ref="drop" tabindex="0" aria-label="发票核验拖入区，可粘贴文件或截图"
      class="check-drop" :class="[{ dragging }, standalone ? 'invoice-drop-surface' : 'compact-drop']"
      @click="focusDrop" @dragover="dragOver" @dragleave="dragLeave" @drop="dropped">
      <svg v-if="standalone" class="art" viewBox="0 0 180 138" fill="none" aria-hidden="true" stroke-linecap="round" stroke-linejoin="round">
        <ellipse cx="84" cy="121" rx="68" ry="6" fill="var(--si-blue-tint)" />
        <g transform="rotate(-11 75 75)" stroke="var(--si-brand)" stroke-width="1.8"><rect x="27" y="31" width="100" height="80" rx="8" fill="var(--si-blue-tint)" /><path d="M40 47h72M40 57h24" opacity=".45" /></g>
        <g stroke="var(--si-blue-ink)" stroke-width="2">
          <rect x="42" y="20" width="105" height="83" rx="8" fill="var(--si-surface-1)" />
          <rect x="53" y="31" width="21" height="21" rx="3" fill="var(--si-blue-tint)" />
          <path d="M59 37h3v3h-3zM66 37h2M67 43v3M59 46h3" />
          <path d="M86 36h46" stroke-width="4" /><path d="M86 47h32M55 65h73M55 76h53M55 87h25" opacity=".35" stroke-width="3.5" />
          <path d="M136 101l20 20" stroke-width="9" /><circle cx="119" cy="84" r="26" fill="var(--si-blue-tint)" stroke-width="3.5" /><circle cx="119" cy="84" r="19.5" fill="var(--si-surface-1)" stroke="none" />
          <path d="M111 77l8 8 8-8M119 85v9M112 86h14M112 91h14" stroke-width="2.6" stroke="var(--si-brand)" />
        </g>
      </svg>
      <span v-else class="si-mod-icon batch-icon"><FileSearch :size="20" :stroke-width="1.75" aria-hidden="true" /></span>
      <div class="drop-copy">
        <h2 v-if="standalone">{{ dragging ? '松开即可核验' : '拖入发票或压缩包' }}</h2>
        <h2 v-else>{{ dragging ? '松开即可核验' : '发票报销核验' }}</h2>
        <p class="instruction"><template v-if="!standalone">可拖入。<wbr /></template>点击此处后，按 <kbd>Ctrl</kbd> + <kbd>V</kbd> 粘贴文件或截图</p>
        <p v-if="standalone" class="formats">PDF、OFD、XML、JPG、PNG、ZIP、RAR、7Z</p>
      </div>
      <div class="drop-action">
        <el-button type="primary" @click="pick"><ArrowUp :size="16" :stroke-width="1.75" aria-hidden="true" />选择文件核验</el-button>
        <span v-if="standalone">每批最多 50 个文件 · 100 MiB</span>
      </div>
    </div>

    <div v-if="!hasBatch && standalone" class="foot">
      <span><LockKeyhole :size="15" :stroke-width="1.75" aria-hidden="true" />公司内网核验</span>
      <span v-if="currentRange"><CalendarDays :size="15" :stroke-width="1.75" aria-hidden="true" />{{ currentRange }}</span>
    </div>
    <SiNotice v-if="!hasBatch && currentScope?.live_allowed === false" type="warning" title="OA 同步尚未开启" description="当前只能识别票面，报销状态仍待核验。" />
    <SiNotice v-if="invalidDrop" type="warning" title="未读到拖入的文件" description="请先保存原件，或点击「选择文件核验」。" />

    <div v-if="hasBatch" ref="drop" class="batch-bar" :class="{ dragging }"
      @dragover="dragOver" @dragleave="dragLeave" @drop="dropped">
      <span class="si-mod-icon batch-icon"><FileSearch :size="19" :stroke-width="1.75" aria-hidden="true" /></span>
      <div class="batch-summary">
        <h2>本批核验结果</h2>
        <span v-if="!busy" class="work-text" role="status">已处理 {{ processed }} / {{ count }} 个文件 · {{ tickets }} 张发票<template v-if="problems"> · {{ problems }} 项异常</template></span>
        <span v-else class="work-text" role="status">
          {{ stage }}<template v-if="retrying"> · 重试 {{ retrying }}</template><template v-else> · {{ processed }} / {{ count }} 个文件</template>
        </span>
        <span v-if="busy" class="work-text">{{ seconds }} 秒</span>
      </div>
      <div class="batch-actions">
        <el-button v-if="busy" text @click="cancel">停止核验</el-button>
        <el-button text @click="clearBatch">清空本批</el-button>
        <el-button v-if="!busy" type="primary" @click="pick"><ArrowUp :size="16" :stroke-width="1.75" aria-hidden="true" />核验新一批</el-button>
      </div>
    </div>
    <SiNotice v-if="error" :type="paused || rows.length ? 'warning' : 'error'" :title="paused ? '进度读取中断' : '核验提示'" :description="error">
      <template v-if="paused" #actions><el-button size="small" @click="resume">继续查询进度</el-button></template>
    </SiNotice>
    <progress v-if="busy && !retrying && !paused && stage !== '正在上传' && count" class="progress"
      :value="processed" :max="count" aria-label="已处理文件进度" />
    <InvoiceQuickCheckResults v-if="rows.length" :rows="rows" :single="single" :busy="busy" :can-retry="canRetry" @retry="retry" />
  </section>
</template>

<style scoped>
.quick-check { display: grid; gap: 12px; min-width: 0; container: quick-entry / inline-size; }
.embedded { margin-bottom: 16px; }
.check-drop, .batch-bar { display: flex; align-items: center; min-width: 0; transition: background-color var(--si-d2), border-color var(--si-d2); }
.check-drop { gap: clamp(12px, 3cqw, 28px); }
.check-drop:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; }
.check-drop.dragging, .batch-bar.dragging { background: var(--si-blue-tint); border-color: var(--si-brand); }
.compact-drop, .batch-bar { padding: 12px 16px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-surface-1); box-shadow: var(--si-shadow-1); }
.art { width: clamp(114px, 18cqw, 176px); height: auto; flex: none; }
.drop-copy { flex: 1 1 auto; min-width: 0; }
.drop-copy h2 { margin: 0; color: var(--si-ink-1); font: var(--si-font-title); }
.compact-drop h2, .batch-summary h2 { font: var(--si-font-h3); }
.instruction { margin: 8px 0 0; color: var(--si-ink-2); font: var(--si-font-body); }
.formats, .drop-action span, .foot, .work-text { margin: 0; color: var(--si-ink-3); font: var(--si-font-meta); }
.formats { margin-top: 6px; }
kbd { padding: 1px 4px; border: 1px solid var(--si-hair-strong); border-radius: 5px; background: var(--si-card-2); font: var(--si-font-label-sm); white-space: nowrap; }
.drop-action { display: grid; justify-items: center; gap: 9px; flex: none; text-align: center; }
.drop-action :deep(button) { min-height: 39px; }
.drop-action :deep(button > span), .batch-actions :deep(button > span) { gap: 6px; }
.foot { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 6px 12px; padding-inline: 4px; }
.foot span { display: inline-flex; align-items: center; gap: 7px; }
.foot svg { flex: none; color: var(--si-blue-ink); }
.batch-bar { flex-wrap: wrap; gap: 8px 12px; }
.batch-summary { flex: 1; display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 10px; min-width: 0; }
.batch-summary h2 { margin: 0; }
.batch-icon { width: 38px; height: 38px; }
.work-text { font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.batch-actions { display: flex; justify-content: flex-end; gap: 6px; flex-wrap: wrap; }
.batch-actions :deep(button) { margin: 0; }
.progress { width: 100%; height: 5px; border: 0; accent-color: var(--si-brand); }
@container quick-entry (max-width: 610px) {
  .check-drop.invoice-drop-surface { flex-wrap: wrap; align-content: center; gap: 12px 16px; }
  .invoice-drop-surface .drop-copy { flex: 1; }
  .invoice-drop-surface .drop-action { flex: 1 1 100%; justify-items: start; padding-inline-start: calc(clamp(114px, 18cqw, 176px) + 16px); text-align: start; }
  .compact-drop { flex-wrap: wrap; }
  .compact-drop .drop-copy { flex: 1 1 60%; }
  .batch-summary { flex: 1 1 calc(100% - 60px); }
}
@container quick-entry (max-width: 405px) {
  .check-drop.invoice-drop-surface { display: grid; align-content: center; justify-items: start; gap: 6px; }
  .invoice-drop-surface .art { width: min(70px, 30%); }
  .invoice-drop-surface .drop-action { padding-inline-start: 0; justify-items: start; }
  .drop-copy h2 { font: var(--si-font-h2); }
  .instruction { margin-top: 4px; }
}
</style>
