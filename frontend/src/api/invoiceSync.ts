import { http } from './http'

/** These are server-reported intervals, never inferred from a requested date or an OA diagnosis. */
export interface Coverage {
  covered_from: string | null
  covered_to: string | null
  last_success_at: string | null
  failure_count: number
}
export interface CompanyCoverageItem {
  company: string
  covered_from: string | null
  covered_to: string | null
  complete: boolean
  failure_count: number
  unresolved_attachments: number
  flow_count: number
  archived_count: number
  gap_between_flows: boolean
  last_success_at: string | null
}
export interface FolderCoverage extends Coverage {
  live_allowed: boolean
  ready: boolean
  company_count?: number
  companies?: CompanyCoverageItem[]
}
export type SyncMode = 'history' | 'incremental' | 'paid' | 'unpaid' | 'archive' | 'tracking' | 'drain' | 'backfill'
export type SyncIssueReason = 'authorization' | 'ocr' | 'mapping' | 'network' | 'download' | 'parse' | 'retry' | 'review'
interface WindowRange { start: string; end: string }
interface WindowReceipt extends WindowRange { returned: number; at: string; review: boolean }
interface WindowSlice extends WindowRange { processed: number; total: number }
export interface SyncTemplate extends Coverage {
  history_locked: boolean
  history_receipt: WindowReceipt | null
  incremental_receipt: WindowReceipt | null
  history_slice: WindowSlice | null
  incremental_slice: WindowSlice | null
  monitored?: boolean
  last_archive_at?: string | null
  last_backfill_at?: string | null
  archive_progress?: {
    next_page: number | null
    read: number
    added: number
    active?: number
    first_pending?: number
    history_total?: number
    history_pending?: number
    retry_at?: string | null
    waiting: number
    attachments: number
    retry: number
  }
  last_tracking_at?: string | null
  last_incremental_at: string | null
  gap_from: string | null
  discovered_to: string | null
  order_count: number
  invoice_count: number
  unresolved_attachments: number
  tasks: { mode: SyncMode; status: 'running' | 'queued' | 'stale' }[]
  issues: { mode: SyncMode; reason: SyncIssueReason; attempts?: number }[]
  template_id: string
  connection_id?: string
  connection_name?: string
  template_code?: string
  company: string
  flow_name?: string
  enabled: boolean
  paused: boolean
  history_start: string | null
  history_end: string | null
  archived?: boolean
  next_retry_at: string | null
  ocr_start_hour: number | null
  ocr_end_hour: number | null
}
export interface SyncView {
  today: string
  live_allowed: boolean
  revision: string
  blocked_reason: string | null
  templates: SyncTemplate[]
  companies?: CompanyCoverageItem[]
}
export interface SyncPolicy {
  revision?: string
  history_start?: string
  history_end?: string | null
  paused?: boolean
  ocr_start_hour?: number | null
  ocr_end_hour?: number | null
}
export interface OaAttachmentIssue {
  attachment_id: string
  order_id: string
  order_number: string | null
  declared_date: string | null
  payment_status: string
  file_name: string | null
  parse_status: string
  reason_code: string
  recognized_count: number
  failed_count?: number
  preview_kind?: 'image' | 'pdf' | 'archive' | null
}
export interface OaAttachmentPreviewMember {
  index: number
  name: string
  ext: string
  size: number
  preview_kind: 'image' | 'pdf' | null
  page_count: number
}
export interface OaAttachmentPreviewInfo {
  kind: 'image' | 'pdf' | 'archive'
  file_name: string
  page_count: number
  members: OaAttachmentPreviewMember[]
}
export interface OaAttachmentPage {
  total: number
  items: OaAttachmentIssue[]
}
export interface OaAttachmentActionResult {
  item: OaAttachmentIssue
  gap_cleared: boolean
  sync: SyncView
  added?: number
}
export interface ManualInvoiceEntryInput {
  kind: 'digital' | 'traditional' | 'fiscal' | 'other'
  number: string
  code?: string
  issue_date?: string | null
  total?: string | null
}
const admin = '/admin/invoice-oa/sync'
export const invoiceSync = {
  status: () => http.get<SyncView>(admin),
  switchSync: (enabled: boolean, revision: string) => http.put<SyncView>(admin + '/switch', { enabled, revision, confirmed: true }),
  update: (templateId: string, changes: SyncPolicy) => http.put<SyncView>(admin + '/' + encodeURIComponent(templateId), changes),
  retry: (templateId: string) => http.post<SyncView>(admin + '/' + encodeURIComponent(templateId) + '/retry'),
  attachments: (templateId: string, status: 'open' | 'resolved' = 'open', offset = 0, limit = 50) =>
    http.get<OaAttachmentPage>(admin + '/' + encodeURIComponent(templateId) + '/attachments', { status, offset, limit }),
  reparseAttachment: (attachmentId: string) =>
    http.post<OaAttachmentActionResult>(admin + '/attachments/' + encodeURIComponent(attachmentId) + '/reparse'),
  previewAttachmentInfo: (attachmentId: string) =>
    http.get<OaAttachmentPreviewInfo>(admin + '/attachments/' + encodeURIComponent(attachmentId) + '/preview-info'),
  previewAttachmentPage: (attachmentId: string, page = 1, member?: number) => {
    const qs = new URLSearchParams({ page: String(page) })
    if (member !== undefined) qs.set('member', String(member))
    return http.getBlob(admin + '/attachments/' + encodeURIComponent(attachmentId) + '/preview-page?' + qs.toString())
  },
  ignoreAttachment: (attachmentId: string, reason: 'non_invoice' | 'verified_manually' | 'unreadable' = 'non_invoice') =>
    http.post<OaAttachmentActionResult>(admin + '/attachments/' + encodeURIComponent(attachmentId) + '/ignore', { reason }),
  unignoreAttachment: (attachmentId: string) =>
    http.post<OaAttachmentActionResult>(admin + '/attachments/' + encodeURIComponent(attachmentId) + '/unignore'),
  manualRecordAttachment: (attachmentId: string, entries: ManualInvoiceEntryInput[], markResolved = true) =>
    http.post<OaAttachmentActionResult>(admin + '/attachments/' + encodeURIComponent(attachmentId) + '/manual-entries', {
      entries,
      mark_resolved: markResolved,
    }),
  coverage: () => http.get<FolderCoverage>('/invoice-folder/coverage'),
}
