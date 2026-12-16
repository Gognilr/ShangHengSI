<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ApiError } from '@/api/http'
import {
  invoiceSync,
  type ManualInvoiceEntryInput,
  type OaAttachmentIssue,
  type OaAttachmentPreviewInfo,
  type OaAttachmentPreviewMember,
  type SyncTemplate,
  type SyncView,
} from '@/api/invoiceSync'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiCardSkeleton from '@/components/ui/SiCardSkeleton.vue'
import SiNotice from '@/components/ui/SiNotice.vue'

const props = defineProps<{ modelValue: boolean; template: SyncTemplate | null }>()
const emit = defineEmits<{ 'update:modelValue': [open: boolean]; updated: [view: SyncView] }>()

const tab = ref<'open' | 'resolved'>('open')
const items = ref<OaAttachmentIssue[]>([])
const total = ref(0)
const PAGE_SIZE = 100
const pageNo = ref(1)
const pageCount = computed(() => Math.max(1, Math.ceil(total.value / PAGE_SIZE)))
const loading = ref(false)
const busyId = ref('')
const batchBusy = ref(false)
const batchProgress = ref('')
const error = ref('')
const notice = ref('')

// 在线安全预览状态（Blob URL 仅驻留内存，切换/关闭即释放）
const previewOpen = ref(false)
const previewItem = ref<OaAttachmentIssue | null>(null)
const previewInfo = ref<OaAttachmentPreviewInfo | null>(null)
const previewLoading = ref(false)
const previewPageLoading = ref(false)
const previewError = ref('')
const previewUrl = ref('')
const previewPage = ref(1)
const previewRotation = ref(0)
const previewZoom = ref(100)
const previewMemberIndex = ref<number | null>(null)
const PREVIEW_MIN_ZOOM = 50
const PREVIEW_MAX_ZOOM = 300
const PREVIEW_ZOOM_STEP = 25
let previewInfoSeq = 0
let previewPageSeq = 0

function rotatePreview() {
  previewRotation.value = (previewRotation.value + 90) % 360
}

function adjustPreviewZoom(delta: number) {
  previewZoom.value = Math.min(PREVIEW_MAX_ZOOM, Math.max(PREVIEW_MIN_ZOOM, previewZoom.value + delta))
}

function resetPreviewZoom() {
  previewZoom.value = 100
}

function togglePreviewDoubleZoom() {
  previewZoom.value = previewZoom.value === 100 ? 200 : 100
}

function onPreviewStageWheel(e: WheelEvent) {
  if (!e.ctrlKey || !previewUrl.value) return
  e.preventDefault()
  adjustPreviewZoom(e.deltaY < 0 ? PREVIEW_ZOOM_STEP : -PREVIEW_ZOOM_STEP)
}

const previewImgStyle = computed(() => {
  const style: Record<string, string> = {}
  if (previewZoom.value !== 100) {
    style.width = `${previewZoom.value}%`
    style.maxWidth = 'none'
  }
  if (previewRotation.value) {
    style.transform = `rotate(${previewRotation.value}deg)`
  }
  return style
})

// 人工补录入账表单（对照预览图手动补录有效票据并纳入查重）
interface ManualRow {
  kind: 'digital' | 'traditional' | 'fiscal' | 'other'
  code: string
  number: string
  issue_date: string
  total: string
}
const manualOpen = ref(false)
const manualSaving = ref(false)
const manualError = ref('')
const manualRows = ref<ManualRow[]>([])

function newManualRow(): ManualRow {
  return { kind: 'digital', code: '', number: '', issue_date: '', total: '' }
}

function toggleManualPanel() {
  manualError.value = ''
  manualOpen.value = !manualOpen.value
  if (manualOpen.value && !manualRows.value.length) {
    manualRows.value = [newManualRow()]
  }
}

function addManualRow() {
  if (manualRows.value.length < 20) manualRows.value.push(newManualRow())
}

function removeManualRow(idx: number) {
  manualRows.value.splice(idx, 1)
  if (!manualRows.value.length) manualRows.value.push(newManualRow())
}

