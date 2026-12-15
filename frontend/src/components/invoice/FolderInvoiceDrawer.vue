<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ApiError } from '@/api/http'
import { folderApi, riskLabels, type LedgerDetail } from '@/api/invoiceFolder'
import { formatDateTimeMinute } from '@/utils/time'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiCardSkeleton from '@/components/ui/SiCardSkeleton.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import InvoicePreviewDialog from '@/components/invoice/InvoicePreviewDialog.vue'

const props = defineProps<{ modelValue: boolean; sourceId: string | null }>()
const emit = defineEmits<{
  'update:modelValue': [open: boolean]
  deleted: [sourceId: string]
  openRisk: [riskId: string]
}>()

const detail = ref<LedgerDetail | null>(null)
const loading = ref(false)
const deleting = ref(false)
const error = ref('')
const previewOpen = ref(false)

const riskShortExplain: Record<string, string> = {
  oa_paid: 'OA 已登记支付的旧票再次作为日常新票收录，存在重复报销风险。',
  oa_closed: 'OA 已有已结束报销单的票据再次作为日常新票收录，请确认原单付款状态。',
  cross_order: '同一张发票出现在多张 OA 报销单中，存在重复报销付款风险。',
  local_duplicate: '同一张发票在本地被重复收录多次，请核对是否存在重复提交隐患。',
}

function fetchPreviewInfo() {
  if (!detail.value) return Promise.reject(new Error('缺少收录记录'))
  return folderApi.ledgerPreviewInfo(detail.value.source_id)
}

function fetchPreviewPage(page: number, member?: number) {
  if (!detail.value) return Promise.reject(new Error('缺少收录记录'))
  return folderApi.ledgerPreviewPage(detail.value.source_id, page, member)
}

const statusLabels = {
  paid: { title: '已报销', tone: 'ok' },
  closed: { title: '支付待确认', tone: 'low' },
  not_found: { title: '已同步范围内未查到', tone: 'neutral' },
  unknown: { title: '待核验', tone: 'warn' },
} as const

const isParseFailed = computed(() => !!detail.value && (detail.value.reason === 'parse' || detail.value.parse_status !== 'recognized'))

const badgeInfo = computed(() => {
  if (!detail.value) return { title: '待核验', tone: 'warn' as const }
  if (isParseFailed.value) return { title: '识别异常', tone: 'danger' as const }
  return statusLabels[detail.value.reimbursement] ?? { title: '待核验', tone: 'warn' as const }
})

const adviceText = computed(() => {
  const d = detail.value
  if (!d) return ''
  if (d.reimbursement === 'paid') return 'OA 中已存在对应的已支付报销单，请勿重复提交报销申请。支付登记不代表银行到账。'
  if (d.reimbursement === 'closed') return 'OA 中已有已结束的报销单，但尚未登记支付，请向经办人确认付款状态。'
  if (d.reimbursement === 'not_found') return '在当前已同步的 OA 覆盖范围内未查到已结束报销单。提交前请确认无在途审批。'
  if (d.reason === 'parse') return '未能从上传文件中识别出完整发票号码（可能是非发票文件或模糊图片）。可换用原始电子发票通过「核验一张发票」重查，或移除此误录记录。'
  if (d.reason === 'disabled') return 'OA 同步尚未开启，暂不能自动判断是否已报销，请联系管理员。'
  if (d.reason === 'outside_syncing') return 'OA 历史报销单尚未同步到该发票的开票日期，补齐完成后状态将自动更新。'
  if (d.reason === 'coverage') return 'OA 同期存在待核对附件或同步异常，暂需人工核对 OA 记录。'
  if (d.reason === 'outside') return '该发票开票日不在当前 OA 同步范围内，请另查对应时段的 OA 记录。'
  if (d.reason === 'no_date') return '本次收录未读到有效开票日期，请核对原件与 OA 记录。'
  return '请结合原件与 OA 同步状态核对。'
})

const noticeType = computed<'info' | 'warning' | 'error'>(() => {
  if (!detail.value) return 'info'
  if (isParseFailed.value) return 'error'
  if (detail.value.reimbursement === 'unknown') return 'warning'
  return 'info'
})

const title = computed(() => {
  if (!detail.value) return '发票核对详情'
  return detail.value.number ? `票号 ${detail.value.number}` : '识别异常记录'
})

