<script setup lang="ts">
import { computed, ref, watch, onBeforeUnmount } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import {
  folderApi, PAGE_SIZE, riskLabels, sourceReasons,
  type FolderRisk, type FolderSource, type OrderEvidence, type RiskLocalSource,
} from '@/api/invoiceFolder'
import { formatDateTimeMinute } from '@/utils/time'
import SiNotice from '@/components/ui/SiNotice.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiCardSkeleton from '@/components/ui/SiCardSkeleton.vue'
import InvoicePreviewDialog from '@/components/invoice/InvoicePreviewDialog.vue'

const props = defineProps<{ view: 'ledger' | 'risks' | 'sources' }>()
const emit = defineEmits<{ changed: [] }>()
const auth = useAuthStore(), route = useRoute(), router = useRouter()
const audit = computed(() => auth.can('content.invoice_audit_view', 'content.invoice_audit'))
const auditAct = computed(() => auth.can('content.invoice_audit'))
const own = computed(() => auth.can('use.invoice_folder'))
type Tab = 'open' | 'verified' | 'sources' | 'failed'
const tabs: { id: Tab; label: string }[] = [
  { id: 'open', label: '待处理风险' },
  { id: 'verified', label: '已核实历史' },
  { id: 'sources', label: '本人全部收录' },
  { id: 'failed', label: '识别异常' },
]
const tab = ref<Tab>(props.view === 'sources' ? 'sources' : 'open')
const offset = ref(0), loading = ref(false), error = ref(''), more = ref(false)
const risks = ref<FolderRisk[]>([]), sources = ref<FolderSource[]>([])
const riskTab = computed(() => tab.value === 'open' || tab.value === 'verified')
let seq = 0, detailSeq = 0, active = true

async function load() {
  const key = ++seq
  risks.value = []; sources.value = []; more.value = false; error.value = ''; loading.value = true
  try {
    if (riskTab.value && (audit.value || own.value)) {
      const v = await folderApi.risks(audit.value, tab.value === 'verified' ? 'verified' : 'open', offset.value)
      if (active && key === seq) { more.value = v.items.length > PAGE_SIZE; risks.value = v.items.slice(0, PAGE_SIZE) }
    } else if (own.value) {
      const v = await folderApi.sources(tab.value === 'failed', offset.value)
      if (active && key === seq) { more.value = v.items.length > PAGE_SIZE; sources.value = v.items.slice(0, PAGE_SIZE) }
    }
  } catch { if (active && key === seq) error.value = '未能读取记录，请核对网络和当前权限。' }
  finally { if (active && key === seq) loading.value = false }
}
watch(() => props.view, next => {
  if (next === 'sources') select('sources')
  if (next === 'risks') select('open')
})
watch([tab, offset, () => auth.user?.id, audit, own, () => props.view], () => void load(), { immediate: true })
function select(value: Tab) { offset.value = 0; tab.value = value }

const id = computed(() => typeof route.query.risk === 'string' ? route.query.risk : '')
const detail = ref<FolderRisk | null>(null), detailBusy = ref(false), detailError = ref(''), verifying = ref(false), note = ref('')

// 原件预览弹窗状态
const previewOpen = ref(false)
const previewTitle = ref('原件预览')
const previewSubtitle = ref('')
const previewTarget = ref<{ target: 'order' | 'local'; targetId: string } | null>(null)

const quickNotes = [
  '确认重复报销，已通知财务处理',
  '历史旧票误入目录，未二次报销',
  '原单已退回或冲红，无重复付款',
  '识别误差，核对原件非同一张票',
]

function applyQuickNote(text: string) {
  note.value = note.value.trim() ? `${note.value.trim()}；${text}` : text
}

function openOrderPreview(order: OrderEvidence, index: number) {
  if (!order.order_id || !order.preview_available) return
  previewTarget.value = { target: 'order', targetId: order.order_id }
  previewTitle.value = `OA 报销单原件 · ${order.order_number || `第 ${index + 1} 张报销单`}`
  const parts = [order.company]
  if (order.declared_date) parts.push(`申报 ${order.declared_date}`)
  if (order.paid_date) parts.push(`支付 ${order.paid_date}`)
  previewSubtitle.value = parts.join(' · ')
  previewOpen.value = true
}

