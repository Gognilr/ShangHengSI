<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Download } from '@lucide/vue'
import { saveBlob } from '@/utils/save'
import { faceKey } from './selection'
import type { Ticket } from './paperGroups'
import { buildSummaryExcelBlob, summarizeLogicalAmounts, type TicketMeta } from './localMeta'

interface SummaryColumn {
  key: keyof TicketMeta | 'seq' | 'copies'
  label: string
  defaultOn: boolean
  editable?: boolean
  numeric?: boolean
}

const ALL_COLUMNS: SummaryColumn[] = [
  { key: 'seq', label: '序号', defaultOn: true },
  { key: 'invoiceType', label: '发票类型', defaultOn: true, editable: true },
  { key: 'invoiceNo', label: '发票号码', defaultOn: true, editable: true },
  { key: 'invoiceCode', label: '发票代码', defaultOn: false, editable: true },
  { key: 'invoiceDate', label: '开票日期', defaultOn: true, editable: true },
  { key: 'seller', label: '销售方', defaultOn: true, editable: true },
  { key: 'buyer', label: '购买方', defaultOn: false, editable: true },
  { key: 'amountTax', label: '价税合计', defaultOn: true, editable: true, numeric: true },
  { key: 'amountNoTax', label: '不含税金额', defaultOn: true, editable: true, numeric: true },
  { key: 'taxAmount', label: '税额', defaultOn: true, editable: true, numeric: true },
  { key: 'copies', label: '份数', defaultOn: false, editable: true },
  { key: 'fileName', label: '文件名', defaultOn: true },
]

const STORAGE_KEY = 'si-invoice-summary-cols-v1'

function loadCols(ephemeral = false): string[] {
  if (!ephemeral) {
    try {
      const raw = localStorage.getItem(STORAGE_KEY)
      if (raw) {
        const parsed = JSON.parse(raw)
        if (Array.isArray(parsed) && parsed.length) return parsed
      }
    } catch { /* ignore */ }
  }
  return ALL_COLUMNS.filter(c => c.defaultOn).map(c => c.key)
}

const visible = defineModel<boolean>({ required: true })
const props = defineProps<{
  items: ReadonlyArray<{ ticket: Ticket; meta: TicketMeta }>
  /** 匿名工具箱模式：显示列偏好仅留存页面内存，不读写 localStorage。 */
  ephemeralPrefs?: boolean
}>()
const emit = defineEmits<{
  editMeta: [key: string, field: keyof TicketMeta, value: string]
  editCopies: [ticket: Ticket, copies: number]
}>()

const activeCols = ref<string[]>(loadCols(props.ephemeralPrefs))
const initialSnapshot = ref(new Map<string, Record<string, string>>())
const exporting = ref(false)

watch(activeCols, val => {
  if (props.ephemeralPrefs) return
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(val)) } catch { /* ignore */ }
}, { deep: true })

watch(visible, open => {
  if (!open) return
  const snap = new Map<string, Record<string, string>>()
  for (const { ticket, meta } of props.items) {
    snap.set(faceKey(ticket), { ...meta, copies: String(ticket.copies ?? 1) })
  }
  initialSnapshot.value = snap
})

const shownColumns = computed(() =>
  ALL_COLUMNS.filter(col => col.key === 'seq' || activeCols.value.includes(col.key)),
)

const summary = computed(() =>
  summarizeLogicalAmounts(props.items.map(i => ({ face: i.ticket, meta: i.meta }))),
)

function toggleCol(key: string, checked: boolean) {
  if (checked && !activeCols.value.includes(key)) activeCols.value.push(key)
  if (!checked) activeCols.value = activeCols.value.filter(k => k !== key)
}

function selectAllCols() {
  activeCols.value = ALL_COLUMNS.map(c => c.key)
}

function resetMinimalCols() {
  activeCols.value = ['seq', 'invoiceNo', 'amountTax']
}

function cellValue(item: { ticket: Ticket; meta: TicketMeta }, col: SummaryColumn, idx: number): string {
  const key = faceKey(item.ticket)
  if (summary.value.detailKeys.has(key) && col.numeric) return ''
  if (col.key === 'seq') return String(idx + 1)
  if (col.key === 'copies') return String(item.ticket.copies ?? 1)
  return item.meta[col.key] ?? ''
}

