import type { QuickCheckItem, QuickCheckOrder } from '@/api/invoiceFolder'
import { QUICK_CHECK_LABELS, QUICK_CHECK_REASONS } from '@/utils/labels'
import { formatDate } from '@/utils/time'

const failures = new Set([
  'unsupported_format', 'archive_invalid', 'limit', 'parse', 'timeout', 'internal',
  'empty', 'file_size', 'archive_size', 'interrupted',
])

export function quickStatus(item: QuickCheckItem): keyof typeof QUICK_CHECK_LABELS {
  if (item.kind === 'issue' && failures.has(item.reason ?? '')) return 'failed'
  if (item.kind !== 'invoice' || item.reason) return 'unknown'
  if (item.reimbursement === 'paid' || item.reimbursement === 'closed') return item.reimbursement
  // 不能以页面此刻的覆盖范围替代服务器核验这张票时的快照。
  const { issued_on: date, covered_from: from, covered_to: to } = item
  if (item.reimbursement === 'not_found' && !item.orders?.length && !item.orders_total && date && from && to &&
    date === formatDate(date) && from === formatDate(from) && to === formatDate(to) && from <= date && date <= to) {
    return 'not_found'
  }
  return 'unknown'
}

export function quickReason(item: QuickCheckItem) {
  const code = item.reason
  return code && Object.hasOwn(QUICK_CHECK_REASONS, code)
    ? QUICK_CHECK_REASONS[code] : '请核对发票原件和 OA 记录。'
}

/** 二次收窄：即使读取到旧权限下的响应，也不让未授权字段进入组件或复制入口。 */
export function visibleOrders(item: QuickCheckItem, audit: boolean): QuickCheckOrder[] {
  const status = quickStatus(item)
  if ((status !== 'paid' && status !== 'closed') || !Array.isArray(item.orders)) return []
  return item.orders.map(order => {
    if (audit && order.order_number_masked === false) return order
    const masked = order.order_number_masked === true && /^••••.{0,4}$/u.test(order.order_number ?? '')
    return {
      company: '', order_number: masked ? order.order_number : null,
      order_number_masked: masked || !!order.order_number,
      payment_status: order.payment_status,
    }
  })
}
