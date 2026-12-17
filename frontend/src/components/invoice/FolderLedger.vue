<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ChevronRight, RefreshCw } from '@lucide/vue'
import { platform, type InvoiceWatchState } from '@/platform'
import { folderApi, PAGE_SIZE, type LedgerPage, type LedgerRow } from '@/api/invoiceFolder'
import { useAuthStore } from '@/stores/auth'
import { formatDateTimeMinute } from '@/utils/time'
import FolderInvoiceDrawer from '@/components/invoice/FolderInvoiceDrawer.vue'
import IllusFolder from '@/components/brand/illus/IllusFolder.vue'
import SiCardSkeleton from '@/components/ui/SiCardSkeleton.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import SiBadge from '@/components/ui/SiBadge.vue'

const props = defineProps<{ state: InvoiceWatchState | null; generation: number; active: boolean; refreshId: number }>()
const emit = defineEmits<{ scope: [LedgerPage['coverage'] | null]; openRisk: [riskId: string] }>()
const auth = useAuthStore()
const current = ref(platform.isDesktop)
const ledger = ref<LedgerPage | null>(null)
const busy = ref(false)
const error = ref(false)
const offset = ref(0)
type FilterKey = 'all' | LedgerRow['reimbursement'] | 'parse_failed'
const filter = ref<FilterKey>('all')
const range = ref<string[] | null>(null)

const drawerOpen = ref(false)
const selectedSourceId = ref<string | null>(null)

const historyStatus = computed(() => (
  current.value || filter.value === 'all' || filter.value === 'parse_failed' ? undefined : filter.value
))
const historyParseFailed = computed(() => !current.value && filter.value === 'parse_failed')

const labels = {
  paid: { title: '已报销', tone: 'ok' },
  closed: { title: '支付待确认', tone: 'low' },
  not_found: { title: '已同步范围内未查到', tone: 'neutral' },
  unknown: { title: '待核验', tone: 'warn' },
  parse_failed: { title: '识别异常', tone: 'danger' },
} as const

const reasons: Record<string, string> = {
  disabled: '未开启 OA 同步，请联系管理员',
  outside_syncing: 'OA 尚未同步到该开票日期，补齐后将自动更新',
  coverage: 'OA 同期存在待核对附件或同步异常，暂需人工确认',
  outside: '开票日不在已同步范围，请另查对应时段的 OA',
  no_date: '缺少本次收录的开票日期',
  parse: '未识别出有效票号，点击查看原因或移除',
  pending: '文件正在写入或排队，稍后刷新',
  unlinked: '回执未匹配，请核对本人历史',
}

const controls: FilterKey[] = ['all', 'paid', 'closed', 'not_found', 'unknown', 'parse_failed']
const rows = computed(() => (ledger.value?.items ?? []).map((r, i) => ({ ...r, index: i })))

function isParseFailed(r: LedgerRow) {
  return !!r.source_id && (r.reason === 'parse' || (r.parse_status != null && r.parse_status !== 'recognized'))
}

const visible = computed(() => {
  if (!current.value || filter.value === 'all') return rows.value
  if (filter.value === 'parse_failed') return rows.value.filter(isParseFailed)
  return rows.value.filter(r => r.reimbursement === filter.value)
})

function count(k: FilterKey) {
  if (current.value) {
    if (k === 'all') return rows.value.length
    if (k === 'parse_failed') return rows.value.filter(isParseFailed).length
    return rows.value.filter(r => r.reimbursement === k).length
  }
  if (k === 'parse_failed') return ledger.value?.parse_failed_count ?? 0
  const counts = ledger.value?.counts
  if (!counts) return null
  return k === 'all' ? Object.values(counts).reduce((sum, n) => sum + n, 0) : counts[k]
}

function clearFilters() {
  offset.value = 0
  filter.value = 'all'
  range.value = null
}

const blocked = computed(() => {
  if (!current.value) return ''
  const s = props.state
  if (!s?.bound) return 'unbound'
  if (s.state === 'baseline') return '正在建立目录基线，请稍后刷新。'
  if (['restricted', 'stale_binding', 'offline'].includes(s.state)) return '请先恢复连接并核对本机目录授权。'
  return ''
})