function isEdited(item: { ticket: Ticket; meta: TicketMeta }, col: SummaryColumn, idx: number): boolean {
  if (!col.editable) return false
  const orig = initialSnapshot.value.get(faceKey(item.ticket))?.[col.key]
  return orig !== undefined && orig !== cellValue(item, col, idx)
}

function onCellChange(item: { ticket: Ticket; meta: TicketMeta }, col: SummaryColumn, value: string) {
  if (col.key === 'copies') {
    const n = Math.max(1, Math.min(100, parseInt(value, 10) || 1))
    emit('editCopies', item.ticket, n)
    return
  }
  if (col.key === 'seq') return
  const cleaned = col.numeric && value.trim()
    ? (Number.isFinite(Number(value)) ? Number(value).toFixed(2) : value.trim())
    : value.trim()
  emit('editMeta', faceKey(item.ticket), col.key, cleaned)
}

function onKeyNav(event: KeyboardEvent, rowIdx: number, colKey: string) {
  if (event.key !== 'Enter') return
  const nextRow = event.shiftKey ? rowIdx - 1 : rowIdx + 1
  if (nextRow < 0 || nextRow >= props.items.length) return
  event.preventDefault()
  const target = document.querySelector<HTMLInputElement>(
    `.summary-tbl input[data-row="${nextRow}"][data-col="${colKey}"]`,
  )
  target?.focus()
  target?.select()
}

async function exportExcel() {
  if (!props.items.length || exporting.value) return
  exporting.value = true
  try {
    const cols = shownColumns.value.map(c => ({ key: c.key, label: c.label, numeric: c.numeric }))
    const rows = props.items.map((item, idx) => {
      const record: Record<string, string> = {}
      for (const col of shownColumns.value) record[col.key] = cellValue(item, col, idx)
      return record
    })
    const totals: Record<string, string> = {
      invoiceNo: `共 ${summary.value.logicalCount} 张`,
      amountTax: summary.value.totalTax,
      amountNoTax: summary.value.totalNoTax,
      taxAmount: summary.value.totalTaxOnly,
    }
    const blob = buildSummaryExcelBlob(cols, rows, totals)
    const stamp = new Date().toISOString().slice(0, 19).replace(/[T:]/g, '-')
    await saveBlob(blob, `票据汇总-${stamp}.xls`)
  } finally {
    exporting.value = false
  }
}
</script>