let seq = 0
async function load() {
  if (!props.modelValue || !props.sourceId) return
  const key = ++seq
  loading.value = true
  error.value = ''
  detail.value = null
  try {
    const res = await folderApi.ledgerDetail(props.sourceId)
    if (key === seq) detail.value = res
  } catch (e) {
    if (key !== seq) return
    error.value = e instanceof ApiError && e.status === 404
      ? '记录不存在或已被移除。'
      : '未能读取发票核对详情，请稍后重试。'
  } finally {
    if (key === seq) loading.value = false
  }
}

watch(() => [props.modelValue, props.sourceId], ([open]) => {
  if (!open) previewOpen.value = false
  if (open) void load()
})

async function remove() {
  if (!detail.value || deleting.value) return
  deleting.value = true
  error.value = ''
  try {
    const id = detail.value.source_id
    await folderApi.deleteSource(id)
    emit('deleted', id)
    emit('update:modelValue', false)
  } catch (e) {
    error.value = e instanceof ApiError && e.code === 'INVOICE_SOURCE_HAS_RISK'
      ? '此记录已关联风险核实证据，为保留审计完整不可移除。'
      : '未能移除记录，请刷新后重试。'
  } finally {
    deleting.value = false
  }
}
</script>

<template>
  <el-drawer :model-value="modelValue" :title="title" size="min(520px, 95vw)" destroy-on-close
    @update:model-value="emit('update:modelValue', $event)">
    <div class="inv-drawer">
      <SiCardSkeleton v-if="loading" :count="2" />
      <SiNotice v-else-if="error" type="error" title="无法读取或操作" :description="error">
        <template #actions><el-button @click="load">重新读取</el-button></template>
      </SiNotice>

      <template v-else-if="detail">
        <SiNotice :type="noticeType" :title="`当前状态：${badgeInfo.title}`" :description="adviceText" />

        <section class="block">
          <h4>票面与收录信息</h4>
          <dl class="facts">
            <div><dt>完整发票号</dt><dd>{{ detail.number || '未识别' }}</dd></div>
            <div v-if="detail.kind"><dt>发票种类</dt><dd>{{ detail.kind }}</dd></div>
            <div v-if="detail.seller_name"><dt>销售方名称</dt><dd>{{ detail.seller_name }}</dd></div>
            <div v-if="detail.item_text"><dt>项目摘要</dt><dd>{{ detail.item_text }}</dd></div>
            <div>
              <dt>价税合计</dt>
              <dd>
                <strong>{{ detail.total != null ? `¥ ${detail.total}` : '—' }}</strong>
                <span v-if="detail.amount != null" class="sub">（金额 ¥ {{ detail.amount }}{{ detail.tax != null ? ` / 税额 ¥ ${detail.tax}` : '' }}）</span>
              </dd>
            </div>
            <div><dt>开票日期</dt><dd>{{ detail.issued_on || '—' }}</dd></div>
            <div><dt>收录时间</dt><dd>{{ formatDateTimeMinute(detail.observed_at) }} · {{ detail.is_baseline ? '首次基线' : '日常收录' }}</dd></div>
          </dl>
        </section>

        <section class="block">
          <h4>原件预览</h4>
          <div v-if="detail.preview_available" class="preview-card">
            <div class="preview-copy">
              <strong>{{ detail.preview_source === 'local' ? '本地加密留存原件' : '关联 OA 报销单附件' }}</strong>
              <p class="meta">
                {{ detail.preview_source === 'local'
                  ? '仅本人可在线查看，支持翻页与 90° 旋转，移除记录时同步清除。'
                  : '本地未留存旧原件，可在线回源预览关联 OA 报销单中对应的票据附件。' }}
              </p>
            </div>
            <el-button size="small" type="primary" plain @click="previewOpen = true">预览原件</el-button>
          </div>
          <p v-else class="meta">
            {{ isParseFailed
              ? '历史旧记录未留存原件，新收录的识别异常 PDF / 图片文件均支持在线预览。'
              : '普通已识别记录不占用服务器存储；命中风险或识别异常时自动加密留存原件，已关联 OA 报销单时自动回源预览 OA 附件。' }}
          </p>
        </section>

        <section class="block">
          <h4>关联 OA 报销单</h4>
          <div v-if="detail.orders.length" class="order-list">
            <div v-for="(o, idx) in detail.orders" :key="idx" class="order-card">
              <div class="order-top">
                <strong>{{ o.company }}</strong>
                <SiBadge :tone="o.payment_status === 'paid' ? 'ok' : 'low'">
                  {{ o.payment_status === 'paid' ? 'OA 已登记支付' : '支付待确认' }}
                </SiBadge>
              </div>
              <p class="meta">报销单号：{{ o.order_number || '未记录' }}</p>
              <p class="meta">
                {{ o.declared_date ? `申报日期：${o.declared_date}` : '申报日期未登记' }}
                {{ o.paid_date ? ` · 支付日期：${o.paid_date}` : '' }}
              </p>
            </div>
          </div>
          <p v-else class="meta">当前未匹配到已同步的 OA 已结束报销单。</p>
        </section>

        <section v-if="detail.risks.length" class="block">
          <h4>关联风险事件</h4>
          <div v-for="r in detail.risks" :key="r.id" class="risk-row">
            <div class="risk-copy">
              <strong>{{ riskLabels[r.risk_type] ?? '发票风险待核实' }}</strong>
              <p v-if="riskShortExplain[r.risk_type]" class="risk-desc">{{ riskShortExplain[r.risk_type] }}</p>
              <p class="meta">{{ formatDateTimeMinute(r.created_at) }} · {{ r.status === 'verified' ? '已核实' : '待核实' }}</p>
            </div>
            <el-button size="small" @click="emit('openRisk', r.id)">查看证据</el-button>
          </div>
        </section>

        <footer class="drawer-foot">
          <span class="meta">
            {{ detail.removable ? '误收录或废弃记录可从本人历史移除，不影响 OA 单据。' : '此记录已关联风险核实证据，为保留审计完整不可移除。' }}
          </span>
          <el-popconfirm v-if="detail.removable" title="确认从本人历史中移除这条收录记录？" width="280"
            confirm-button-text="确认移除" cancel-button-text="取消" @confirm="remove">
            <template #reference>
              <el-button type="danger" plain size="small" :loading="deleting">从本人历史中移除</el-button>
            </template>
          </el-popconfirm>
          <el-button v-else type="danger" plain size="small" disabled>不可移除</el-button>
        </footer>
      </template>
    </div>
    <InvoicePreviewDialog
      v-if="detail"
      v-model="previewOpen"
      :title="detail.number ? `原件预览 · ${detail.number}` : '原件预览 · 识别异常记录'"
      :subtitle="detail.issued_on ? `开票日期 ${detail.issued_on}${detail.total != null ? ` · 价税合计 ¥ ${detail.total}` : ''}` : undefined"
      :fetch-info="fetchPreviewInfo"
      :fetch-page="fetchPreviewPage"
    />
  </el-drawer>
