<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ApiError } from '@/api/http'
import { invoiceSync, type OaAttachmentIssue, type SyncTemplate, type SyncView } from '@/api/invoiceSync'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiCardSkeleton from '@/components/ui/SiCardSkeleton.vue'
import SiNotice from '@/components/ui/SiNotice.vue'

const props = defineProps<{ modelValue: boolean; template: SyncTemplate | null }>()
const emit = defineEmits<{ 'update:modelValue': [open: boolean]; updated: [view: SyncView] }>()

const tab = ref<'open' | 'resolved'>('open')
const items = ref<OaAttachmentIssue[]>([])
const total = ref(0)
const loading = ref(false)
const busyId = ref('')
const batchBusy = ref(false)
const batchProgress = ref('')
const error = ref('')
const notice = ref('')

const reasonMap: Record<string, { label: string; tip: string }> = {
  UNSUPPORTED_FORMAT: {
    label: '格式不支持或非发票文件',
    tip: '该附件不是单张电子发票或可解压的 ZIP 压缩包（如 Word、Excel 等），核对后可直接确认忽略。',
  },
  FILE_TOO_LARGE: {
    label: '附件体积超限',
    tip: '单张发票上限 20 MB、ZIP 压缩包上限 32 MB。核对原单后可确认忽略。',
  },
  ARCHIVE_INVALID: {
    label: '压缩包损坏、加密或超限',
    tip: '无法在内存中安全解压此 ZIP（可能加密、损坏、含嵌套压缩包或超 100 个文件）。',
  },
  UNVERIFIED_OCR_IDENTITY: {
    label: '扫描件识别置信度不足',
    tip: '图片或扫描件未能确认完整发票校验信息，可尝试重新识别，或核对 OA 原件后确认忽略。',
  },
  PARSE_UNVERIFIED: {
    label: '未识别出有效发票',
    tip: '文件未提取到合规发票要素，可能是行程单、付款截图或模糊照片。',
  },
  PARTIAL_UNVERIFIED: {
    label: '部分页或成员未识别',
    tip: '同一附件中已提取部分发票，但仍有页面或压缩包成员未能识别。',
  },
}

function reasonInfo(item: OaAttachmentIssue) {
  return reasonMap[item.reason_code] ?? {
    label: '未能自动识别',
    tip: '请对照 OA 原报销单核实附件内容，再选择重新识别或确认忽略。',
  }
}

const title = computed(() => {
  if (!props.template) return '待核对附件'
  const flow = props.template.flow_name || props.template.template_code || ''
  return flow ? `${props.template.company} · ${flow}` : props.template.company
})

let seq = 0
async function load() {
  if (!props.modelValue || !props.template) return
  const key = ++seq
  loading.value = true
  error.value = ''
  try {
    const page = await invoiceSync.attachments(props.template.template_id, tab.value, 0, 100)
    if (key !== seq) return
    items.value = page.items
    total.value = page.total
  } catch (e) {
    if (key !== seq) return
    error.value = e instanceof ApiError && e.status === 403
      ? '当前账号没有管理发票与 OA 的权限。'
      : '未能读取待核对附件清单，请稍后重试。'
  } finally {
    if (key === seq) loading.value = false
  }
}

watch(() => [props.modelValue, props.template?.template_id, tab.value], ([open]) => {
  if (open) {
    notice.value = ''
    void load()
  }
})

function switchTab(next: 'open' | 'resolved') {
  if (batchBusy.value || busyId.value) return
  tab.value = next
}

function formatError(e: unknown, fallback: string) {
  if (e instanceof ApiError) {
    if (e.code === 'OA_SYNC_BUSY') return '后台正在执行该公司的同步任务，请几秒后重试。'
    if (e.code === 'OA_ATTACHMENT_MISSING') return 'OA 原报销单中已找不到该附件，可直接点击「确认忽略」。'
    if (e.code === 'OA_HTTP_NOT_CONFIRMED') return '请先在服务器连接中确认该地址的内网 HTTP 传输。'
    if (e.status === 403) return '当前账号没有执行权限。'
  }
  return fallback
}

async function reparse(item: OaAttachmentIssue) {
  if (busyId.value || batchBusy.value) return
  busyId.value = item.attachment_id
  error.value = ''
  notice.value = ''
  try {
    const res = await invoiceSync.reparseAttachment(item.attachment_id)
    emit('updated', res.sync)
    if (res.item.parse_status === 'recognized' || res.item.parse_status === 'ignored') {
      notice.value = res.gap_cleared
        ? '重新识别成功，全部待核对附件已清零，历史覆盖缺口已自动解除。'
        : `重新识别成功（已提取 ${res.item.recognized_count} 张有效发票）。`
    } else {
      notice.value = '重新识别已完成，但该附件仍无法自动识别，请核对原单后决定是否确认忽略。'
    }
    await load()
  } catch (e) {
    error.value = formatError(e, '重新识别未完成，请稍后重试。')
  } finally {
    busyId.value = ''
  }
}

async function ignore(item: OaAttachmentIssue) {
  if (busyId.value || batchBusy.value) return
  busyId.value = item.attachment_id
  error.value = ''
  notice.value = ''
  try {
    const res = await invoiceSync.ignoreAttachment(item.attachment_id, 'non_invoice')
    emit('updated', res.sync)
    notice.value = res.gap_cleared
      ? '已确认忽略；全部待核对附件已清零，历史覆盖缺口已自动解除。'
      : '已确认忽略该附件，不再阻塞历史覆盖。'
    await load()
  } catch (e) {
    error.value = formatError(e, '操作未完成，请稍后重试。')
  } finally {
    busyId.value = ''
  }
}