async function submitManualEntries() {
  if (!previewItem.value || manualSaving.value) return
  manualError.value = ''
  const payload: ManualInvoiceEntryInput[] = []
  for (let i = 0; i < manualRows.value.length; i++) {
    const r = manualRows.value[i]
    const num = r.number.trim()
    const code = r.code.trim()
    if (!num) {
      manualError.value = `请填写第 ${i + 1} 条票据号码。`
      return
    }
    payload.push({
      kind: r.kind,
      number: num,
      code: r.kind === 'digital' ? '' : code,
      issue_date: r.issue_date.trim() || null,
      total: r.total.trim() || null,
    })
  }
  manualSaving.value = true
  try {
    const res = await invoiceSync.manualRecordAttachment(previewItem.value.attachment_id, payload, true)
    emit('updated', res.sync)
    closePreview()
    notice.value = res.gap_cleared
      ? `已人工补录 ${res.added ?? payload.length} 张票据并纳入查重；全部待核对附件已清零，历史覆盖缺口已自动解除。`
      : `已人工补录 ${res.added ?? payload.length} 张票据并纳入查重。`
    await load()
  } catch (e) {
    manualError.value = e instanceof ApiError ? e.message : '人工补录未完成，请核对格式后重试。'
  } finally {
    manualSaving.value = false
  }
}

function revokePreviewUrl() {
  if (previewUrl.value) {
    URL.revokeObjectURL(previewUrl.value)
    previewUrl.value = ''
  }
}

onBeforeUnmount(revokePreviewUrl)

const activeMember = computed<OaAttachmentPreviewMember | null>(() => {
  if (!previewInfo.value || previewInfo.value.kind !== 'archive' || previewMemberIndex.value === null) return null
  return previewInfo.value.members.find(m => m.index === previewMemberIndex.value) ?? null
})

const previewTotalPages = computed(() => {
  if (!previewInfo.value) return 0
  if (previewInfo.value.kind === 'archive') return activeMember.value?.page_count ?? 0
  return previewInfo.value.page_count
})

const reasonMap: Record<string, { label: string; tip: string }> = {
  UNSUPPORTED_FORMAT: {
    label: '格式不支持或非发票文件',
    tip: '该附件不是单张电子发票或可解压的 ZIP / RAR / 7Z 压缩包（如 Word 等），核对后可直接确认忽略。',
  },
  FILE_TOO_LARGE: {
    label: '附件体积超限',
    tip: '单张发票上限 20 MB、ZIP / RAR / 7Z 压缩包上限 32 MB。核对原单后可确认忽略。',
  },
  ARCHIVE_INVALID: {
    label: '压缩包损坏、加密或超限',
    tip: '无法在内存中安全解压此压缩包（可能加密、损坏、含过深嵌套压缩包或超 100 个文件）。',
  },
  UNVERIFIED_OCR_IDENTITY: {
    label: '扫描件识别置信度不足',
    tip: '图片或扫描件未能确认完整发票校验信息，可先预览核对，再选择重新识别或确认忽略。',
  },
  PARSE_UNVERIFIED: {
    label: '未识别出有效发票',
    tip: '文件未提取到合规发票要素，可能是行程单、付款截图、非税票据或模糊照片，建议预览后判断。',
  },
  PARTIAL_UNVERIFIED: {
    label: '部分内容未识别',
    tip: '已提取的发票已保留在查重台账中；另有页面或压缩包成员未识别。可预览未识别文件，点击「确认忽略」仅忽略未识别部分。',
  },
}

function reasonInfo(item: OaAttachmentIssue) {
  return reasonMap[item.reason_code] ?? {
    label: '未能自动识别',
    tip: '请预览或对照 OA 原报销单核实附件内容，再选择重新识别或确认忽略。',
  }
}

function ignoreConfirmTitle(item: OaAttachmentIssue) {
  if (item.recognized_count > 0) {
    return `将保留已提取的 ${item.recognized_count} 张发票，仅忽略其余未识别项并解除覆盖缺口，是否继续？`
  }
  return '确认此附件非有效电子发票或已人工核对？标记忽略后将不再阻塞覆盖进度。'
}

function formatSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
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
    const page = await invoiceSync.attachments(props.template.template_id, tab.value, (pageNo.value - 1) * PAGE_SIZE, PAGE_SIZE)
    if (key !== seq) return
    total.value = page.total
    if (pageNo.value > pageCount.value) {
      pageNo.value = pageCount.value
      await load()
      return
    }
    items.value = page.items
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
  ++seq
  if (open) {
    pageNo.value = 1
    items.value = []
    total.value = 0
    notice.value = ''
    void load()
  }
})

function movePage(delta: number) {
  if (loading.value || batchBusy.value || busyId.value) return
  const next = pageNo.value + delta
  if (next < 1 || next > pageCount.value) return
  pageNo.value = next
  items.value = []
  void load()
}

function switchTab(next: 'open' | 'resolved') {
  if (batchBusy.value || busyId.value) return
  tab.value = next
}

function formatError(e: unknown, fallback: string) {
  if (e instanceof ApiError) {
    if (e.code === 'OA_SYNC_BUSY') return '后台正在执行该公司的同步任务，请几秒后重试。'
    if (e.code === 'OA_ATTACHMENT_MISSING') return 'OA 原报销单中已找不到该附件，可直接点击「确认忽略」。'
    if (e.code === 'OA_HTTP_NOT_CONFIRMED') return '请先在服务器连接中确认该地址的内网 HTTP 传输。'
    if (e.code === 'OA_PREVIEW_UNSUPPORTED') return '该文件格式不支持在线预览，请核对 OA 原单。'
    if (e.code === 'OA_PREVIEW_UNREADABLE') return e.message || '该文件无法渲染预览，可能已加密或损坏。'
    if (e.status === 403) return '当前账号没有执行权限。'
  }
  return fallback
}

async function loadPreviewPage(attId: string, page: number, member?: number) {
  const token = ++previewPageSeq
  previewPageLoading.value = true
  previewError.value = ''
  revokePreviewUrl()
  try {
    const blob = await invoiceSync.previewAttachmentPage(attId, page, member)
    if (token !== previewPageSeq) return
    previewUrl.value = URL.createObjectURL(blob)
  } catch (e) {
    if (token !== previewPageSeq) return
    previewError.value = formatError(e, '未能加载预览图像，请稍后重试。')
  } finally {
    if (token === previewPageSeq) previewPageLoading.value = false
  }
}

async function openPreview(item: OaAttachmentIssue) {
  if (!item.preview_kind) return
  const token = ++previewInfoSeq
  previewPageSeq++
  revokePreviewUrl()
  previewItem.value = item
  previewInfo.value = null
  previewError.value = ''
  previewPage.value = 1
  previewRotation.value = 0
  previewZoom.value = 100
  previewMemberIndex.value = null
  previewOpen.value = true
  previewLoading.value = true
  try {
    const info = await invoiceSync.previewAttachmentInfo(item.attachment_id)
    if (token !== previewInfoSeq) return
    previewInfo.value = info
    previewLoading.value = false
    if (info.kind === 'archive') {
      const first = info.members.find(m => m.preview_kind !== null)
      if (first) {
        previewMemberIndex.value = first.index
        previewPage.value = 1
        void loadPreviewPage(item.attachment_id, 1, first.index)
      }
    } else if (info.page_count > 0) {
      void loadPreviewPage(item.attachment_id, 1)
    }
  } catch (e) {
    if (token !== previewInfoSeq) return
    previewError.value = formatError(e, '未能读取附件预览信息，请稍后重试。')
  } finally {
    if (token === previewInfoSeq) previewLoading.value = false
  }
}

function selectMember(m: OaAttachmentPreviewMember) {
  if (!previewItem.value || !m.preview_kind) return
  previewMemberIndex.value = m.index
  previewPage.value = 1
  previewRotation.value = 0
  previewZoom.value = 100
  void loadPreviewPage(previewItem.value.attachment_id, 1, m.index)
}