let seq = 0
async function read() {
  const request = ++seq
  const owner = auth.user?.id
  busy.value = false
  if (!props.active) return
  ledger.value = null
  error.value = false
  if (!owner || !auth.can('use.invoice_folder')) return
  if (blocked.value) {
    emit('scope', null)
    return
  }
  busy.value = true
  try {
    const page = current.value
      ? await platform.invoiceFolder.ledger(owner, offset.value)
      : await folderApi.ledger(offset.value, range.value, historyStatus.value, historyParseFailed.value)
    if (request !== seq || owner !== auth.user?.id) return
    if (!page?.coverage || !Array.isArray(page.items)
      || (!current.value && (!page.counts || page.total == null))) {
      error.value = true
    } else if (!current.value && offset.value && !page.items.length) {
      offset.value = 0
    } else {
      ledger.value = page
    }
  } catch {
    if (request === seq) error.value = true
  } finally {
    if (request === seq) {
      busy.value = false
      emit('scope', ledger.value?.coverage ?? null)
    }
  }
}

watch([current, () => props.generation, () => auth.user?.id], clearFilters)
watch([historyStatus, historyParseFailed, range], () => { if (!current.value) offset.value = 0 })
watch(
  [
    current, offset, historyStatus, historyParseFailed, range,
    () => props.active, () => props.refreshId, () => props.generation, () => auth.user?.id,
    () => (current.value ? props.state?.state : undefined),
    () => (current.value ? props.state?.pending : undefined),
    blocked,
  ],
  () => void read(),
  { immediate: true },
)
onBeforeUnmount(() => { seq++ })

function displayNumber(row: LedgerRow) {
  if (row.number) return row.number
  if (row.number_hint) return '票号 ' + row.number_hint
  return row.source_id ? '未识别出有效发票' : '文件待确认'
}

function rowBadge(row: LedgerRow) {
  if (isParseFailed(row)) return labels.parse_failed
  return labels[row.reimbursement] ?? labels.unknown
}

function evidence(row: LedgerRow) {
  const multiple = (row.orders ?? 0) > 1 ? `${row.orders} 张报销单 · ` : ''
  if (row.reimbursement === 'paid') return `${multiple}OA 已登记支付${row.paid_date ? ' · ' + row.paid_date : ''}`
  if (row.reimbursement === 'closed') return `${multiple}已有结束的报销单，请向经办人核对`
  if (row.reimbursement === 'not_found') return '未匹配已结束单据，提交前请再核对 OA'
  return reasons[row.reason ?? ''] ?? '请核对票据及同步状态'
}

function openDetail(row: LedgerRow) {
  if (!row.source_id) return
  selectedSourceId.value = row.source_id
  drawerOpen.value = true
}

function onDeleted() {
  void read()
}

function onOpenRisk(riskId: string) {
  drawerOpen.value = false
  emit('openRisk', riskId)
}
</script>

