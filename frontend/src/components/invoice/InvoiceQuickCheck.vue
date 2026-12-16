<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { FileSearch, Upload } from '@lucide/vue'
import { ApiError } from '@/api/http'
import { transferFiles, usePasteFiles } from '@/composables/usePasteFiles'
import { folderApi, type QuickCheckResult } from '@/api/invoiceFolder'
import SiNotice from '@/components/ui/SiNotice.vue'
import { useAuthStore } from '@/stores/auth'

defineProps<{ scope: import('@/api/invoiceSync').FolderCoverage | null }>()
const auth = useAuthStore()
const input = ref<HTMLInputElement>()
const surface = ref<HTMLElement>()
const busy = ref(false)
const dragging = ref(false)
const error = ref('')
const result = ref<QuickCheckResult | null>(null)
let active: AbortController | undefined

const labels = {
  paid: '已报销 · OA 已登记支付',
  closed: '已有报销申请，支付待确认',
  not_found: '已同步范围内未查到',
  unknown: '待核验',
}
const guidance: Record<string, string> = {
  disabled: '尚未开启 OA 同步，请联系管理员确认。',
  coverage: 'OA 历史同步记录不完整，请让管理员核对同步状态。',
  outside: '开票日不在已同步范围，请另查对应时段的 OA 记录。',
  no_date: '未读到有效开票日期，请换用原始电子发票。',
  parse: '未能完整识别单张发票，请换用清晰的单票原件。',
  multiple: '文件中有多张发票，请拆分后逐张核验。',
}

function clear() {
  active?.abort()
  active = undefined
  busy.value = false
  dragging.value = false
  error.value = ''
  result.value = null
  if (input.value) input.value.value = ''
}

watch(() => auth.user?.id, clear)
onBeforeUnmount(clear)

function pickFile() {
  if (busy.value) return
  if (input.value) input.value.value = ''
  input.value?.click()
}

const mimeExtensions = new Map([
  ['image/png', 'png'], ['image/jpeg', 'jpg'], ['application/pdf', 'pdf'],
  ['application/ofd', 'ofd'], ['application/xml', 'xml'], ['text/xml', 'xml'],
])
async function runFiles(files: File[]) {
  if (!files.length || busy.value || !auth.can('use.invoice_folder')) return
  clear()
  if (files.length !== 1) {
    error.value = '一次只核验一张发票，请只选一个文件。'
    return
  }
  const file = files[0]!
  const extension = file.name.match(/\.(pdf|ofd|xml|png|jpe?g)$/i)?.[1]?.toLowerCase()
    ?? (!/\.[^.]+$/.test(file.name) ? mimeExtensions.get(file.type) : undefined)
  if (!extension || !file.size || file.size > 20 * 1024 * 1024) {
    error.value = '请选择一份非空的 PDF、XML、OFD、JPG 或 PNG 文件，大小不超过 20 MB。'
    return
  }
  const controller = new AbortController()
  active = controller
  busy.value = true
  try {
    const data = await folderApi.quickCheck(file, extension, controller.signal)
    if (active !== controller) return
    if (!data || !Object.prototype.hasOwnProperty.call(labels, data.reimbursement)) {
      error.value = '未收到有效核验结果，请稍后重试。'
    } else result.value = data
  } catch (e) {
    if (active !== controller) return
    if (e instanceof ApiError && e.status === 429) error.value = '当前核验繁忙或操作过于频繁，请稍后重试。'
    else if (e instanceof ApiError && e.status === 403) error.value = '当前账号不能核验，请检查权限或重新登录。'
    else error.value = '核验未完成，请检查连接后重新选择发票。'
  } finally {
    if (active === controller) { active = undefined; busy.value = false }
  }
}

function onInputChange(event: Event) {
  void runFiles(Array.from((event.target as HTMLInputElement).files ?? []))
}

function draggingFiles(data: DataTransfer | null) {
  return !!data && (data.types.includes('Files') || Array.from(data.items).some(item => item.kind === 'file'))
}

function onDragOver(event: DragEvent) {
  if (!draggingFiles(event.dataTransfer)) return
  event.preventDefault()
  if (event.dataTransfer) event.dataTransfer.dropEffect = busy.value ? 'none' : 'copy'
  dragging.value = !busy.value
}

function onDragLeave(event: DragEvent) {
  if (event.relatedTarget instanceof Node && surface.value?.contains(event.relatedTarget)) return
  dragging.value = false
}

function onDrop(event: DragEvent) {
  dragging.value = false
  const files = transferFiles(event.dataTransfer)
  if (!files.length && !draggingFiles(event.dataTransfer)) return
  event.preventDefault()
  if (busy.value || !auth.can('use.invoice_folder')) return
  if (!files.length) {
    clear()
    error.value = '没有读到拖入的文件，请先保存发票，或点击选择原件。'
    return
  }
  void runFiles(files)
}