function goPage(nextPage: number) {
  if (!previewItem.value || nextPage < 1 || nextPage > previewTotalPages.value) return
  previewPage.value = nextPage
  previewZoom.value = 100
  const member = previewInfo.value?.kind === 'archive' ? (previewMemberIndex.value ?? undefined) : undefined
  void loadPreviewPage(previewItem.value.attachment_id, nextPage, member)
}

function closePreview() {
  previewInfoSeq++
  previewPageSeq++
  previewOpen.value = false
  manualOpen.value = false
  manualError.value = ''
  manualRows.value = []
  revokePreviewUrl()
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
        ? '重新识别完成，全部待核对附件已清零，历史覆盖缺口已自动解除。'
        : res.item.parse_status === 'ignored'
          ? '已自动识别为非发票辅助材料并忽略。'
          : `重新识别成功（已提取 ${res.item.recognized_count} 张有效发票）。`
      if (previewItem.value?.attachment_id === item.attachment_id) closePreview()
    } else {
      notice.value = '重新识别已完成，但该附件仍有部分或全部无法自动识别，请预览核对后决定是否确认忽略。'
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
    if (previewItem.value?.attachment_id === item.attachment_id) closePreview()
    notice.value = res.gap_cleared
      ? '已确认忽略；全部待核对附件已清零，历史覆盖缺口已自动解除。'
      : item.recognized_count > 0
        ? `已保留提取的 ${item.recognized_count} 张发票，并忽略其余未识别项。`
        : '已确认忽略该附件，不再阻塞历史覆盖。'
    await load()
  } catch (e) {
    error.value = formatError(e, '操作未完成，请稍后重试。')
  } finally {
    busyId.value = ''
  }
}

async function unignore(item: OaAttachmentIssue) {
  if (busyId.value || batchBusy.value) return
  busyId.value = item.attachment_id
  error.value = ''
  notice.value = ''
  try {
    const res = await invoiceSync.unignoreAttachment(item.attachment_id)
    emit('updated', res.sync)
    notice.value = '已撤销忽略，该附件已退回「待处理」清单，可重新识别或人工补录入账。'
    await load()
  } catch (e) {
    error.value = formatError(e, '撤销忽略未完成，请稍后重试。')
  } finally {
    busyId.value = ''
  }
}

async function reparseAll() {
  if (loading.value || error.value || batchBusy.value || busyId.value || !items.value.length) return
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
    notice.value = `批量重新识别结束：已解决 ${ok} 份，仍待人工核对 ${remain} 份${failed ? `，读取失败 ${failed} 份` : ''}。`
    await load()
  } finally {
    batchBusy.value = false
    batchProgress.value = ''
  }
}
</script>