<template>
  <div class="ledger">
    <div v-if="platform.isDesktop" class="toolbar">
      <div class="switch" role="group" aria-label="清单范围">
        <button type="button" :aria-pressed="current" @click="current = true">本机目录</button>
        <button type="button" :aria-pressed="!current" @click="current = false">本人历史</button>
      </div>
      <el-button v-if="current && !blocked" text class="refresh" :disabled="busy" @click="read">
        <RefreshCw :size="15" aria-hidden="true" />刷新清单
      </el-button>
    </div>

    <div v-if="platform.isDesktop" v-show="current"><slot /></div>

    <div v-if="!current" class="dates" role="group" aria-label="按收录日期筛选">
      <span class="date-label">收录日期</span>
      <el-date-picker v-model="range" type="daterange" value-format="YYYY-MM-DD" range-separator="至"
        start-placeholder="收录开始日期" end-placeholder="收录结束日期" />
      <el-button text :disabled="!range?.length && filter === 'all'" @click="clearFilters">清空筛选</el-button>
      <el-button text class="refresh" :disabled="busy" @click="read">
        <RefreshCw :size="15" aria-hidden="true" />刷新清单
      </el-button>
    </div>
    <p v-if="!current && !platform.isDesktop" class="hint platforms">自动监听多级目录收票请使用 Windows 客户端。</p>
    <p v-else-if="!current" class="hint platforms">点击任意一行可查看完整票面、关联报销单或移除误录记录。</p>

    <div v-if="ledger && current" class="scope" role="status">
      <span v-if="state?.paused">已暂停，只显示上次扫描结果</span>
      <span v-else-if="state?.state !== 'watching'">本机扫描或提交尚未完成</span>
    </div>

    <div v-if="(!current && (ledger?.total || range?.length || filter !== 'all')) || rows.length" class="filters"
      role="group" :aria-label="current ? '筛选本页报销状态' : '筛选历史报销状态'">
      <button v-for="k in controls" :key="k" type="button" :aria-pressed="filter === k" @click="filter = k">
        {{ k === 'all' ? (current ? '本页全部' : '全部') : labels[k].title }}
        <b>{{ count(k) }}</b>
      </button>
      <span v-if="ledger && !current" class="count-note" role="status">共匹配 {{ ledger.total }} 条</span>
    </div>
    <p v-else-if="ledger && !current" class="hint count-empty" role="status">共匹配 {{ ledger.total }} 条</p>

    <template v-if="blocked">
      <SiNotice v-if="blocked !== 'unbound'" type="info" :title="blocked" />
    </template>
    <SiCardSkeleton v-else-if="busy" :count="1" />
    <SiNotice v-else-if="error" type="error" title="未能读取发票清单"
      :description="current ? '请核对网络、设备授权和客户端版本。旧版请切换至本人历史。' : '请检查网络与账号权限，再刷新清单。'" />

    <template v-else-if="ledger">
      <div v-if="visible.length" class="entries" role="list" aria-label="逐票核对结果">
        <div class="entry headings" aria-hidden="true">
          <span>发票号码 · 销售方与收录时间</span>
          <span class="facts">价税合计 · 开票日期</span>
          <span>报销状态 · 核对说明</span>
        </div>
        <button v-for="r in visible" :key="r.source_id || 'waiting-' + r.index" type="button"
          class="entry entry-row" :class="{ clickable: !!r.source_id }" :disabled="!r.source_id"
          role="listitem" @click="openDetail(r)">
          <div class="name">
            <b>{{ displayNumber(r) }}</b>
            <small>
              <template v-if="r.seller_name">{{ r.seller_name }} · </template>
              <template v-if="r.file_index != null">文件 {{ offset + r.file_index + 1 }} · </template>
              {{ r.source_id ? (r.is_baseline ? '首次基线' : '日常收录') : '尚无可核对回执' }}
              {{ r.observed_at ? formatDateTimeMinute(r.observed_at) : '' }}
            </small>
          </div>
          <div class="facts">
            <b>{{ r.total != null ? '¥ ' + r.total : '—' }}</b>
            <small v-if="r.issued_on">开票 {{ r.issued_on }}</small>
          </div>
          <div class="result">
            <div class="result-body">
              <SiBadge :tone="rowBadge(r).tone" dot>{{ rowBadge(r).title }}</SiBadge>
              <small>{{ evidence(r) }}</small>
            </div>
            <ChevronRight v-if="r.source_id" :size="16" class="chevron" aria-hidden="true" />
          </div>
        </button>
      </div>
      <div v-else-if="!current && filter === 'all' && !range?.length && !offset" class="empty">
        <div class="si-illus m-inv"><IllusFolder /></div>
        <strong>还没有收录的发票</strong>
        <p>临时核验请切换到「发票报销核验」。{{ platform.isDesktop ? '需要自动收票，请切换到本机目录。' : '自动收票请使用 Windows 客户端。' }}</p>
      </div>
      <p v-else class="hint">
        {{ !current ? '没有符合条件的收录记录。' : rows.length ? '本页没有符合筛选的记录。' : '本页尚无可核对的文件，请将发票放入收票文件夹后刷新。' }}
      </p>
      <footer v-if="visible.length || offset || ledger.more">
        <p class="hint">「已报销」以 OA 支付登记为准，不代表银行到账；「未查到」不等于未在其他渠道报销。</p>
        <nav v-if="offset || ledger.more" aria-label="发票清单翻页">
          <el-button :disabled="!offset" @click="offset -= PAGE_SIZE">上一页</el-button>
          <span>第 {{ offset / PAGE_SIZE + 1 }} 页</span>
          <el-button :disabled="!ledger.more" @click="offset += PAGE_SIZE">下一页</el-button>
        </nav>
      </footer>
    </template>

    <FolderInvoiceDrawer v-model="drawerOpen" :source-id="selectedSourceId" @deleted="onDeleted" @open-risk="onOpenRisk" />
  </div>
