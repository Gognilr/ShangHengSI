import { http } from './http'

/** These are server-reported intervals, never inferred from a requested date or an OA diagnosis. */
export interface Coverage {
  covered_from: string | null
  covered_to: string | null
  last_success_at: string | null
  failure_count: number
}
export interface FolderCoverage extends Coverage {
  live_allowed: boolean
  ready: boolean
}
type SyncMode = 'history' | 'incremental' | 'paid' | 'unpaid'
interface WindowRange { start: string; end: string }
interface WindowReceipt extends WindowRange { returned: number; at: string; review: boolean }
interface WindowSlice extends WindowRange { processed: number; total: number }
export interface SyncTemplate extends Coverage {
  history_locked: boolean
  history_receipt: WindowReceipt | null
  incremental_receipt: WindowReceipt | null
  history_slice: WindowSlice | null
  incremental_slice: WindowSlice | null
  last_incremental_at: string | null
  gap_from: string | null
  discovered_to: string | null
  order_count: number
  invoice_count: number
  unresolved_attachments: number
  tasks: { mode: SyncMode; status: 'running' | 'queued' | 'stale' }[]
  issues: { mode: SyncMode; reason: 'authorization' | 'ocr' | 'mapping' | 'retry' }[]
  template_id: string
  company: string
  enabled: boolean
  paused: boolean
  history_start: string | null
  next_retry_at: string | null
  ocr_start_hour: number | null
  ocr_end_hour: number | null
}
export interface SyncView { today: string; live_allowed: boolean; revision: string; blocked_reason: string | null; templates: SyncTemplate[] }
export interface SyncPolicy {
  revision?: string
  history_start?: string
  paused?: boolean
  ocr_start_hour?: number | null
  ocr_end_hour?: number | null
}
const admin = '/admin/invoice-oa/sync'
export const invoiceSync = {
  status: () => http.get<SyncView>(admin),
  switchSync: (enabled: boolean, revision: string) => http.put<SyncView>(admin + '/switch', { enabled, revision, confirmed: true }),
  update: (templateId: string, changes: SyncPolicy) => http.put<SyncView>(admin + '/' + encodeURIComponent(templateId), changes),
  coverage: () => http.get<FolderCoverage>('/invoice-folder/coverage'),
}
