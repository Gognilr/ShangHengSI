import { http } from './http'

export interface OrderEvidence {
  company: string; order_number: string | null; payment_status: string; paid_date: string | null
  source: string; flow_id?: string; declared_date?: string | null
}
export interface FolderRisk {
  id: string; risk_type: string; severity: string; status: 'open' | 'verified'; is_late: boolean
  created_at: string; cross_company: boolean; orders: OrderEvidence[]
  verified_at?: string | null; note?: string | null
  invoice?: { number?: string; code?: string; date?: string; total?: string | null } | null
}
export interface FolderSource {
  source_id: string; observed_at: string; received_at: string; is_baseline: boolean
  number_hint: string | null; parse_status: string; status: string; reason: string
}
export interface LedgerRow {
  file_index?: number
  source_id: string | null
  observed_at?: string
  is_baseline?: boolean
  number?: string | null
  number_hint?: string | null
  seller_name?: string | null
  kind?: string | null
  item_text?: string | null
  parse_status?: string | null
  issued_on?: string | null
  total?: string | null
  reimbursement: 'paid' | 'closed' | 'not_found' | 'unknown'
  reason: string | null
  orders?: number
  paid_date?: string | null
}
export interface LedgerDetailOrder {
  company: string
  order_number: string | null
  payment_status: string
  declared_date: string | null
  paid_date: string | null
}
export interface LedgerDetailRisk {
  id: string
  risk_type: string
  severity: string
  status: 'open' | 'verified'
  created_at: string
}
export interface LedgerDetail {
  source_id: string
  observed_at: string
  received_at: string
  is_baseline: boolean
  parse_status: string
  number: string | null
  number_hint: string | null
  kind: string | null
  seller_name: string | null
  item_text: string | null
  amount: string | null
  tax: string | null
  total: string | null
  issued_on: string | null
  reimbursement: LedgerRow['reimbursement']
  reason: string | null
  orders: LedgerDetailOrder[]
  risks: LedgerDetailRisk[]
  removable: boolean
  coverage: import('./invoiceSync').FolderCoverage
}
export interface QuickCheckResult {
  reimbursement: LedgerRow['reimbursement']
  number_hint: string | null
  reason: string | null
  covered_from: string | null
  covered_to: string | null
}
export interface LedgerPage {
  items: LedgerRow[]
  coverage: import('./invoiceSync').FolderCoverage
  more: boolean
  counts?: Record<LedgerRow['reimbursement'], number>
  parse_failed_count?: number
  total?: number
}
export interface PendingCount { count: number; first_event_id: string | null }
export const riskLabels: Record<string, string> = {
  local_duplicate: '本地重复收票', oa_paid: '历史已报销', oa_closed: '历史报销申请', cross_order: '跨报销单重复',
}
export const sourceReasons: Record<string, string> = {
  COVERAGE_INCOMPLETE: '历史覆盖不足', OBSERVATION_TIME_UNCERTAIN: '离线收票时间待核验',
  OA_CHRONOLOGY_UNKNOWN: 'OA 日期精度不足，无法确定收票先后', OA_EVIDENCE_CONFLICT: 'OA 证据不一致',
  PARSE_UNVERIFIED: '票面暂未识别', NO_REPEAT_IN_SYNCED_RANGE: '在已同步范围内暂未发现重复', RISK_FOUND: '有命中事件',
}
const base = '/invoice-folder'
export const PAGE_SIZE = 20
export const folderApi = {
  quickCheck: (file: File, extension: string, signal: AbortSignal) => {
    const form = new FormData()
    form.append('file', file, 'invoice.' + extension)
    return http.postForm<QuickCheckResult>(base + '/quick-check', form, signal)
  },
  ledger: (offset: number, range: string[] | null, reimbursement?: LedgerRow['reimbursement'], parseFailed?: boolean) =>
    http.get<LedgerPage>(base + '/ledger', {
      offset,
      limit: PAGE_SIZE,
      from: range?.[0],
      to: range?.[1],
      reimbursement,
      parse_failed: parseFailed ? 'true' : undefined,
    }),
  ledgerDetail: (sourceId: string) =>
    http.get<LedgerDetail>(base + '/ledger/' + encodeURIComponent(sourceId)),
  deleteSource: (sourceId: string) =>
    http.delete<{ deleted: boolean; source_id: string }>(base + '/ledger/' + encodeURIComponent(sourceId)),
  risks: (audit: boolean, status: 'open' | 'verified', offset: number) =>
    http.get<{ items: FolderRisk[] }>(base + (audit ? '/audit/risks' : '/risks'), { status, offset, limit: PAGE_SIZE + 1 }),
  sources: (exceptions: boolean, offset: number) =>
    http.get<{ items: FolderSource[] }>(base + '/sources', { parse_failed: exceptions ? 'true' : undefined, offset, limit: PAGE_SIZE + 1 }),
  pending: () => http.get<PendingCount>(base + '/pending'),
  detail: (id: string) => http.get<FolderRisk>(base + '/risks/' + encodeURIComponent(id)),
  verify: (id: string, note: string) => http.post<FolderRisk>(base + '/audit/risks/' + encodeURIComponent(id) + '/verify', { note }),
}
