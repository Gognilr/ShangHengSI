<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronDown, RefreshCw } from '@lucide/vue'
import SiBadge, { type BadgeTone } from '@/components/ui/SiBadge.vue'
import type { QuickCheckItem } from '@/api/invoiceFolder'
import { QUICK_CHECK_LABELS } from '@/utils/labels'
import { money } from './money'
import { invoiceCents } from './liveSnapshot'
import { quickReason, quickStatus } from './quickCheck'
import QuickCheckOrderNumber from './QuickCheckOrderNumber.vue'
import QuickCheckEvidence from './QuickCheckEvidence.vue'

const props = defineProps<{
  rows: QuickCheckItem[]; single: boolean; busy: boolean; canRetry: (item: QuickCheckItem) => boolean
}>()
const emit = defineEmits<{ retry: [index: number] }>()
type Status = keyof typeof QUICK_CHECK_LABELS
type Filter = 'all' | Status
const filter = ref<Filter>('all'), open = ref('')
const options: Filter[] = ['all', 'paid', 'closed', 'not_found', 'unknown', 'failed']
const tones: Record<Status, BadgeTone> = { paid:'warn', closed:'low', not_found:'brand', unknown:'neutral', failed:'danger' }
const results = computed(() => props.rows.map(item => {
  const status = quickStatus(item)
  const orders = item.orders ?? []
  const orderCount = Number.isInteger(item.orders_total) && item.orders_total! > orders.length ? item.orders_total! : orders.length
  const source = [item.file_name, item.member_name, Number.isInteger(item.page) && item.page! > 0 ? `第 ${item.page} 页` : '']
    .filter(Boolean).join(' · ')
  const number = /^••••(.{1,4})$/u.exec(item.number_hint ?? '')?.[1]
  const title = [number && '尾号 ' + number, item.seller_name].filter(Boolean).join(' · ') || item.file_name
  const amount = invoiceCents(item.total) === null ? null : money(item.total)
  return { item, status, orders, orderCount, first:orders[0], source, title, amount }
}))
const counts = computed(() => {
  const count = { all:props.rows.length, paid:0, closed:0, not_found:0, unknown:0, failed:0 }
  for (const row of results.value) count[row.status]++
  return count
})
const visible = computed(() => filter.value === 'all' ? results.value : results.value.filter(r => r.status === filter.value))
const only = computed(() => props.single ? results.value[0] : undefined)
watch(() => props.rows.length, n => { if (!n) { filter.value = 'all'; open.value = '' } })
watch(counts, next => { if (!next[filter.value]) filter.value = 'all' })
function toggle(id: string) { open.value = open.value === id ? '' : id }
</script>

