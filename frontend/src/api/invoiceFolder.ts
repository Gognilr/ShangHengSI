import { http } from './http'
import type { OaAttachmentPreviewMember } from './invoiceSync'

export interface OrderEvidence {
  order_id?: string
  company: string; order_number: string | null; payment_status: string; paid_date: string | null
  source: string; flow_id?: string; declared_date?: string | null; preview_available?: boolean
}
export interface RiskLocalSource {
  source_id: string
  observed_at: string
  is_baseline: boolean
  preview_available: boolean
  owner_name?: string | null
}
export interface InvoicePreviewInfo {
  source: 'local' | 'oa'
  kind: 'image' | 'pdf' | 'archive'
  file_name: string | null
  page_count: number
  members: OaAttachmentPreviewMember[]
}
export interface FolderRisk {
  id: string; risk_type: string; severity: string; status: 'open' | 'verified'; is_late: boolean
  created_at: string; cross_company: boolean; orders: OrderEvidence[]
  local_sources?: RiskLocalSource[]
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
  preview_available?: boolean
  preview_source?: 'local' | 'oa' | null
  coverage: import('./invoiceSync').FolderCoverage
}
export interface QuickCheckOrder {
  company: string
  flow_name?: string | null
  order_number: string | null
  order_number_masked: boolean
  declared_date?: string | null
  payment_status: 'paid' | 'unconfirmed'
  paid_date?: string | null
}
export interface QuickCheckResult {
  reimbursement: LedgerRow['reimbursement']
  number_hint: string | null
  reason: string | null
  covered_from: string | null
  covered_to: string | null
  issued_on?: string | null
  seller_name?: string | null
  total?: string | null
  orders?: QuickCheckOrder[]
  orders_total?: number
}
export interface QuickCheckItem extends QuickCheckResult {
  id: string
  kind: 'invoice' | 'issue'
  file_index: number
  file_name: string
  member_name: string | null
  page: number | null
}
interface QuickCheckTicket {
  id: string
  file_count: number
}
export interface QuickCheckBatch extends QuickCheckTicket {
  state: 'queued' | 'running' | 'completed' | 'partial' | 'failed'
  processed_files: number
  checked_count: number
  pending_count: number
  items: QuickCheckItem[]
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
const quickBatches = base + '/quick-check/batches'
export const PAGE_SIZE = 20
export const folderApi = {
  quickCheck: (file: File, extension: string, signal: AbortSignal, details = false) => {
    const form = new FormData()
    form.append('file', file, 'invoice.' + extension)
    return http.postForm<QuickCheckResult>(base + '/quick-check' + (details ? '?details=true' : ''), form, signal)
  },
  createQuickBatch: (files: { file: File; extension: string }[], signal: AbortSignal) => {
    const form = new FormData()
    // 真实文件名只在当前页面显示。索引与提交次序一一对应，不上传清单或本地路径。
    files.forEach(({ file, extension }, i) => form.append('files', file, 'invoice-' + (i + 1) + '.' + extension))
    return http.postForm<QuickCheckTicket>(quickBatches, form, signal)
  },
  quickBatch: (id: string, signal: AbortSignal) =>
    http.get<QuickCheckBatch>(quickBatches + '/' + encodeURIComponent(id), undefined, { signal }),
  clearQuickBatch: (id: string) =>
    http.delete<void>(quickBatches + '/' + encodeURIComponent(id), { keepalive: true, silent401: true }),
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
  ledgerPreviewInfo: (sourceId: string) =>
    http.get<InvoicePreviewInfo>(base + '/ledger/' + encodeURIComponent(sourceId) + '/preview-info'),
  ledgerPreviewPage: (sourceId: string, page = 1, member?: number) => {
    const qs = new URLSearchParams({ page: String(page) })
    if (member !== undefined) qs.set('member', String(member))
    return http.getBlob(base + '/ledger/' + encodeURIComponent(sourceId) + '/preview-page?' + qs.toString())
  },
  risks: (audit: boolean, status: 'open' | 'verified', offset: number) =>
    http.get<{ items: FolderRisk[] }>(base + (audit ? '/audit/risks' : '/risks'), { status, offset, limit: PAGE_SIZE + 1 }),
  sources: (exceptions: boolean, offset: number) =>
    http.get<{ items: FolderSource[] }>(base + '/sources', { parse_failed: exceptions ? 'true' : undefined, offset, limit: PAGE_SIZE + 1 }),
  pending: () => http.get<PendingCount>(base + '/pending'),
  detail: (id: string) => http.get<FolderRisk>(base + '/risks/' + encodeURIComponent(id)),
  riskPreviewInfo: (eventId: string, target: 'order' | 'local', targetId: string) =>
    http.get<InvoicePreviewInfo>(base + '/risks/' + encodeURIComponent(eventId) + '/preview-info', {
      target,
      target_id: targetId,
    }),
  riskPreviewPage: (eventId: string, target: 'order' | 'local', targetId: string, page = 1, member?: number) => {
    const qs = new URLSearchParams({ target, target_id: targetId, page: String(page) })
    if (member !== undefined) qs.set('member', String(member))
    return http.getBlob(base + '/risks/' + encodeURIComponent(eventId) + '/preview-page?' + qs.toString())
  },
  verify: (id: string, note: string) => http.post<FolderRisk>(base + '/audit/risks/' + encodeURIComponent(id) + '/verify', { note }),
  unverify: (id: string) => http.post<FolderRisk>(base + '/audit/risks/' + encodeURIComponent(id) + '/unverify', {}),
}
