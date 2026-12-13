<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { RefreshCw } from '@lucide/vue'
import { platform, type InvoiceWatchState } from '@/platform'
import { folderApi, PAGE_SIZE, type LedgerPage, type LedgerRow } from '@/api/invoiceFolder'
import { useAuthStore } from '@/stores/auth'
import { formatDateTimeMinute } from '@/utils/time'
import InvoiceQuickCheck from './InvoiceQuickCheck.vue'
import SettingSection from '@/components/SettingSection.vue'
import SiCardSkeleton from '@/components/ui/SiCardSkeleton.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import SiBadge from '@/components/ui/SiBadge.vue'

const props = defineProps<{ state: InvoiceWatchState | null; generation: number }>()
const auth = useAuthStore()
const current = ref(platform.isDesktop)
const ledger = ref<LedgerPage | null>(null)
const busy = ref(false), error = ref(false), offset = ref(0)
const filter = ref<'all' | LedgerRow['reimbursement']>('all')
const range = ref<string[] | null>(null)
const historyStatus = computed(() => current.value || filter.value === 'all' ? undefined : filter.value)
const labels = {
  paid: { title: '已报销', tone: 'ok' }, closed: { title: '支付待确认', tone: 'low' },
  not_found: { title: '覆盖内未查到', tone: 'neutral' }, unknown: { title: '待核验', tone: 'warn' },
} as const
const reasons: Record<string, string> = {
  disabled: '尚未开放 OA 同步', coverage: '两家公司的同步范围不完整', outside: '开票日期超出覆盖范围',
  no_date: '缺少本次收录的开票日期', parse: '未能确认票号，请查看识别异常',
  pending: '文件未稳定或还在排队', unlinked: '回执未匹配，请核对本人历史',
}
const controls = ['all', 'paid', 'closed', 'not_found', 'unknown'] as const
const rows = computed(() => (ledger.value?.items ?? []).map((r, i) => ({ ...r, index: i })))
const visible = computed(() => current.value && filter.value !== 'all'
  ? rows.value.filter(r => r.reimbursement === filter.value) : rows.value)
function count(k: typeof controls[number]) {
  if (current.value) return k === 'all' ? rows.value.length : rows.value.filter(r => r.reimbursement === k).length
  const counts = ledger.value?.counts
  if (!counts) return null
  return k === 'all' ? Object.values(counts).reduce((sum, n) => sum + n, 0) : counts[k]
}
function clearFilters() {
  offset.value = 0; filter.value = 'all'; range.value = null
}
const scope = computed(() => ledger.value?.coverage)
const blocked = computed(() => {
  if (!current.value) return ''
  const s = props.state
  if (!s) return '尚未取得本机状态，请在下方核对目录，或切换至本人历史。'
  if (!s.bound) return '请在下方选择本机收票目录。'
  if (s.state === 'baseline') return '正在建立目录基线，请稍后刷新。'
  if (['restricted', 'stale_binding', 'offline'].includes(s.state)) return '请先恢复连接并核对本机目录授权。'
  return ''
})
let seq = 0
async function read() {
  const request = ++seq, owner = auth.user?.id
  ledger.value = null; busy.value = false; error.value = false
  if (!owner || !auth.can('use.invoice_folder') || blocked.value) return
  busy.value = true
  try {
    const page = current.value ? await platform.invoiceFolder.ledger(owner, offset.value)
      : await folderApi.ledger(offset.value, range.value, historyStatus.value)
    if (request !== seq || owner !== auth.user?.id) return
    if (!page?.coverage || !Array.isArray(page.items)
      || (!current.value && (!page.counts || page.total == null))) error.value = true
    else if (!current.value && offset.value && !page.items.length) offset.value = 0
    else ledger.value = page
  } catch { if (request === seq) error.value = true }
  finally { if (request === seq) busy.value = false }
}
watch([current, () => props.generation, () => auth.user?.id], clearFilters)
watch([historyStatus, range], () => { if (!current.value) offset.value = 0 })
watch([current, offset, historyStatus, range, () => props.generation, () => auth.user?.id,
  () => current.value ? props.state?.state : undefined, () => current.value ? props.state?.pending : undefined,
  blocked], () => void read(), { immediate: true })