function openLocalPreview(src: RiskLocalSource) {
  if (!src.preview_available) return
  previewTarget.value = { target: 'local', targetId: src.source_id }
  previewTitle.value = '本地收录原件预览'
  const parts = [formatDateTimeMinute(src.observed_at), src.is_baseline ? '首次基线' : '日常收录']
  if (src.owner_name) parts.push(`收录人：${src.owner_name}`)
  previewSubtitle.value = parts.join(' · ')
  previewOpen.value = true
}

function fetchRiskPreviewInfo() {
  if (!detail.value || !previewTarget.value) return Promise.reject(new Error('缺少预览目标'))
  return folderApi.riskPreviewInfo(detail.value.id, previewTarget.value.target, previewTarget.value.targetId)
}

function fetchRiskPreviewPage(page: number, member?: number) {
  if (!detail.value || !previewTarget.value) return Promise.reject(new Error('缺少预览目标'))
  return folderApi.riskPreviewPage(detail.value.id, previewTarget.value.target, previewTarget.value.targetId, page, member)
}

const riskSummary = computed(() => {
  const d = detail.value
  if (!d) return null
  const orders = d.orders || []
  const locals = d.local_sources || []
  const paidOrders = orders.filter(o => o.payment_status === 'paid')
  const lateNote = d.is_late ? '（由后续 OA 历史同步回溯发现）' : ''
  if (d.risk_type === 'cross_order') {
    const crossText = d.cross_company ? '且涉及多家公司，' : ''
    const payText = paidOrders.length >= 2
      ? `其中 ${paidOrders.length} 张已登记支付，高度疑似同一张发票重复报销付款。`
      : paidOrders.length === 1
        ? '其中 1 张已登记支付，另有关联报销单，存在重复报销风险。'
        : '均尚未登记支付，请核对是否存在重复提交。'
    return {
      type: (d.severity === 'high' ? 'error' : 'warning') as 'error' | 'warning',
      title: `风险说明：同一张发票出现在 ${orders.length} 张 OA 报销单中`,
      description: `同一张发票${crossText}先后关联了 ${orders.length} 张 OA 报销单，${payText}建议逐张点开「预览原件」比对票面，确认是重复报销、误传附件还是识别误差。`,
    }
  }
  if (d.risk_type === 'oa_paid') {
    const first = paidOrders[0] ?? orders[0]
    const local = locals[locals.length - 1]
    const oaPart = first
      ? `该发票早在 ${first.paid_date || first.declared_date || '此前'} 已在 OA 报销单${first.order_number ? `（${first.order_number}）` : ''}登记支付`
      : '该发票此前已在 OA 登记支付'
    const localPart = local
      ? `，但于 ${formatDateTimeMinute(local.observed_at)} 再次作为「日常新票」收录进本地发票夹`
      : '，但随后再次作为「日常新票」收录进本地发票夹'
    return {
      type: 'error' as const,
      title: '风险说明：已报销付款的旧票再次进入待报销流程',
      description: `${oaPart}${localPart}${lateNote}。请核实是否为旧票误入目录，切勿重复提交报销。`,
    }
  }
  if (d.risk_type === 'oa_closed') {
    const first = orders[0]
    const local = locals[locals.length - 1]
    const oaPart = first?.order_number ? `OA 已结束报销单（${first.order_number}，尚未登记支付）` : '已结束的 OA 报销单（尚未登记支付）'
    const localPart = local ? `于 ${formatDateTimeMinute(local.observed_at)} ` : ''
    return {
      type: 'warning' as const,
      title: '风险说明：已有历史报销申请的发票再次收录',
      description: `该发票已关联 ${oaPart}，${localPart}再次作为日常新票收录${lateNote}。请向经办人确认原单是否已付款或被退回。`,
    }
  }
  if (d.risk_type === 'local_duplicate') {
    const countText = locals.length > 1 ? ` ${locals.length} 次` : '多次'
    return {
      type: 'warning' as const,
      title: '风险说明：同一张发票在本地被重复收录',
      description: `同一张发票在本地发票夹被独立收录${countText}，暂未发现 OA 重复付款，但存在重复提交报销的隐患。请核对是否为误复制或多人持有同一张电子发票。`,
    }
  }
  return {
    type: 'warning' as const,
    title: '风险说明：发票核对存在异常',
    description: '请结合下方关联单据与原件预览进行人工核实。',
  }
})