async function reparseAll() {
  if (batchBusy.value || busyId.value || !items.value.length) return
  batchBusy.value = true
  error.value = ''
  notice.value = ''
  let ok = 0
  let remain = 0
  let failed = 0
  let latestSync: SyncView | null = null
  const targets = [...items.value]
  try {
    for (let i = 0; i < targets.length; i++) {
      batchProgress.value = `正在重新识别第 ${i + 1} / ${targets.length} 份…`
      try {
        const res = await invoiceSync.reparseAttachment(targets[i].attachment_id)
        latestSync = res.sync
        if (res.item.parse_status === 'recognized' || res.item.parse_status === 'ignored') ok++
        else remain++
      } catch {
        failed++
      }
    }
    if (latestSync) emit('updated', latestSync)
    notice.value = `批量重新识别结束：成功 ${ok} 份，仍待人工核对 ${remain} 份${failed ? `，读取失败 ${failed} 份` : ''}。`
    await load()
  } finally {
    batchBusy.value = false
    batchProgress.value = ''
  }
}
</script>

<template>
  <el-drawer :model-value="modelValue" :title="title" size="min(620px, 95vw)" destroy-on-close
    @update:model-value="emit('update:modelValue', $event)">
    <div class="att-drawer">
      <p class="intro">
        核对以下未能自动识别的 OA 报销单附件（支持对历史 ZIP 压缩包重新解压识别）。全部处理完成后，该流程的历史连续覆盖缺口将自动解除。
      </p>
      <div class="toolbar">
        <div class="tabs" role="group" aria-label="附件状态筛选">
          <button type="button" :aria-pressed="tab === 'open'" @click="switchTab('open')">待处理</button>
          <button type="button" :aria-pressed="tab === 'resolved'" @click="switchTab('resolved')">已人工忽略</button>
        </div>
        <el-button v-if="tab === 'open' && items.length" type="primary" :loading="batchBusy" :disabled="!!busyId"
          @click="reparseAll">{{ batchBusy ? batchProgress : '全部重新识别' }}</el-button>
      </div>

      <SiNotice v-if="error" type="error" title="操作未完成" :description="error" />
      <SiNotice v-if="notice" type="info" :title="notice" />

      <SiCardSkeleton v-if="loading" :count="2" />
      <p v-else-if="!items.length" class="empty">
        {{ tab === 'open' ? '当前没有待处理附件。该流程没有附件级覆盖缺口。' : '暂无已人工忽略的历史附件。' }}
      </p>
      <div v-else class="list" role="list">
        <article v-for="item in items" :key="item.attachment_id" class="card" role="listitem">
          <header class="card-head">
            <div class="order-meta">
              <strong>报销单 {{ item.order_number || '未记录单号' }}</strong>
              <span v-if="item.declared_date" class="meta">申报 {{ item.declared_date }}</span>
              <SiBadge :tone="item.payment_status === 'paid' ? 'ok' : 'low'">
                {{ item.payment_status === 'paid' ? 'OA 已支付' : '支付待确认' }}
              </SiBadge>
            </div>
            <SiBadge :tone="tab === 'resolved' ? 'neutral' : 'warn'">
              {{ tab === 'resolved' ? '已人工忽略' : reasonInfo(item).label }}
            </SiBadge>
          </header>
          <div class="file-line">
            附件：{{ item.file_name || '早期收录未记录文件名' }}
            <span v-if="item.recognized_count > 0" class="meta">（已提取 {{ item.recognized_count }} 张发票）</span>
          </div>
          <p class="tip">{{ reasonInfo(item).tip }}</p>
          <div v-if="tab === 'open'" class="actions">
            <el-button type="primary" size="small" :loading="busyId === item.attachment_id"
              :disabled="batchBusy || (!!busyId && busyId !== item.attachment_id)" @click="reparse(item)">
              重新识别
            </el-button>
            <el-popconfirm title="确认此附件非有效电子发票或已人工核对？标记忽略后将不再阻塞覆盖进度。"
              confirm-button-text="确认忽略" cancel-button-text="取消" width="280" @confirm="ignore(item)">
              <template #reference>
                <el-button size="small" :disabled="batchBusy || !!busyId">确认忽略</el-button>
              </template>
            </el-popconfirm>
          </div>
        </article>
      </div>
      <p v-if="total > items.length" class="meta">当前显示前 {{ items.length }} 项，共 {{ total }} 项。</p>
    </div>
  </el-drawer>
</template>

<style scoped>
.att-drawer { display: grid; gap: 14px; font: var(--si-font-body); color: var(--si-ink-1); }
.intro { margin: 0; color: var(--si-ink-2); }
.toolbar { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px; }
.tabs { display: inline-flex; padding: 4px; background: var(--si-surface-2); border-radius: var(--si-radius-md); gap: 4px; }
.tabs button { border: 0; background: transparent; cursor: pointer; padding: 6px 12px; border-radius: var(--si-radius-control); font: var(--si-font-body); color: var(--si-ink-2); }
.tabs button[aria-pressed="true"] { background: var(--si-surface-1); color: var(--si-blue-ink); font-weight: 600; box-shadow: var(--si-shadow-1); }
.empty { text-align: center; padding: 32px 12px; color: var(--si-ink-3); margin: 0; }
.list { display: grid; gap: 12px; }
.card { border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); padding: 14px; background: var(--si-surface-1); display: grid; gap: 8px; }
.card-head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; }
.order-meta { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; font-variant-numeric: tabular-nums; }
.file-line { font: var(--si-font-body); color: var(--si-ink-1); overflow-wrap: anywhere; }
.meta, .tip { font: var(--si-font-meta); color: var(--si-ink-3); margin: 0; }
.actions { display: flex; flex-wrap: wrap; gap: 8px; padding-top: 4px; }
.actions :deep(.el-button) { margin: 0; }
</style>
