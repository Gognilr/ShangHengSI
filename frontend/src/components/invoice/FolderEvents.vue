<script setup lang="ts">
import { computed, ref, watch, onBeforeUnmount } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { folderApi, PAGE_SIZE, riskLabels, sourceReasons, type FolderRisk, type FolderSource } from '@/api/invoiceFolder'
import { formatDateTimeMinute } from '@/utils/time'
import SiNotice from '@/components/ui/SiNotice.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiCardSkeleton from '@/components/ui/SiCardSkeleton.vue'
const props = defineProps<{ view: 'ledger' | 'risks' | 'sources' }>()
const emit = defineEmits<{ changed: [] }>()
const auth = useAuthStore(), route = useRoute(), router = useRouter()
const audit = computed(() => auth.can('content.invoice_audit')), own = computed(() => auth.can('use.invoice_folder'))
type Tab = 'open' | 'verified' | 'sources' | 'failed'
const tabs: { id: Tab; label: string }[] = [{id:'open',label:'待处理风险'},{id:'verified',label:'已核实历史'},{id:'sources',label:'本人全部收录'},{id:'failed',label:'识别异常'}]
const tab = ref<Tab>(props.view === 'sources' ? 'sources' : 'open'), offset = ref(0), loading = ref(false), error = ref(''), more = ref(false)
const risks = ref<FolderRisk[]>([]), sources = ref<FolderSource[]>([])
const riskTab = computed(() => tab.value === 'open' || tab.value === 'verified')
let seq = 0, detailSeq = 0, active = true
async function load() {
  const key = ++seq
  risks.value = []; sources.value = []; more.value = false; error.value = ''; loading.value = true
  try {
    if (riskTab.value && (audit.value || own.value)) {
      const v = await folderApi.risks(audit.value, tab.value === 'verified' ? 'verified' : 'open', offset.value)
      if (active && key === seq) { more.value = v.items.length > PAGE_SIZE; risks.value = v.items.slice(0,PAGE_SIZE) }
    } else if (own.value) {
      const v = await folderApi.sources(tab.value === 'failed',offset.value)
      if (active && key === seq) { more.value = v.items.length > PAGE_SIZE; sources.value = v.items.slice(0,PAGE_SIZE) }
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
async function readDetail() {
  const key = ++detailSeq, target = id.value
  detail.value = null; detailError.value = ''; detailBusy.value = false; verifying.value = false; note.value = ''
  if (!target) return
  if (!(audit.value || own.value) || !/^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i.test(target)) { detailError.value = '无权查看或记录不存在。'; return }
  detailBusy.value = true
  try { const v = await folderApi.detail(target); if (active && key === detailSeq && v.id === target) detail.value = v }
  catch { if (active && key === detailSeq) detailError.value = '无法读取此记录。请核对会话、访问权限和网络。' }
  finally { if (active && key === detailSeq) detailBusy.value = false }
}
watch([id,() => auth.user?.id,audit,own], () => void readDetail(), { immediate:true })
function open(id: string) { void router.push({path:'/invoice/folder',query:{risk:id}}) }
function close() { const q = {...route.query}; delete q.risk; void router.replace({path:route.path,query:q}) }
async function verify() {
  if (!audit.value || !detail.value || detail.value.status !== 'open' || verifying.value) return
  const key = detailSeq, target = detail.value.id
  verifying.value = true; detailError.value = ''
  try {
    const v = await folderApi.verify(target,note.value.trim())
    if (active && key === detailSeq) { detail.value = v; note.value = ''; emit('changed'); await load() }
  } catch { if (active && key === detailSeq) detailError.value = '未确认核实成功，请重新读取事件后再操作。' }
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
  <el-drawer title="发票风险证据" :model-value="!!id" size="min(520px, 95vw)" destroy-on-close @close="close">
    <SiCardSkeleton v-if="detailBusy" :count="1" />
    <SiNotice v-if="detailError" type="warning" :title="detailError"><template #actions><el-button @click="readDetail">重新读取</el-button></template></SiNotice>
    <template v-if="detail">
      <h3>{{ riskLabels[detail.risk_type] ?? '待核验事件' }}</h3><p>{{ detail.status === 'verified' ? '已核实' : '待核实' }} · {{ formatDateTimeMinute(detail.created_at) }}<span v-if="detail.is_late"> · 后续同步补发</span></p>
      <p v-if="audit && detail.invoice" class="hint">票号：{{ detail.invoice.number || '未记录' }} · 票面日期：{{ detail.invoice.date || '未记录' }} · 价税合计：{{ detail.invoice.total ?? '未记录' }}</p>
      <section v-for="(o,i) in detail.orders" :key="i" class="order"><b>{{ o.company }}</b><p>报销单号：{{ o.order_number ?? '未记录' }}</p><p>{{ paid(o.payment_status) }} · 支付日期：{{ o.paid_date || '未登记' }}</p><p>来源：OA 报销记录</p></section>
      <p v-if="!detail.orders.length" class="hint">本事件没有关联的 OA 报销单。</p>
      <p class="hint">OA 支付登记不是银行流水。核实只确认本次事件，不删除历史或变更 OA 单据。</p>
      <template v-if="audit && detail.status === 'open'"><el-input v-model="note" type="textarea" maxlength="500" :rows="2" aria-label="本次核实说明" placeholder="本次核实说明（选填）" />
        <el-popconfirm title="仅将本次事件标记为已核实？" confirm-button-text="确认核实" cancel-button-text="取消" @confirm="verify"><template #reference><el-button type="primary" :disabled="verifying" class="verify">核实本次事件</el-button></template></el-popconfirm>
      </template>
      <p v-if="audit && detail.verified_at">核实时间：{{ formatDateTimeMinute(detail.verified_at) }}</p><p v-if="audit && detail.note">核实说明：{{ detail.note }}</p>
    </template>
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
.row, .order { padding: 12px 0; border-top: 1px solid var(--si-hair-faint); }
.row > div { flex: 1; }
.row p,.order p,.hint { margin: 5px 0; font: var(--si-font-meta); color: var(--si-ink-3); }
.row b, .order b { color: var(--si-ink-1); font: var(--si-font-label); }
.verify { margin-top: 10px; }
</style>
