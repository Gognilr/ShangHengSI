import { computed, shallowRef } from 'vue'
import { defineStore } from 'pinia'
import { assistantApi, type HistoryItem, type PendingItem, type Waiting } from '@/api/assistant'
import { folderApi } from '@/api/invoiceFolder'
import { useAuthStore } from '@/stores/auth'
import { formatDateTime } from '@/utils/time'

export const moduleNames: Record<keyof Waiting, string> = {
  workbench: '对话', review: '文件审核', bid: '标书初审', meeting: '会议纪要', translate: '翻译',
}
export const reasonNames: Record<PendingItem['queue_reason'], string> = {
  parse_failed: '文件读取失败', blocked: '发送前复检拦截', bid_extract: '条款提取待确认',
  bid_model: '模型补查待确认', awaiting_confirm: '待确认',
}

const modules = Object.keys(moduleNames) as (keyof Waiting)[]
const isCount = (n: number) => Number.isSafeInteger(n) && n >= 0
export function isPendingItem(row: HistoryItem): row is PendingItem {
  return !!row.queue_module && modules.includes(row.queue_module)
    && (row.queue === 'waiting' || row.queue === 'exception')
    && !!row.queue_reason && Object.hasOwn(reasonNames, row.queue_reason)
}
async function readTasks() {
  const data = await assistantApi.pending()
  const counts = modules.flatMap(key => [data.waiting[key], data.exceptions[key]])
  // 旧接口、缺项、汇总与首屏不一致均不是“没有待办”。不按主状态在浏览器重算归属。
  if (data.queue !== 'pending' || !counts.every(isCount) || data.total !== counts.reduce((a, b) => a + b, 0)
    || !Array.isArray(data.items) || data.items.length !== Math.min(5, data.total)
    || !data.items.every(isPendingItem)) throw new Error('待办摘要不完整')
  return data
}

async function readInvoices() {
  const data = await folderApi.pending()
  if (!isCount(data.count) || (data.count > 0 && !data.first_event_id)) throw new Error('发票待办摘要不完整')
  return data
}

// 两个来源独立完成、失败和重试。身份变更、业务处理完成后，旧请求不能覆盖新回执。
function source<T>(load: () => Promise<T>) {
  type Receipt = { data: T | null; state: 'loading' | 'ready' | 'failed'; updatedAt: string }
  const empty = (): Receipt => ({ data: null, state: 'loading', updatedAt: '' })
  const receipt = shallowRef<Receipt>(empty())
  let version = 0, running = false
  function clear(keep = false) {
    ++version
    running = false
    receipt.value = keep ? { ...receipt.value, state: 'loading' } : empty()
  }
  async function read() {
    if (running) return
    const current = ++version
    running = true
    receipt.value = { ...receipt.value, state: 'loading' }
    try {
      const data = await load()
      if (current === version) receipt.value = { data, state: 'ready', updatedAt: formatDateTime(new Date()) }
    } catch {
      if (current === version) receipt.value = { ...receipt.value, state: 'failed' }
    } finally { if (current === version) running = false }
  }
  return { receipt, read, clear }
}

export const usePendingStore = defineStore('pending', () => {
  const auth = useAuthStore()
  const tasks = source(readTasks), invoices = source(readInvoices)
  const canInvoice = computed(() => auth.can('use.invoice_folder', 'content.invoice_audit_view', 'content.invoice_audit'))
  const scope = computed(() => auth.user && JSON.stringify([auth.user.id, [...auth.user.permissions].sort()]))
  let scheduled: number | undefined
  function clear() {
    clearTimeout(scheduled)
    tasks.clear()
    invoices.clear()
  }
  function retryTasks() { if (auth.user) void tasks.read() }
  function retryInvoices() { if (canInvoice.value) void invoices.read() }
  // 同一轮聚焦、可见、路由变化合并；处理完成时立即使旧读失效。周期仍由外壳统一持有。
  function refresh(changed = false) {
    if (!auth.user) return
    if (changed) {
      tasks.clear(true)
      invoices.clear(true)
    }
    clearTimeout(scheduled)
    scheduled = window.setTimeout(() => {
      if (!auth.user) return
      void tasks.read()
      if (canInvoice.value) void invoices.read()
    }, 60)
  }
  return { tasks: tasks.receipt, invoices: invoices.receipt, scope, canInvoice, clear, refresh, retryTasks, retryInvoices }
})