<template>
  <el-drawer :model-value="modelValue" :title="title" size="min(640px, 95vw)" destroy-on-close
    @update:model-value="emit('update:modelValue', $event)">
    <div class="att-drawer">
      <div class="intro-row">
        <p class="intro">
          核对以下未能自动识别的 OA 报销单附件（支持 ZIP / RAR / 7Z 重新解压识别，以及 PDF、图片与压缩包成员在线预览和人工补录入账）。全部处理完成后，该流程的历史连续覆盖缺口将自动解除。
        </p>
        <el-button v-if="tab === 'open' && items.length" type="primary" :loading="batchBusy" :disabled="!!busyId || loading || !!error"
          @click="reparseAll">{{ batchBusy ? batchProgress : `重新识别本页 ${items.length} 份` }}</el-button>
      </div>
      <div class="attachment-filter si-sticky-controls">
        <div class="tabs" role="group" aria-label="附件状态筛选">
          <button type="button" :aria-pressed="tab === 'open'" @click="switchTab('open')">待处理</button>
          <button type="button" :aria-pressed="tab === 'resolved'" @click="switchTab('resolved')">已人工忽略</button>
        </div>
        <div v-if="pageCount > 1" class="tabs" role="group" aria-label="附件分页">
          <el-button size="small" :disabled="pageNo <= 1 || loading || batchBusy || !!busyId" @click="movePage(-1)">上一页</el-button>
          <span role="status">第 {{ pageNo }} / {{ pageCount }} 页 · 共 {{ total }} 份</span>
          <el-button size="small" :disabled="pageNo >= pageCount || loading || batchBusy || !!busyId" @click="movePage(1)">下一页</el-button>
        </div>
      </div>

      <SiNotice v-if="error" type="error" title="操作未完成" :description="error"><template #actions><el-button :disabled="loading || batchBusy || !!busyId" @click="load">重新读取附件</el-button></template></SiNotice>
      <SiNotice v-if="notice" type="info" :title="notice" />

      <SiCardSkeleton v-if="loading" :count="2" />
      <p v-else-if="!error && !items.length" class="empty">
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
            <span v-if="item.recognized_count > 0" class="meta">
              （已提取 {{ item.recognized_count }} 张发票{{ item.failed_count ? `，另有 ${item.failed_count} 项未识别` : '' }}）
            </span>
          </div>
          <p class="tip">{{ reasonInfo(item).tip }}</p>
          <div class="actions">
            <el-button v-if="item.preview_kind" size="small" :disabled="batchBusy || !!busyId"
              @click="openPreview(item)">
              {{ item.preview_kind === 'archive' ? '查看包内文件' : '在线预览' }}
            </el-button>
            <template v-if="tab === 'open'">
              <el-button type="primary" size="small" :loading="busyId === item.attachment_id"
                :disabled="batchBusy || (!!busyId && busyId !== item.attachment_id)" @click="reparse(item)">
                重新识别
              </el-button>
              <el-popconfirm :title="ignoreConfirmTitle(item)"
                confirm-button-text="确认忽略" cancel-button-text="取消" width="300" @confirm="ignore(item)">
                <template #reference>
                  <el-button size="small" :disabled="batchBusy || !!busyId">
                    {{ item.recognized_count > 0 ? '忽略未识别项' : '确认忽略' }}
                  </el-button>
                </template>
              </el-popconfirm>
            </template>
            <template v-else>
              <el-button size="small" :loading="busyId === item.attachment_id"
                :disabled="batchBusy || (!!busyId && busyId !== item.attachment_id)" @click="unignore(item)">
                撤销忽略
              </el-button>
            </template>
          </div>
        </article>
      </div>
    </div>

    <el-dialog v-model="previewOpen" :title="previewItem?.file_name || '附件预览'" width="min(920px, 94vw)"
      append-to-body destroy-on-close @closed="closePreview">
      <div class="preview-shell">
        <SiNotice v-if="previewError" type="error" title="无法预览" :description="previewError" />
        <SiCardSkeleton v-else-if="previewLoading" :count="2" />
        <div v-else-if="previewInfo" class="preview-layout" :class="{ 'has-sidebar': previewInfo.kind === 'archive' }">
          <aside v-if="previewInfo.kind === 'archive'" class="member-list" aria-label="压缩包文件清单">
            <div class="member-head">压缩包成员（{{ previewInfo.members.length }}）</div>
            <button v-for="m in previewInfo.members" :key="m.index" type="button" class="member-item"
              :class="{ active: previewMemberIndex === m.index, disabled: !m.preview_kind }"
              :disabled="!m.preview_kind" @click="selectMember(m)">
              <span class="member-name">{{ m.name }}</span>
              <span class="member-meta">
                {{ m.ext.toUpperCase() || '未知' }} · {{ formatSize(m.size) }}
                <template v-if="!m.preview_kind"> · 不支持预览</template>
              </span>
            </button>
          </aside>

          <section class="preview-stage">
            <div class="pager">
              <template v-if="previewTotalPages > 1">
                <el-button size="small" :disabled="previewPage <= 1 || previewPageLoading"
                  @click="goPage(previewPage - 1)">上一页</el-button>
                <span class="meta">第 {{ previewPage }} / {{ previewTotalPages }} 页</span>
                <el-button size="small" :disabled="previewPage >= previewTotalPages || previewPageLoading"
                  @click="goPage(previewPage + 1)">下一页</el-button>
              </template>
              <template v-if="previewUrl">
                <el-button size="small" :disabled="previewZoom <= PREVIEW_MIN_ZOOM" @click="adjustPreviewZoom(-PREVIEW_ZOOM_STEP)">缩小</el-button>
                <el-button size="small" :disabled="previewZoom === 100" @click="resetPreviewZoom">{{ previewZoom }}%</el-button>
                <el-button size="small" :disabled="previewZoom >= PREVIEW_MAX_ZOOM" @click="adjustPreviewZoom(PREVIEW_ZOOM_STEP)">放大</el-button>
                <el-button size="small" @click="rotatePreview">旋转 90°{{ previewRotation ? `（${previewRotation}°）` : '' }}</el-button>
              </template>
            </div>
            <div class="stage-canvas" @wheel="onPreviewStageWheel">
              <p v-if="previewPageLoading" class="empty">正在从 OA 加载预览…</p>
              <img v-else-if="previewUrl" :src="previewUrl" :alt="previewItem?.file_name || '附件预览'"
                class="stage-img" :class="previewZoom > 100 ? 'is-zoomed' : 'can-zoom'"
                :style="previewImgStyle"
                title="双击可快速放大或还原，按住 Ctrl 滚动鼠标滚轮可缩放"
                @dblclick="togglePreviewDoubleZoom" />
              <p v-else class="empty">
                {{ previewInfo.kind === 'archive' ? '压缩包内没有可直接预览的 PDF 或图片文件。' : '暂无可显示画面。' }}
              </p>
            </div>
          </section>
        </div>

        <section v-if="manualOpen && previewItem && tab === 'open'" class="manual-box" aria-label="人工补录入账">
          <header class="manual-head">
            <strong>人工补录入账（入库后立即参与全公司查重，并保留已自动识别的发票）</strong>
            <el-button size="small" text @click="addManualRow">+ 再加一张</el-button>
          </header>
          <SiNotice v-if="manualError" type="error" title="请核对填写内容" :description="manualError" />
          <div v-for="(row, idx) in manualRows" :key="idx" class="manual-row">
            <select v-model="row.kind" class="manual-input kind-select" aria-label="票据类型">
              <option value="digital">数电/客票（20位号码）</option>
              <option value="fiscal">财政票据（8位代码+10位号码）</option>
              <option value="traditional">传统发票（代码+8位号码）</option>
              <option value="other">国际/其他票据（编号）</option>
            </select>
            <input v-if="row.kind !== 'digital'" v-model="row.code" class="manual-input code-input"
              :placeholder="row.kind === 'fiscal' ? '8位票据代码' : row.kind === 'traditional' ? '10/12位发票代码' : '分类(选填,如MY-EVISA)'" />
            <input v-model="row.number" class="manual-input num-input"
              :placeholder="row.kind === 'digital' ? '20位发票号码' : row.kind === 'fiscal' ? '10位票据号码' : row.kind === 'traditional' ? '8位发票号码' : '票据/收据编号'" />
            <input v-model="row.issue_date" type="date" class="manual-input date-input" aria-label="开票日期（选填）" />
            <input v-model="row.total" class="manual-input amt-input" placeholder="金额(选填)" />
            <el-button v-if="manualRows.length > 1" size="small" text @click="removeManualRow(idx)">删</el-button>
          </div>
          <div class="manual-actions">
            <el-button size="small" @click="manualOpen = false">收起</el-button>
            <el-button type="primary" size="small" :loading="manualSaving" @click="submitManualEntries">
              保存入账并完成核验
            </el-button>
          </div>
        </section>
      </div>

      <template v-if="previewItem && tab === 'open'" #footer>
        <div class="preview-footer">
          <span class="meta">
            报销单 {{ previewItem.order_number || '未记录单号' }}
            <template v-if="previewItem.recognized_count > 0">
              · 已提取 {{ previewItem.recognized_count }} 张发票（保留入库）
            </template>
          </span>
          <div class="actions">
            <el-button size="small" @click="closePreview">关闭</el-button>
            <el-button size="small" :disabled="batchBusy || !!busyId || manualSaving"
              @click="toggleManualPanel">{{ manualOpen ? '收起补录' : '人工补录入账' }}</el-button>
            <el-button type="primary" size="small" :loading="busyId === previewItem.attachment_id"
              :disabled="batchBusy || (!!busyId && busyId !== previewItem.attachment_id) || manualSaving"
              @click="reparse(previewItem)">重新识别</el-button>
            <el-popconfirm :title="ignoreConfirmTitle(previewItem)"
              confirm-button-text="确认忽略" cancel-button-text="取消" width="300" @confirm="ignore(previewItem)">
              <template #reference>
                <el-button size="small" :disabled="batchBusy || !!busyId || manualSaving">
                  {{ previewItem.recognized_count > 0 ? '忽略未识别项' : '确认忽略' }}
                </el-button>
              </template>
            </el-popconfirm>
          </div>
        </div>
      </template>
    </el-dialog>
  </el-drawer>