onBeforeUnmount(() => { seq++ })

function evidence(row: LedgerRow) {
  const multiple = (row.orders ?? 0) > 1 ? row.orders + ' 张报销单 · ' : ''
  if (row.reimbursement === 'paid') return multiple + 'OA 已登记支付' + (row.paid_date ? ' · ' + row.paid_date : '')
  if (row.reimbursement === 'closed') return multiple + 'OA 流程已结束'
  if (row.reimbursement === 'not_found') return '未匹配已结束的报销单'
  return reasons[row.reason ?? ''] ?? '请核对票据及同步状态'
}
</script>

<template>
  <SettingSection title="发票清单" :description="current ? '当前目录最近一次扫描，按文件分组，一张发票一行。' : '本人历史收录，包含已移出目录的记录，不代表本机现状。'">
    <template #actions>
      <div class="ledger-actions">
        <InvoiceQuickCheck />
        <el-button :disabled="busy || !!blocked" @click="read"><RefreshCw :size="15" aria-hidden="true" /><span>刷新清单</span></el-button>
      </div>
    </template>
    <div v-if="platform.isDesktop" class="switch" role="group" aria-label="清单范围">
      <button type="button" :aria-pressed="current" @click="current = true">当前目录</button>
      <button type="button" :aria-pressed="!current" @click="current = false">本人历史</button>
    </div>
    <div v-if="!current" class="dates" role="group" aria-label="按收录日期筛选">
      <span>收录日期</span>
      <el-date-picker v-model="range" type="daterange" value-format="YYYY-MM-DD" range-separator="至"
        start-placeholder="收录开始日期" end-placeholder="收录结束日期" />
      <el-button text :disabled="!range?.length && filter === 'all'" @click="clearFilters">清空筛选</el-button>
    </div>
    <div v-if="ledger && scope" class="scope" role="status">
      <strong v-if="!current">共匹配 {{ ledger.total }} 条</strong>
      <span v-if="current && state?.paused">监听暂停 · 仅显示上次扫描</span>
      <span v-else-if="current && state?.state !== 'watching'">本机扫描或提交尚未完成</span>
      <span v-if="!scope.live_allowed">尚未开放 OA 同步</span>
      <span v-else-if="!scope.ready || scope.failure_count">两家公司未完整覆盖，未命中仍需核验</span>
      <span v-else>共同覆盖 {{ scope.covered_from }} 至 {{ scope.covered_to }}</span>
      <span v-if="scope.last_success_at">最近同步 {{ formatDateTimeMinute(scope.last_success_at) }}</span>
    </div>
    <div v-if="!current || rows.length" class="filters" role="group"
      :aria-label="current ? '筛选本页报销状态' : '筛选历史报销状态'">
      <button v-for="k in controls" :key="k" type="button" :aria-pressed="filter === k" @click="filter = k">
        {{ k === 'all' ? (current ? '本页全部' : '全部') : labels[k].title }}
        <b>{{ count(k) }}</b>
      </button>
    </div>
    <SiNotice v-if="blocked" type="info" :title="blocked" />
    <SiCardSkeleton v-else-if="busy" :count="1" />
    <SiNotice v-else-if="error" type="error" title="未能读取发票清单"
      :description="current ? '请核对网络、设备授权和客户端版本。旧版请切换至本人历史。' : '请检查网络与账号权限，再刷新清单。'" />
    <template v-else-if="ledger && scope">
      <div v-if="visible.length" class="entries" role="list" aria-label="逐票核对结果">
        <div v-for="r in visible" :key="r.source_id || 'waiting-' + r.index" class="entry" role="listitem">
          <div class="name">
            <b>{{ r.number_hint ? '票号 ' + r.number_hint : r.source_id ? '识别异常' : '文件待确认' }}</b>
            <small>
              <template v-if="r.file_index != null">文件 {{ offset + r.file_index + 1 }} · </template>
              {{ r.source_id ? (r.is_baseline ? '首次收录' : '日常收录') : '尚无可核对回执' }}
              {{ r.observed_at ? formatDateTimeMinute(r.observed_at) : '' }}
            </small>
          </div>
          <div class="facts">
            <b>{{ r.total != null ? '¥ ' + r.total : '—' }}</b>
            <small v-if="r.issued_on">开票 {{ r.issued_on }}</small>
          </div>
          <div class="result">
            <SiBadge :tone="labels[r.reimbursement]?.tone || 'warn'" dot>{{ labels[r.reimbursement]?.title || '待核验' }}</SiBadge>
            <small>{{ evidence(r) }}</small>
          </div>
        </div>
      </div>
      <p v-else class="hint">{{ !current ? '没有符合条件的收录记录。' : rows.length ? '本页没有符合筛选的记录。' : '本页尚无可核对的文件，请检查目录或刷新。' }}</p>
      <footer>
        <p class="hint">已报销以 OA 支付登记为准，不代表银行到账。未查到不等于未报销。</p>
        <nav v-if="offset || ledger.more" aria-label="发票清单翻页">
          <el-button :disabled="!offset" @click="offset -= PAGE_SIZE">上一页</el-button>
          <span>第 {{ offset / PAGE_SIZE + 1 }} 页</span>
          <el-button :disabled="!ledger.more" @click="offset += PAGE_SIZE">下一页</el-button>
        </nav>
      </footer>
    </template>
  </SettingSection>