async function readDetail() {
  const key = ++detailSeq, target = id.value
  detail.value = null; detailError.value = ''; detailBusy.value = false; verifying.value = false; note.value = ''
  previewOpen.value = false; previewTarget.value = null
  if (!target) return
  if (!(audit.value || own.value) || !/^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i.test(target)) { detailError.value = '无权查看或记录不存在。'; return }
  detailBusy.value = true
  try { const v = await folderApi.detail(target); if (active && key === detailSeq && v.id === target) detail.value = v }
  catch { if (active && key === detailSeq) detailError.value = '无法读取此记录。请核对会话、访问权限和网络。' }
  finally { if (active && key === detailSeq) detailBusy.value = false }
}
watch([id, () => auth.user?.id, audit, own], () => void readDetail(), { immediate: true })
function open(riskId: string) { void router.push({ path: '/invoice/folder', query: { risk: riskId } }) }
function close() {
  previewOpen.value = false
  const q = { ...route.query }
  delete q.risk
  void router.replace({ path: route.path, query: q })
}
async function verify() {
  if (!audit.value || !detail.value || detail.value.status !== 'open' || verifying.value) return
  const key = detailSeq, target = detail.value.id
  verifying.value = true; detailError.value = ''
  try {
    const v = await folderApi.verify(target, note.value.trim())
    if (active && key === detailSeq) {
      detail.value = v
      note.value = ''
      emit('changed')
      await load()
      ElMessage.success('已标记为已核实')
      close()
    }
  } catch { if (active && key === detailSeq) detailError.value = '未确认核实成功，请重新读取事件后再操作。' }
  finally { if (active && key === detailSeq) verifying.value = false }
}
async function unverify() {
  if (!audit.value || !detail.value || detail.value.status !== 'verified' || verifying.value) return
  const key = detailSeq, target = detail.value.id
  verifying.value = true; detailError.value = ''
  try {
    const v = await folderApi.unverify(target)
    if (active && key === detailSeq) {
      detail.value = v
      note.value = ''
      emit('changed')
      await load()
      ElMessage.success('已撤销核实，恢复为待处理')
    }
  } catch { if (active && key === detailSeq) detailError.value = '未能撤销核实，请重新读取事件后再操作。' }
  finally { if (active && key === detailSeq) verifying.value = false }
}
onBeforeUnmount(() => { active = false; seq++; detailSeq++ })
function paid(v: string) { return v === 'paid' ? 'OA 已登记支付' : v === 'unconfirmed' ? '尚未确认支付' : '支付状态待核实' }
</script>
<template>
  <section class="events">
    <div class="modes" role="group" aria-label="选择记录类型">
      <button v-for="t in tabs.filter(t => (view === 'sources') === (t.id === 'sources' || t.id === 'failed'))"
        :key="t.id" type="button" :aria-pressed="tab === t.id" @click="select(t.id)">{{ t.label }}</button>
      <el-button text :disabled="loading" @click="load(); emit('changed')">刷新记录</el-button>
    </div>
    <p class="hint">{{ view === 'sources' ? '查看本人收票和识别情况。报销状态请看「我的发票」。' : audit ? '涵盖全部已启用公司的发票风险。核实仅确认本次事件，不修改报销记录。' : '仅显示与本人有关的风险，由发票审计人员核实。' }}</p>
    <SiCardSkeleton v-if="loading" :count="1" />
    <SiNotice v-else-if="error" type="error" :title="error" />
    <template v-else>
      <p v-if="!risks.length && !sources.length" class="hint">{{ offset ? '此页没有更多记录，可返回上一页。' : '此列表当前没有记录，不代表所有历史报销都已核验。' }}</p>
      <div v-for="e in risks" :key="e.id" class="row"><div><b>{{ riskLabels[e.risk_type] ?? '发票风险待核实' }}</b><p>{{ formatDateTimeMinute(e.created_at) }}<span v-if="e.is_late"> · 后续同步补发</span><span v-if="e.cross_company"> · 跨公司</span></p></div>
        <SiBadge :tone="e.severity === 'high' ? 'danger' : 'warn'">{{ e.severity === 'high' ? '高风险' : '提醒' }}</SiBadge><el-button @click="open(e.id)">查看证据</el-button>
      </div>
      <div v-for="s in sources" :key="s.source_id" class="row"><div><b>{{ s.number_hint || '未识别票号' }}</b><p>{{ formatDateTimeMinute(s.observed_at) }} · {{ s.is_baseline ? '首次基线' : '日常收录' }}</p></div><span>{{ sourceReasons[s.reason] ?? (s.status === 'risk' ? '有命中事件' : '待核验') }}</span></div>
      <div v-if="more || offset" class="modes"><el-button :disabled="!offset" @click="offset = Math.max(0, offset - PAGE_SIZE)">上一页</el-button><el-button :disabled="!more" @click="offset += PAGE_SIZE">下一页</el-button></div>
    </template>
  </section>

  <el-drawer title="发票风险证据" :model-value="!!id" size="min(560px, 95vw)" destroy-on-close @close="close">
    <div class="risk-drawer">
      <SiCardSkeleton v-if="detailBusy" :count="1" />
      <SiNotice v-if="detailError" type="warning" :title="detailError"><template #actions><el-button @click="readDetail">重新读取</el-button></template></SiNotice>
      <template v-if="detail">
        <div class="risk-head">
          <div class="risk-title-row">
            <h3>{{ riskLabels[detail.risk_type] ?? '待核验事件' }}</h3>
            <SiBadge :tone="detail.severity === 'high' ? 'danger' : 'warn'">{{ detail.severity === 'high' ? '高风险' : '提醒' }}</SiBadge>
          </div>
          <p class="hint">{{ detail.status === 'verified' ? '已核实' : '待核实' }} · {{ formatDateTimeMinute(detail.created_at) }}<span v-if="detail.is_late"> · 后续同步补发</span><span v-if="detail.cross_company"> · 跨公司</span></p>
          <p v-if="audit && detail.invoice" class="invoice-meta">
            票号：{{ detail.invoice.number || '未记录' }} · 票面日期：{{ detail.invoice.date || '未记录' }} · 价税合计：{{ detail.invoice.total != null ? `¥ ${detail.invoice.total}` : '未记录' }}
          </p>
        </div>

        <SiNotice v-if="riskSummary" :type="riskSummary.type" :title="riskSummary.title" :description="riskSummary.description" />

        <section v-if="detail.orders.length" class="evidence-group">
          <h4>关联 OA 报销单（按时间先后排序）</h4>
          <div v-for="(o, i) in detail.orders" :key="o.order_id || i" class="evidence-card">
            <div class="card-top">
              <div class="card-title">
                <SiBadge v-if="detail.orders.length > 1" :tone="i === 0 ? 'neutral' : 'danger'">
                  {{ i === 0 ? '第 1 次' : `第 ${i + 1} 次（重复）` }}
                </SiBadge>
                <b>{{ o.company }}</b>
              </div>
              <SiBadge :tone="o.payment_status === 'paid' ? 'ok' : 'low'">{{ paid(o.payment_status) }}</SiBadge>
            </div>
            <p class="hint">报销单号：{{ o.order_number ?? '未记录' }}</p>
            <p class="hint">
              {{ o.declared_date ? `申报日期：${o.declared_date}` : '申报日期未登记' }}
              · {{ o.paid_date ? `支付日期：${o.paid_date}` : '支付日期未登记' }}
            </p>
            <div class="card-foot">
              <span class="hint">来源：OA 报销记录</span>
              <el-button v-if="o.preview_available && o.order_id" size="small" type="primary" plain @click="openOrderPreview(o, i)">
                预览原件
              </el-button>
              <span v-else class="hint">暂无可预览附件</span>
            </div>
          </div>
        </section>
        <p v-else class="hint">本事件没有关联的 OA 报销单。</p>

        <section v-if="detail.local_sources?.length" class="evidence-group">
          <h4>关联本地收录记录</h4>
          <div v-for="(s, i) in detail.local_sources" :key="s.source_id" class="evidence-card">
            <div class="card-top">
              <div class="card-title">
                <SiBadge v-if="detail.local_sources.length > 1" :tone="i === 0 ? 'neutral' : 'warn'">
                  {{ `第 ${i + 1} 次收录` }}
                </SiBadge>
                <b>{{ formatDateTimeMinute(s.observed_at) }}</b>
              </div>
              <SiBadge tone="neutral">{{ s.is_baseline ? '首次基线' : '日常收录' }}</SiBadge>
            </div>
            <p v-if="s.owner_name" class="hint">收录人：{{ s.owner_name }}</p>
            <div class="card-foot">
              <span class="hint">来源：企业发票夹本地收录</span>
              <el-button v-if="s.preview_available" size="small" type="primary" plain @click="openLocalPreview(s)">
                预览原件
              </el-button>
              <span v-else class="hint">历史旧记录未留存原件</span>
            </div>
          </div>
        </section>

        <p class="hint">OA 支付登记不是银行流水。核实只确认本次事件，不删除历史或变更 OA 单据。</p>

        <template v-if="auditAct && detail.status === 'open'">
          <div class="quick-notes" role="group" aria-label="快捷核实结论">
            <button v-for="q in quickNotes" :key="q" type="button" class="quick-chip" @click="applyQuickNote(q)">
              + {{ q }}
            </button>
          </div>
          <el-input v-model="note" type="textarea" maxlength="500" :rows="2" aria-label="本次核实说明" placeholder="本次核实说明（选填，可点上方快捷标签填入）" />
          <div>
            <el-popconfirm title="仅将本次事件标记为已核实？" width="280" confirm-button-text="确认核实" cancel-button-text="取消" @confirm="verify">
              <template #reference><el-button type="primary" :disabled="verifying" class="verify">核实本次事件</el-button></template>
            </el-popconfirm>
          </div>
        </template>
        <p v-if="audit && detail.verified_at" class="hint">核实时间：{{ formatDateTimeMinute(detail.verified_at) }}</p>
        <p v-if="audit && detail.note" class="hint">核实说明：{{ detail.note }}</p>
        <div v-if="auditAct && detail.status === 'verified'">
          <el-popconfirm title="确定撤销核实，将该风险恢复为待处理？" width="280" confirm-button-text="确认撤销" cancel-button-text="取消" @confirm="unverify">
            <template #reference><el-button :disabled="verifying" class="verify">撤销核实</el-button></template>
          </el-popconfirm>
        </div>
      </template>
    </div>

    <InvoicePreviewDialog
      v-if="detail && previewTarget"
      v-model="previewOpen"
      :title="previewTitle"
      :subtitle="previewSubtitle"
      :fetch-info="fetchRiskPreviewInfo"
      :fetch-page="fetchRiskPreviewPage"
    />
  </el-drawer>