</template>

<style scoped>
.att-drawer { display: flex; flex-direction: column; gap: 14px; font: var(--si-font-body); color: var(--si-ink-1); }
.intro-row { display: flex; align-items: flex-start; flex-wrap: wrap; gap: 8px 12px; }
.intro { flex: 1 1 28ch; margin: 0; color: var(--si-ink-2); }
.attachment-filter { padding: 4px; display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.attachment-filter .tabs { align-items: center; }
.tabs button:focus-visible { outline: 2px solid var(--si-focus); outline-offset: -1px; }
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

.preview-shell { display: grid; gap: 12px; }
.preview-layout { display: grid; gap: 12px; min-height: 360px; }
.preview-layout.has-sidebar { grid-template-columns: minmax(210px, 260px) 1fr; }
.member-list { border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-surface-1); display: grid; align-content: start; max-height: 62vh; overflow-y: auto; }
.member-head { padding: 10px 12px; border-bottom: 1px solid var(--si-hair); font-weight: 600; color: var(--si-ink-2); font: var(--si-font-meta); }
.member-item { border: 0; border-bottom: 1px solid var(--si-hair); background: transparent; text-align: left; padding: 10px 12px; cursor: pointer; display: grid; gap: 2px; color: var(--si-ink-1); }
.member-item:last-child { border-bottom: 0; }
.member-item:hover:not(.disabled) { background: var(--si-surface-2); }
.member-item.active { background: var(--si-surface-2); color: var(--si-blue-ink); font-weight: 600; }
.member-item.disabled { opacity: 0.55; cursor: not-allowed; }
.member-name { font: var(--si-font-body); overflow-wrap: anywhere; }
.member-meta { font: var(--si-font-meta); color: var(--si-ink-3); font-variant-numeric: tabular-nums; }