<template>
  <div class="results">
    <article v-if="only" class="single" aria-label="单张核验结果">
      <header class="single-head">
        <div class="ticket">
          <h3>{{ only.title }}</h3>
          <p class="sub">{{ [only.item.issued_on, only.source].filter(Boolean).join(' · ') }}</p>
        </div>
        <dl class="fact">
          <dt>价税合计</dt><dd>{{ only.amount ? '¥' + only.amount : '—' }}</dd>
        </dl>
        <dl class="fact">
          <dt>核验结论</dt><dd><SiBadge :tone="tones[only.status]">{{ QUICK_CHECK_LABELS[only.status] }}</SiBadge></dd>
        </dl>
        <dl v-if="only.first" class="fact">
          <dt>OA 表单号</dt><dd><QuickCheckOrderNumber :order="only.first" /></dd>
        </dl>
      </header>
      <QuickCheckEvidence :item="only.item" :orders="only.orders" :order-count="only.orderCount" />
      <button v-if="canRetry(only.item)" type="button" class="text-action single-retry" :disabled="busy" @click="emit('retry', only.item.file_index)">
        <RefreshCw :size="14" :stroke-width="1.75" aria-hidden="true" />重试此文件
      </button>
    </article>

    <template v-else>
      <div class="filters" role="group" aria-label="筛选核验结论">
        <button v-for="key in options" :key="key" type="button" :aria-pressed="filter === key" :disabled="!counts[key]"
          @click="filter = key">{{ key === 'all' ? '全部' : QUICK_CHECK_LABELS[key] }} <b>{{ counts[key] }}</b></button>
      </div>
      <div class="table-card">
        <table class="table" aria-label="本批发票核验结果">
          <colgroup><col class="invoice-col" /><col class="amount-col" /><col class="status-col" /><col class="oa-col" /><col class="actions-col" /></colgroup>
          <thead><tr><th scope="col">发票信息</th><th scope="col">价税合计</th><th scope="col">核验结论</th><th scope="col">OA 表单号</th><th scope="col">操作</th></tr></thead>
          <tbody>
            <template v-for="row in visible" :key="row.item.id">
              <tr class="record">
                <td class="ticket">
                  <b>{{ row.title }}</b>
                  <p v-if="row.item.kind === 'invoice' || row.source !== row.title" class="sub" :title="row.source">
                    {{ [row.item.issued_on, row.source].filter(Boolean).join(' · ') }}
                  </p>
                  <p v-if="row.item.kind === 'issue'" class="sub">{{ quickReason(row.item) }}</p>
                </td>
                <td class="amount">
                  <span class="small-label" aria-hidden="true">价税合计</span><b>{{ row.amount ? '¥' + row.amount : '—' }}</b>
                </td>
                <td class="status">
                  <SiBadge :tone="tones[row.status]">{{ QUICK_CHECK_LABELS[row.status] }}</SiBadge>
                </td>
                <td class="oa" :class="{ blank: !row.first }">
                  <span v-if="row.first" class="small-label" aria-hidden="true">OA 表单号</span>
                  <div v-if="row.first" class="oa-content">
                    <QuickCheckOrderNumber :order="row.first" />
                    <button v-if="row.orderCount > 1" type="button" class="extra" :aria-expanded="open === row.item.id"
                      :aria-label="`查看另外 ${row.orderCount - 1} 张关联 OA 表单`" @click="toggle(row.item.id)">另 {{ row.orderCount - 1 }} 张</button>
                  </div>
                  <span v-else class="dash">—</span>
                </td>
                <td class="row-actions">
                  <button v-if="canRetry(row.item)" type="button" class="text-action" :disabled="busy" @click="emit('retry', row.item.file_index)">
                    <RefreshCw :size="14" :stroke-width="1.75" aria-hidden="true" />重试此文件
                  </button>
                  <button v-else-if="row.item.kind === 'invoice'" type="button" class="text-action"
                    :aria-expanded="open === row.item.id" @click="toggle(row.item.id)">
                    {{ open === row.item.id ? '收起详情' : row.status === 'not_found' ? '查看范围' : row.status === 'unknown' ? '查看原因' : '展开详情' }}
                    <ChevronDown :size="15" :stroke-width="1.75" aria-hidden="true" :class="{ flipped: open === row.item.id }" />
                  </button>
                  <span v-else class="dash no-action">—</span>
                </td>
              </tr>
              <tr v-if="open === row.item.id" class="expanded">
                <td colspan="5"><QuickCheckEvidence :item="row.item" :orders="row.orders" :order-count="row.orderCount" /></td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>
    </template>
  </div>
</template>