// 只接收当前可见的单票卡片或本页空白处的手动粘贴，不读取系统剪贴板。
usePasteFiles(files => void runFiles(files), event => {
  const card = surface.value, target = event.target
  if (!card || busy.value || !auth.can('use.invoice_folder')) return false
  if (target !== document.body && target !== document.documentElement &&
    (!(target instanceof Node) || !card.contains(target))) return false
  const rect = card.getBoundingClientRect(), bounds = card.closest('main')?.getBoundingClientRect()
  return rect.height > 0 && rect.bottom > Math.max(0, bounds?.top ?? 0)
    && rect.top < Math.min(window.innerHeight, bounds?.bottom ?? window.innerHeight)
})
</script>

<template>
  <section
    ref="surface"
    class="quick-check-card"
    :class="{ dragging, active: busy || !!result || !!error }"
    aria-label="单票即时核验"
    @dragover="onDragOver"
    @dragleave="onDragLeave"
    @drop="onDrop"
  >
    <input ref="input" type="file" hidden accept=".pdf,.xml,.ofd,.jpg,.jpeg,.png" aria-label="选择单张发票文件" @change="onInputChange" />

    <div class="qc-main">
      <span class="si-mod-icon qc-icon" style="--mc: var(--si-blue-ink); --mc-soft: var(--si-blue-tint)">
        <FileSearch :size="20" :stroke-width="1.75" aria-hidden="true" />
      </span>
      <div class="qc-copy">
        <div class="qc-title-row">
          <h2>单票即时核验</h2>
          <span class="qc-badge" title="也可以按 Ctrl+V 粘贴文件或截图">拖入、粘贴或点击 · 一步直查</span>
        </div>
        <p class="qc-desc">
          上传至公司服务器，直查已同步的 OA 报销状态（支持 PDF / OFD / XML / JPG / PNG，不超过 20 MB）。不加入发票清单，不发起报销。
        </p>
      </div>
      <div class="qc-actions">
        <el-button type="primary" :loading="busy" @click="pickFile">
          <Upload v-if="!busy" :size="15" aria-hidden="true" />
          <span>{{ result ? '再核验一张' : '选择发票核验' }}</span>
        </el-button>
        <el-button v-if="(result || error) && !busy" @click="clear">清空</el-button>
      </div>
    </div>

    <div v-if="busy || error || result || (scope && !scope.live_allowed)" class="qc-feedback">
      <SiNotice v-if="busy" title="正在识别并核对，尚无结论" description="图片和扫描件可能需要等待识别，请稍候。" :closable="false" />
      <SiNotice v-else-if="error" type="error" title="未完成核验" :description="error" :closable="false" />
      <template v-else-if="result">
        <SiNotice
          :type="result.reimbursement === 'paid' || result.reimbursement === 'unknown' ? 'warning' : 'info'"
          :title="labels[result.reimbursement]"
          :closable="false"
        >
          <span v-if="result.reimbursement === 'paid'">请勿重复提交报销申请。支付登记不代表银行到账。</span>
          <span v-else-if="result.reimbursement === 'closed'">已有报销申请，请向经办人核实付款状态。</span>
          <span v-else-if="result.reimbursement === 'not_found'">未匹配已结束的报销单。不代表尚未报销，提交前请核对最新记录。</span>
          <span v-else>{{ guidance[result.reason ?? ''] ?? '请另行核对原件和 OA 记录。' }}</span>
        </SiNotice>
        <p v-if="result.number_hint" class="meta">
          票号 {{ result.number_hint }}
          <span v-if="result.covered_from && result.covered_to"> · 共同覆盖 {{ result.covered_from }} 至 {{ result.covered_to }}</span>
          <span v-else-if="result.reason !== 'disabled'"> · 共同覆盖不完整</span>
        </p>
      </template>
      <SiNotice v-else-if="scope && !scope.live_allowed" type="warning" title="OA 同步未开放" description="目前无法判断是否报销，请先联系管理员。" :closable="false" />
    </div>
  </section>
</template>

<style scoped>
.quick-check-card {
  margin-bottom: 16px;
  padding: 16px 18px;
  border-radius: 14px;
  border: 1.5px dashed var(--si-blue-line, var(--si-hair-strong));
  background: var(--si-surface-1);
  box-shadow: var(--si-shadow-1);
  transition: border-color 0.15s ease, background-color 0.15s ease;
}
.quick-check-card.dragging {
  border-color: var(--si-blue-ink);
  background: var(--si-blue-tint);
}
.quick-check-card.active {
  border-style: solid;
  border-color: var(--si-hair-strong);
}
.qc-main {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px 14px;
}
.qc-icon {
  flex: none;
}
.qc-copy {
  flex: 1 1 280px;
  min-width: 0;
}
.qc-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 4px;
}
.qc-title-row h2 {
  margin: 0;
  font: var(--si-font-h4);
  color: var(--si-ink-1);
}
.qc-badge {
  padding: 2px 8px;
  border-radius: 999px;
  font: var(--si-font-badge);
  color: var(--si-blue-ink);
  background: var(--si-blue-tint);
}
.qc-desc {
  margin: 0;
  font: var(--si-font-meta);
  color: var(--si-ink-3);
}
.qc-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}
.qc-actions :deep(.el-button) {
  margin: 0;
  gap: 6px;
}
.qc-feedback {
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--si-hair);
  display: grid;
  gap: 8px;
}
.meta {
  margin: 0;
  font: var(--si-font-meta);
  color: var(--si-ink-3);
  font-variant-numeric: tabular-nums;
}
</style>