</template>

<style scoped>
.ledger-actions { display: flex; flex-wrap: wrap; gap: 8px; justify-content: flex-end; }
.ledger-actions :deep(.el-button) { margin: 0; }
@container (max-width: 600px) {
  .ledger-actions { flex-direction: column; }
}
.el-button svg { margin-right: 6px; }
.switch, .dates, .filters, .scope, footer, nav { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.switch { width: fit-content; padding: 4px; background: var(--si-hover-bg); border-radius: 12px; margin-bottom: 12px; }
button:not(.el-button) { cursor: pointer; border: 0; background: transparent; padding: 6px 12px; border-radius: 8px; font: var(--si-font-body); color: var(--si-ink-2); }
.switch [aria-pressed="true"] { background: var(--si-surface-1); box-shadow: var(--si-shadow-1); }
.switch button[aria-pressed="true"], .filters button[aria-pressed="true"] { color: var(--si-blue-ink); font-weight: 600; }
.dates { font: var(--si-font-body); color: var(--si-ink-2); }
.dates :deep(.el-date-editor) { flex: 0 1 300px; max-width: 100%; }
.filters { margin: 12px 0; gap: 4px; }
.filters button[aria-pressed="true"] { background: var(--si-blue-tint); }
.filters b { margin-left: 4px; font: var(--si-font-badge); }
button:focus-visible { outline: 2px solid var(--si-blue-ink); outline-offset: 2px; }
.scope, .hint, small, nav { color: var(--si-ink-3); font: var(--si-font-meta); }
.scope { column-gap: 20px; }
.dates + .scope { margin-top: 12px; }
.scope strong { color: var(--si-ink-2); font-variant-numeric: tabular-nums; }
.entries { max-height: 48vh; overflow-y: auto; }
.entry { display: grid; align-items: center; grid-template-columns: minmax(0, 1fr) minmax(132px, 0.62fr) minmax(0, 1fr); gap: 24px; padding: 12px 4px; border-top: 1px solid var(--si-hair-faint); font: var(--si-font-body); }
.entry > div { min-width: 0; overflow-wrap: anywhere; }
.entry b { font-weight: 600; color: var(--si-ink-1); }
small { display: block; margin-top: 4px; }
.entries, .filters, nav { font-variant-numeric: tabular-nums; }
.facts { text-align: right; }
footer { justify-content: space-between; margin-top: 12px; }
.hint { margin: 0; }
@container (max-width: 660px) {
  .entry { grid-template-columns: minmax(0, 1fr) minmax(108px, auto); gap: 8px; }
  .result { grid-column: 1 / -1; display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .result small { margin: 0; }
}
</style>