<style scoped>
.results { min-width: 0; container: quick-results / inline-size; }
.single, .table-card { border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-surface-1); box-shadow: var(--si-shadow-1); }
.single { padding: 16px; }
.single-head { display: grid; grid-template-columns: minmax(0, 1.2fr) repeat(2, minmax(0, .53fr)) minmax(0, 1fr); gap: 10px 16px; align-items: start; margin-bottom: 14px; }
.ticket h3 { margin: 0; font: var(--si-font-h3); }
.ticket b, .amount b, .fact dd { font: var(--si-font-h4); }
.ticket, .fact, .amount, .oa { min-width: 0; overflow-wrap: anywhere; }
.amount, .fact dd { font-variant-numeric: tabular-nums; }
.fact { margin: 0; }
.fact dt, .sub, .small-label { color: var(--si-ink-3); font: var(--si-font-meta); }
.fact dd { margin: 3px 0 0; }
.sub { margin: 2px 0 0; }
.filters { position: sticky; z-index: 2; top: 0; display: flex; flex-wrap: wrap; gap: 6px; padding: 0 0 8px; background: var(--si-bg-canvas); }
.filters button, .extra { border: 1px solid var(--si-hair-strong); background: var(--si-surface-1); color: var(--si-ink-2); border-radius: var(--si-radius-control); font: var(--si-font-label-sm); cursor: pointer; }
.filters button { padding: 4px 10px; min-height: 34px; }
.filters b { margin-inline-start: 3px; font-weight: 600; font-variant-numeric: tabular-nums; }
.filters button[aria-pressed="true"], .extra { border-color: var(--si-brand-line); background: var(--si-blue-tint); color: var(--si-blue-ink); }
.filters button:disabled { cursor: default; color: var(--si-ink-3); }
.extra { padding: 2px 6px; white-space: nowrap; }
.table-card { border-radius: var(--si-radius-md); }
.table { width: 100%; table-layout: fixed; border-collapse: separate; border-spacing: 0; text-align: left; }
.invoice-col { width: 30%; } .amount-col { width: 13%; } .status-col { width: 17%; } .oa-col { width: 25%; } .actions-col { width: 15%; }
.table th { background: color-mix(in srgb, var(--si-card-2) 66%, var(--si-blue-tint)); color: var(--si-ink-2); font: var(--si-font-label-sm); }
.table th:first-child { border-start-start-radius: var(--si-radius-md); }
.table th:last-child { border-start-end-radius: var(--si-radius-md); }
.table th, .table td { padding: 8px 12px; vertical-align: middle; }
.table td { border-top: 1px solid var(--si-hair-faint); }
.table td.amount, .table td.status { color: var(--si-ink-1); }
.table .record { height: 56px; }
.table .expanded td { border-top: 0; padding-top: 2px; }
.oa-content { display: flex; align-items: center; gap: 3px; flex-wrap: wrap; min-width: 0; }
.text-action { display: inline-flex; align-items: center; justify-content: start; gap: 3px; padding: 3px 0; min-height: 32px; border: 0; color: var(--si-blue-ink); background: transparent; font: var(--si-font-label-sm); text-align: start; cursor: pointer; }
.text-action svg { flex: none; }
.text-action svg.flipped { transform: rotate(180deg); }
.text-action:disabled { color: var(--si-ink-4); cursor: default; }
.text-action:not(:disabled):hover { text-decoration: underline; }
.single-retry { margin-top: 6px; }
button:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 1px; }
.small-label { display: none; }
.dash { color: var(--si-ink-3); }
@container quick-results (max-width: 740px) {
  .table, .table tbody { display: block; width: 100%; }
  .table thead { position: absolute; width: 1px; height: 1px; padding: 0; clip-path: inset(50%); overflow: hidden; white-space: nowrap; }
  .table colgroup { display: none; }
  .table tr.record { display: grid; height: auto; grid-template-columns: minmax(0, 1fr) auto; grid-template-areas: "ticket status" "amount actions" "oa oa"; padding: 8px 11px; align-items: center; gap: 4px 8px; }
  .table tr + tr { border-top: 1px solid var(--si-hair-faint); }
  .table td { display: block; padding: 0; min-width: 0; border-top: 0; }
  .table .ticket { grid-area: ticket; }
  .table .amount { grid-area: amount; }
  .table .status { grid-area: status; justify-self: end; }
  .table .row-actions { grid-area: actions; justify-self: end; }
  .table .oa { grid-area: oa; display: flex; align-items: center; flex-wrap: wrap; gap: 4px 9px; }
  .table .oa.blank, .no-action { display: none; }
  .small-label { display: inline; margin-inline-end: 5px; }
  .table tr.expanded { display: block; padding: 0 11px 8px; border-top: 0; }
  .single-head { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .single-head .ticket, .single-head .fact:last-child:nth-child(4) { grid-column: 1 / -1; }
}
@container quick-results (max-width: 340px) {
  .table tr.record { grid-template-columns: minmax(0, 1fr); grid-template-areas: "ticket" "status" "amount" "oa" "actions"; }
  .table .status, .table .row-actions { justify-self: start; }
}
</style>
