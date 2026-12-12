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
export interface SyncTemplate extends Coverage {
  template_id: string
  company: string
  enabled: boolean
  paused: boolean
  history_start: string | null
  next_retry_at: string | null
  ocr_start_hour: number | null
  ocr_end_hour: number | null
}
export interface SyncView { live_allowed: boolean; revision: string; blocked_reason: string | null; templates: SyncTemplate[] }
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