</template>

<style scoped>
.ledger { padding: 16px 20px 20px; }
.toolbar, .empty { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; justify-content: space-between; color: var(--si-ink-1); font: var(--si-font-body); }
.toolbar { margin-bottom: 12px; }
.empty { flex-direction: column; padding: 24px 0; text-align: center; }
.empty p { color: var(--si-ink-2); margin: 0; }
.si-illus { width: 132px; }
.el-button svg { margin-right: 6px; }
.switch, .dates, .filters, .scope, footer, nav { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.switch { width: fit-content; padding: 4px; background: var(--si-hover-bg); border-radius: 12px; }
.switch button, .filters button { cursor: pointer; border: 0; background: transparent; padding: 6px 12px; border-radius: 8px; font: var(--si-font-body); color: var(--si-ink-2); }
.switch [aria-pressed="true"] { background: var(--si-surface-1); box-shadow: var(--si-shadow-1); }
.switch button[aria-pressed="true"], .filters button[aria-pressed="true"] { color: var(--si-blue-ink); font-weight: 600; }
.dates { font: var(--si-font-body); color: var(--si-ink-2); }
.dates .date-label { white-space: nowrap; }
.dates :deep(.el-button) { margin-inline: 0; }
.dates .refresh { margin-inline-start: auto; }
.platforms { margin-top: 6px !important; }
.count-note { margin-inline-start: auto; color: var(--si-ink-3); font: var(--si-font-meta); }
.count-empty { margin-top: 12px !important; }
.dates :deep(.el-date-editor) { flex: 0 1 300px; max-width: 100%; min-width: min(216px, 100%); }
.filters { margin: 12px 0; gap: 4px; }
.filters button[aria-pressed="true"] { background: var(--si-blue-tint); }
.filters b { margin-left: 4px; font: var(--si-font-badge); }
button:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; }
.scope, .hint, small, nav { color: var(--si-ink-3); font: var(--si-font-meta); }
.scope { column-gap: 20px; }
.scope:empty { display: none; }
.entries { max-height: 52vh; overflow-y: auto; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); }
.entry { display: grid; align-items: center; grid-template-columns: minmax(0, 1.15fr) minmax(132px, 0.55fr) minmax(0, 1fr); gap: 20px; padding: 12px 14px; border-top: 1px solid var(--si-hair-faint); font: var(--si-font-body); }
.entry-row { width: 100%; text-align: left; background: var(--si-surface-1); border-right: 0; border-bottom: 0; border-left: 2px solid transparent; transition: background 180ms ease, border-color 180ms ease; }
.entry-row.clickable { cursor: pointer; }
.entry-row.clickable:hover { background: var(--si-hover-bg); border-left-color: var(--si-brand); }
.entry-row:disabled { cursor: default; opacity: 0.9; }
.headings { position: sticky; top: 0; z-index: 1; background: var(--si-surface-2); color: var(--si-ink-3); font: var(--si-font-meta); padding-block: 8px; border-top: 0; }
.entry > div { min-width: 0; overflow-wrap: anywhere; }
.entry b { font-weight: 600; color: var(--si-ink-1); }
small { display: block; margin-top: 4px; }
.entries, .filters, nav { font-variant-numeric: tabular-nums; }
.facts { text-align: right; }
.result { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.result-body { min-width: 0; }
.chevron { flex: none; color: var(--si-ink-4); }
.entry-row.clickable:hover .chevron { color: var(--si-brand); }
footer { justify-content: space-between; margin-top: 12px; }
.hint { margin: 0; }
@container (max-width: 660px) {
  .headings { display: none; }
  .entry { grid-template-columns: minmax(0, 1fr) minmax(108px, auto); gap: 8px; }
  .result { grid-column: 1 / -1; }
  .result-body { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .result-body small { margin: 0; }
}
</style>