</template>
<style scoped>
.modes, .row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.modes { margin: 10px 0; }
.events { padding: 8px 20px 20px; }
.modes :deep(.el-button) { margin-left: auto; }
.modes button:not(.el-button) { cursor: pointer; color: var(--si-ink-2); background: transparent; border: 0; border-radius: 8px; padding: 6px 12px; font: var(--si-font-body); }
.modes button[aria-pressed="true"] { color: var(--si-blue-ink); background: var(--si-blue-tint); font-weight: 600; }
.modes button:focus-visible { outline: 2px solid var(--si-focus); }
.row { padding: 12px 0; border-top: 1px solid var(--si-hair-faint); }
.row > div { flex: 1; }
.row p, .hint { margin: 4px 0; font: var(--si-font-meta); color: var(--si-ink-3); font-variant-numeric: tabular-nums; }
.row b { color: var(--si-ink-1); font: var(--si-font-label); }
.risk-drawer { display: grid; gap: 14px; font: var(--si-font-body); color: var(--si-ink-1); font-variant-numeric: tabular-nums; }
.risk-head { display: grid; gap: 4px; }
.risk-title-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.risk-title-row h3 { margin: 0; font-size: 17px; color: var(--si-ink-1); }
.invoice-meta { margin: 2px 0 0; font: var(--si-font-meta); color: var(--si-ink-2); overflow-wrap: anywhere; }
.evidence-group { display: grid; gap: 8px; }
.evidence-group h4 { margin: 0; font: var(--si-font-meta); font-weight: 600; color: var(--si-ink-3); }
.evidence-card { border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); padding: 12px; background: var(--si-card-2); display: grid; gap: 4px; }
.card-top, .card-foot { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; }
.card-title { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.card-title b { color: var(--si-ink-1); font: var(--si-font-label); }
.card-foot { padding-top: 4px; }
.quick-notes { display: flex; flex-wrap: wrap; gap: 6px; }
.quick-chip { cursor: pointer; border: 1px solid var(--si-hair); background: var(--si-surface-1); color: var(--si-ink-2); border-radius: 999px; padding: 4px 10px; font: var(--si-font-meta); transition: background 0.15s ease, color 0.15s ease; }
.quick-chip:hover { background: var(--si-blue-tint); color: var(--si-blue-ink); border-color: var(--si-blue-line); }
.verify { margin-top: 4px; }
</style>