</template>

<style scoped>
.inv-drawer { display: grid; gap: 16px; font: var(--si-font-body); color: var(--si-ink-1); font-variant-numeric: tabular-nums; }
.block { display: grid; gap: 8px; }
h4 { margin: 0; font: var(--si-font-meta); font-weight: 600; color: var(--si-ink-3); }
.facts { margin: 0; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); overflow: hidden; }
.facts > div { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; padding: 10px 14px; border-top: 1px solid var(--si-hair-faint); }
.facts > div:first-child { border-top: 0; }
.facts dt { color: var(--si-ink-3); font: var(--si-font-meta); flex: none; }
.facts dd { margin: 0; text-align: right; color: var(--si-ink-1); overflow-wrap: anywhere; }
.sub { color: var(--si-ink-3); font: var(--si-font-meta); }
.order-list { display: grid; gap: 8px; }
.order-card { border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); padding: 12px; background: var(--si-card-2); display: grid; gap: 4px; }
.order-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
.preview-card { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 10px 12px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-card-2); }
.preview-copy { display: grid; gap: 3px; }
.risk-row { display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 10px 12px; border: 1px solid var(--si-danger-line); border-radius: var(--si-radius-md); background: var(--si-danger-soft); }
.risk-copy { display: grid; gap: 3px; }
.risk-row strong { color: var(--si-danger-ink); }
.risk-desc { margin: 0; font: var(--si-font-meta); color: var(--si-ink-2); }
.meta { margin: 0; font: var(--si-font-meta); color: var(--si-ink-3); }
.drawer-foot { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; padding-top: 12px; border-top: 1px solid var(--si-hair); }
</style>