<template>
  <el-dialog v-model="visible" title="票据汇总" width="min(1120px, 94vw)" top="5vh" destroy-on-close>
    <div class="sum-modal">
      <div class="col-bar">
        <span class="col-title">显示列：</span>
        <label v-for="col in ALL_COLUMNS.filter(c => c.key !== 'seq')" :key="col.key" class="col-opt">
          <input type="checkbox" :checked="activeCols.includes(col.key)"
            @change="toggleCol(col.key, ($event.target as HTMLInputElement).checked)" />
          {{ col.label }}
        </label>
        <span class="col-ops">
          <button type="button" @click="selectAllCols">全选</button>
          <button type="button" @click="resetMinimalCols">精简</button>
        </span>
      </div>

      <div class="tbl-scroll">
        <table class="summary-tbl">
          <thead>
            <tr>
              <th v-for="col in shownColumns" :key="col.key" :class="{ num: col.numeric || col.key === 'seq' }">
                {{ col.label }}
              </th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(item, rIdx) in items" :key="faceKey(item.ticket)"
              :class="{ detail: summary.detailKeys.has(faceKey(item.ticket)) }">
              <td v-for="col in shownColumns" :key="col.key" :class="{ num: col.numeric || col.key === 'seq' }">
                <input v-if="col.editable && !(summary.detailKeys.has(faceKey(item.ticket)) && col.numeric)"
                  :data-row="rIdx" :data-col="col.key"
                  :value="cellValue(item, col, rIdx)"
                  :class="{ edited: isEdited(item, col, rIdx), num: col.numeric }"
                  @change="onCellChange(item, col, ($event.target as HTMLInputElement).value)"
                  @keydown="onKeyNav($event, rIdx, col.key)" />
                <span v-else>{{ cellValue(item, col, rIdx) || '—' }}</span>
              </td>
            </tr>
          </tbody>
          <tfoot>
            <tr>
              <td v-for="(col, cIdx) in shownColumns" :key="col.key" :class="{ num: col.numeric }">
                <template v-if="cIdx === 0"><strong>合计</strong></template>
                <template v-else-if="col.key === 'invoiceNo'">共 {{ summary.logicalCount }} 张</template>
                <template v-else-if="col.key === 'amountTax'"><strong>¥{{ summary.totalTax }}</strong></template>
                <template v-else-if="col.key === 'amountNoTax'"><strong>¥{{ summary.totalNoTax }}</strong></template>
                <template v-else-if="col.key === 'taxAmount'"><strong>¥{{ summary.totalTaxOnly }}</strong></template>
              </td>
            </tr>
          </tfoot>
        </table>
      </div>

      <div class="sum-foot">
        <div class="sum-stats">
          <span>逻辑票 <b>{{ summary.logicalCount }}</b> 张（含续页共 {{ items.length }} 页）</span>
          <span>价税合计 <b>¥{{ summary.totalTax }}</b></span>
          <span>不含税 <b>¥{{ summary.totalNoTax }}</b></span>
          <span>税额 <b>¥{{ summary.totalTaxOnly }}</b></span>
        </div>
        <div class="sum-acts">
          <span class="hint">可直接点击单元格修改，按 Enter 跳至下一行</span>
          <el-button type="primary" :loading="exporting" :disabled="!items.length" @click="exportExcel">
            <Download :size="15" />导出 Excel
          </el-button>
        </div>
      </div>
    </div>
  </el-dialog>
</template>

<style scoped>
.sum-modal { display: flex; flex-direction: column; gap: 12px; }
.col-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; padding: 8px 10px; border: 1px solid var(--si-hair); border-radius: 8px; background: var(--si-stage); font-size: 13px; }
.col-title { font-weight: 600; color: var(--si-ink-1); }
.col-opt { display: inline-flex; align-items: center; gap: 4px; cursor: pointer; }
.col-ops { margin-left: auto; display: inline-flex; gap: 8px; }
.col-ops button { border: 0; background: transparent; color: var(--si-brand); cursor: pointer; font-size: 12px; padding: 2px 4px; }
.tbl-scroll { max-height: 55vh; overflow: auto; border: 1px solid var(--si-hair); border-radius: 8px; }
.summary-tbl { width: 100%; border-collapse: collapse; font-size: 13px; font-variant-numeric: tabular-nums; }
.summary-tbl th, .summary-tbl td { padding: 6px 8px; border-bottom: 1px solid var(--si-hair); text-align: left; white-space: nowrap; }
.summary-tbl thead th { position: sticky; top: 0; background: var(--si-surface-1); z-index: 1; font-weight: 600; color: var(--si-ink-1); }
.summary-tbl tfoot td { position: sticky; bottom: 0; background: var(--si-stage); border-top: 1px solid var(--si-hair); }
.summary-tbl .num { text-align: right; font-family: var(--si-font-mono); }
.summary-tbl tr.detail td { color: var(--si-ink-3); }
.summary-tbl input { width: 100%; min-width: 88px; box-sizing: border-box; padding: 3px 6px; border: 1px solid transparent; border-radius: 4px; background: transparent; color: inherit; font: inherit; }
.summary-tbl input:hover { border-color: var(--si-hair); }
.summary-tbl input:focus { outline: none; border-color: var(--si-brand); background: var(--si-surface-1); }
.summary-tbl input.edited { background: var(--si-blue-tint); border-color: var(--si-brand-line); }
.sum-foot { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; }
.sum-stats { display: flex; flex-wrap: wrap; gap: 14px; font-size: 13px; color: var(--si-ink-2); }
.sum-stats b { color: var(--si-ink-1); font-family: var(--si-font-mono); }
.sum-acts { display: flex; align-items: center; gap: 12px; }
.hint { font-size: 12px; color: var(--si-ink-3); }
</style>