.preview-stage { display: grid; gap: 10px; align-content: start; }
.pager { display: flex; align-items: center; justify-content: center; gap: 12px; font-variant-numeric: tabular-nums; }
.stage-canvas { border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-surface-2); min-height: 360px; max-height: 66vh; overflow: auto; display: flex; padding: 12px; }
.stage-img { max-width: 100%; height: auto; display: block; margin: auto; border-radius: var(--si-radius-control); box-shadow: var(--si-shadow-1); background: var(--si-surface-1); flex-shrink: 0; }
.stage-img.can-zoom { cursor: zoom-in; }
.stage-img.is-zoomed { cursor: zoom-out; }
.preview-footer { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px; }

.manual-box { border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-surface-1); padding: 12px; display: grid; gap: 10px; }
.manual-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; font: var(--si-font-meta); color: var(--si-ink-2); }
.manual-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.manual-input { height: 32px; padding: 0 10px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-control); background: var(--si-surface-1); color: var(--si-ink-1); font: var(--si-font-body); font-variant-numeric: tabular-nums; }
.kind-select { min-width: 190px; }
.code-input { width: 150px; }
.num-input { flex: 1; min-width: 180px; }
.date-input { width: 140px; }
.amt-input { width: 108px; }
.manual-actions { display: flex; justify-content: flex-end; gap: 8px; }

@media (max-width: 720px) {
  .preview-layout.has-sidebar { grid-template-columns: 1fr; }
  .member-list { max-height: 180px; }
}
</style>
