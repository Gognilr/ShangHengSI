/** 管理接口（SPEC 19.7）：设置页各标签页的函数按页面分段追加，互不改动。 */
import { http } from './http'
import type { AccountAssignment } from './auth'
import type { Perm } from '@/utils/permissions'

export interface LawsyncSettings {
  enabled: boolean; interval: 'monthly' | 'weekly'; last_run_at: string | null
  last_status: { ok: boolean; at: string; reason?: string; unchanged?: boolean } | null
  progress?: { total: number; matched: number; failed: number }
  running: boolean; queue_state?: 'queued' | 'running'
}
export const lawsyncApi = {
  get: () => http.get<LawsyncSettings>('/admin/settings/lawsync'),
  save: (enabled: boolean, interval: string) => http.put<LawsyncSettings>('/admin/settings/lawsync', { enabled, interval }),
  run: () => http.post<{ queued: boolean }>('/admin/lawsync/run'),
}

// ---- 账号（设置 - 账号） ----
export type UserStatus = 'active' | 'disabled'

export interface DirectoryEntry { id: string; name: string; enabled: boolean; user_count: number }
export interface AccountCompany extends DirectoryEntry { departments: DirectoryEntry[] }
export type AssignmentChoice = Pick<AccountAssignment, 'company_id' | 'department_id'>

const org = '/admin/organization'
export const accountDirectoryApi = {
  list: () => http.get<AccountCompany[]>(org),
  addCompany: (name: string) => http.post<DirectoryEntry>(`${org}/companies`, { name }),
  addDepartment: (id: string, name: string) => http.post<DirectoryEntry>(`${org}/companies/${id}/departments`, { name }),
  edit: (kind: 'companies' | 'departments', id: string, body: { name: string } | { enabled: boolean }) =>
    http.patch<DirectoryEntry>(`${org}/${kind}/${id}`, body),
  remove: (kind: 'companies' | 'departments', id: string) =>
    http.delete<void>(`${org}/${kind}/${id}`),
}

export interface ActiveClient {
  session_id: string
  kind: 'web' | 'windows'
  device_name: string | null
  client_version: string | null
  ip: string | null
  last_heartbeat_at: string
}

export interface AccountRecoverySummary {
  id: string
  user_id: string
  status: 'pending_approval' | 'ready' | 'completed' | 'rejected' | 'cancelled' | 'expired' | 'frozen_no_channel'
  initiator_id: string | null
  approver_id: string | null
  reason: string | null
  created_at: string
  approved_at: string | null
  expires_at: string
  completed_at: string | null
  account_frozen?: boolean
  message?: string | null
}

export interface AccountRecoveryState {
  has_recovery_codes: boolean
  active_recovery: AccountRecoverySummary | null
}

export interface UserRow {
  organization: AccountAssignment | null
  id: string
  username: string
  display_name: string
  role_ids: number[]
  status: UserStatus
  must_change_password: boolean
  last_login_at: string | null
  last_login_ip: string | null
  /** 近 2 分钟在线活跃会话数 */
  online: number
  is_online: boolean
  last_active_at: string | null
  active_clients: ActiveClient[]
  has_recovery_codes?: boolean
  active_recovery?: AccountRecoverySummary | null
  created_at: string
}

export interface UserCreateBody {
  organization: AssignmentChoice
  username: string
  display_name: string
  password: string
  role_ids: number[]
}

export interface UserPatchBody {
  organization?: AssignmentChoice & { previous_department_id: string | null }
  display_name?: string
  role_ids?: number[]
  status?: UserStatus
}

export const adminUsersApi = {
  list: () => http.get<{ items: UserRow[] }>('/admin/users'),
  create: (body: UserCreateBody) => http.post<UserRow>('/admin/users', body),
  update: (id: string, body: UserPatchBody) => http.patch<UserRow>(`/admin/users/${id}`, body),
  resetPassword: (id: string, newPassword: string) =>
    http.post<void>(`/admin/users/${id}/reset-password`, { new_password: newPassword }),
  getRecovery: (id: string) => http.get<AccountRecoveryState>(`/admin/users/${id}/recovery`),
  initiateRecovery: (id: string, reason?: string) =>
    http.post<AccountRecoverySummary>(`/admin/users/${id}/recovery`, reason ? { reason } : {}),
  approveRecovery: (id: string, recoveryId: string) =>
    http.post<AccountRecoverySummary>(`/admin/users/${id}/recovery/${recoveryId}/approve`),
  rejectRecovery: (id: string, recoveryId: string) =>
    http.post<AccountRecoverySummary>(`/admin/users/${id}/recovery/${recoveryId}/reject`),
  forceLogout: (id: string) => http.post<void>(`/admin/users/${id}/logout`),
  kickSession: (userId: string, sessionId: string) =>
    http.delete<void>(`/admin/users/${userId}/sessions/${sessionId}`),
}

// ---- 角色（设置 - 角色，V31-U5F-07） ----
export interface PermissionDef { code: Perm; name: string; group: string }
export interface RoleRow { id: number; name: string; builtin: 'user' | 'biz_admin' | 'sys_admin' | null; permissions: Perm[]; users: number }
export interface RoleBody { name: string; permissions: Perm[] }
export const adminRolesApi = {
  list: () => http.get<{ items: RoleRow[]; permissions: PermissionDef[] }>('/admin/roles'),
  create: (body: RoleBody) => http.post<RoleRow>('/admin/roles', body),
  update: (id: number, body: RoleBody) => http.put<RoleRow>(`/admin/roles/${id}`, body),
  delete: (id: number) => http.delete<void>(`/admin/roles/${id}`),
}

// ---- 模型（设置 - 模型） ----
// cost 为已收录价格的调用费用之和；unpriced 为未收录价格、只统计 token 的调用次数（V351Q-21）
export interface ModelUsage { calls: number; tokens_in: number; tokens_out: number; tokens_cached: number; cost: string; unpriced: number }
// 内置价格表匹配到的单价（元 / 百万 token，只读）；max_input / max_output 为分档上限（含）
export interface ModelPriceTier { input: string; cached: string; output: string; output_thinking: string | null; max_input: number | null; max_output: number | null }
export interface ModelPrice {
  vendor: string; version: string; effective: string; source: string; note: string | null
  tiers: ModelPriceTier[]; offpeak: ModelPriceTier[] | null; peak_hours: string[] | null; balance: boolean
}
// 余额对账（DeepSeek、Kimi）：verdict 为 pending / ok / drift / unpriced，查询失败时 error 为原因
export interface ModelBalanceWindow { verdict: 'ok' | 'drift'; spent: string; cost: string; diff: string | null; base_at: string }
export interface ModelBalance {
  balance: string | null; checked_at: string | null; base_at: string | null; spent: string | null; cost: string | null; diff: string | null
  verdict: 'pending' | 'ok' | 'drift' | 'unpriced' | null; error: string | null; prev: ModelBalanceWindow | null
}
export interface ModelTestResult { ok: boolean; model?: string; duration_ms?: number; message?: string }
export interface ModelTests { connection: ModelTestResult; structured: ModelTestResult }
export interface ModelBody {
  display_name: string; description: string | null; base_url: string; model_name: string
  temperature: number | string; max_tokens: number; timeout_s: number; json_mode: boolean
  extra_params: Record<string, unknown>; chunk_chars: number
  monthly_call_cap: number; for_review: boolean; for_assist: boolean; sort_order: number; api_key?: string
}
export interface ModelRow extends Omit<ModelBody, 'api_key'> {
  id: number; enabled: boolean; structured_ok: boolean; structured_tested_at: string | null
  created_at: string; updated_at: string; api_key_last4: string; used: boolean
  is_default_review: boolean; is_default_assist: boolean; usage: ModelUsage; tests?: ModelTests | null
  price: ModelPrice | null; balance: ModelBalance | null
}
export interface ModelList { items: ModelRow[]; user_daily_cap: number; usage: ModelUsage }
// 出口地图与仪表行（V36-F-02）：本月按模型、上海自然日的计数与金额，不含任务名、用户名或内容
export interface OverviewDay { day: number; calls: number; failed: number; blocked: number }
export interface OverviewModel { id: number; calls: number; failed: number; blocked: number; median_ms: number | null; cost: string; unpriced: number; purposes: Record<string, number>; daily: OverviewDay[] }
export interface ModelOverview {
  month: string; today: number; days: number; user_daily_cap: number
  total: { calls: number; failed: number; blocked: number; unpriced: number; cost: string }
  models: OverviewModel[]; local: { id: 'ner' | 'embedding' | 'asr' | 'mt'; status: 'enabled' | 'disabled' | 'unavailable' }[]
}
export const adminModelApi = {
  list: () => http.get<ModelList>('/admin/models'),
  overview: () => http.get<ModelOverview>('/admin/models/overview'),
  create: (body: ModelBody) => http.post<ModelRow>('/admin/models', body),
  update: (id: number, body: ModelBody) => http.put<ModelRow>(`/admin/models/${id}`, body),
  test: (id: number) => http.post<{ tests: ModelTests; structured_ok: boolean; message: string | null }>(`/admin/models/${id}/test`),
  setDefault: (id: number, purpose: 'review' | 'assist') => http.post<ModelRow>(`/admin/models/${id}/default`, { purpose }),
  setEnabled: (id: number, enabled: boolean) => http.post<ModelRow>(`/admin/models/${id}/enabled`, { enabled }),
  delete: (id: number) => http.delete<void>(`/admin/models/${id}`),
  dailyCap: (value: number) => http.put<{ value: number }>('/admin/settings/user-daily-cap', { value }),
}

// ---- 审核要求（设置 - 审核要求） ----
export interface CompanyReqRow {
  id: string
  code: string
  text: string
  doc_types: string[]
  stances: string[]
  sources: string[]
  enabled: boolean
  sort: number
  created_at: string
  updated_at: string
}

export type CompanyReqBody = Pick<CompanyReqRow, 'text' | 'doc_types' | 'stances' | 'sources' | 'enabled' | 'sort'>

export interface RequirementVersionRow {
  version: number
  created_by_name: string | null
  created_at: string
  snapshot: {
    requirements: { code: string; text: string; doc_types: string[]; stances: string[]; sources?: string[]; sort: number }[]
    company_profile: string
  }
}

export const adminRequirementsApi = {
  list: () => http.get<{ items: CompanyReqRow[]; version: number | null; combo_counts: { doc_type: string; stance: string; source: string; count: number }[] }>('/admin/company-requirements'),
  create: (body: CompanyReqBody) => http.post<CompanyReqRow>('/admin/company-requirements', body),
  update: (id: string, body: CompanyReqBody) => http.put<CompanyReqRow>(`/admin/company-requirements/${id}`, body),
  remove: (id: string) => http.delete<void>(`/admin/company-requirements/${id}`),
  getProfile: () => http.get<{ text: string; version: number | null }>('/admin/company-profile'),
  saveProfile: (text: string) => http.put<{ text: string; version: number | null }>('/admin/company-profile', { text }),
  versions: () => http.get<{ items: RequirementVersionRow[] }>('/admin/requirement-versions'),
}

// ---- 脱敏（设置 - 脱敏） ----
export interface TermRow {
  alias_of: string | null
  id: string
  kind: 'learned' | 'custom'
  term: string
  category: string
  is_our_party: boolean
  enabled: boolean
  hit_count: number
  last_hit_at: string | null
  created_by_name: string | null
  created_at: string
}

export interface TermPage {
  items: TermRow[]
  total: number
  page: number
  page_size: number
}

export interface RedactionSettings { mask_quantity: boolean; date_shift: boolean }
export interface KeepTerm {
  term_hash: string; term: string; users: number; status: '待审批' | '已认可'; scope: string
  hit_count: number; last_hit_at: string | null
}
export interface RedactionStats {
  tasks: number; zero_ops_ratio: number; avg_ops: number; median_seconds: number; avg_uncertain: number
  kept_ratio: number; memory_ratio: number; unable_ratio: number
  unable_by_reason: { redacted: number; absent: number; other: number }
  redacted_top_requirements: { req_id: string; count: number }[]
}
export const adminApi = {
  keepTerms: ({ q = '', page = 1 }: { q?: string; page?: number } = {}) => http.get<{ items: KeepTerm[]; total: number; page: number; page_size: number }>('/admin/keep-terms', { q, page }),
  approveKeepTerm: (hash: string) => http.post<{ approved: boolean; status: string; scope: string }>(`/admin/keep-terms/${hash}/approve`),
  revokeKeepTerm: (hash: string) => http.post<{ approved: boolean; status: string }>(`/admin/keep-terms/${hash}/revoke`),
  removeKeepTerm: (hash: string) => http.delete<void>(`/admin/keep-terms/${hash}`),
  redactionStats: (days: number) => http.get<RedactionStats>('/admin/redaction/stats', { days }),
  reviewSettings: () => http.get<{ send_ratios: boolean }>('/admin/settings/review'),
  saveReviewSettings: (body: { send_ratios: boolean }) => http.put<{ send_ratios: boolean }>('/admin/settings/review', body),
}

export const adminRedactionApi = {
  ourParties: () => http.get<{ items: TermRow[] }>('/admin/our-parties'),
  addOurParty: (name: string) => http.post<TermRow>('/admin/our-parties', { name }),
  removeOurParty: (id: string) => http.delete<void>(`/admin/our-parties/${id}`),
  getSetting: () => http.get<RedactionSettings>('/admin/settings/redaction'),
  saveSetting: (maskQuantity: boolean, extra: Partial<Omit<RedactionSettings, 'mask_quantity'>> = {}) =>
    http.put<RedactionSettings>('/admin/settings/redaction', { mask_quantity: maskQuantity, ...extra }),
  terms: (kind: 'learned' | 'custom', q: string, page: number) =>
    http.get<TermPage>('/admin/terms', { kind, q: q || undefined, page }),
  addTerm: (term: string) => http.post<TermRow>('/admin/terms', { term }),
  setTermEnabled: (id: string, enabled: boolean) => http.patch<TermRow>(`/admin/terms/${id}`, { enabled }),
  removeTerm: (id: string) => http.delete<void>(`/admin/terms/${id}`),
}

// ---- 数据（设置 - 数据） ----
export interface BackupSettings {
  time: string
  keep: number
  dir: string
}

export interface BackupRow {
  id: number
  trigger: 'schedule' | 'manual'
  status: 'running' | 'success' | 'failed'
  file_name: string | null
  size_bytes: number | null
  sha256: string | null
  error_message: string | null
  started_at: string
  finished_at: string | null
}

export interface BackupRecords {
  dir: string
  free_bytes: number | null
  free_measured_at: string | null
  latest: BackupRow | null
  items: BackupRow[]
}

export interface OutboundRow {
  id: number
  correlation_id: string
  created_at: string
  user_id: string | null
  user_name: string | null
  task_title: string | null
  purpose: 'review' | 'chat' | 'test' | 'assist' | 'bid'
  model_name: string
  chars: number
  status: 'sent' | 'blocked' | 'error'
  tokens_in: number
  tokens_out: number
  duration_ms: number | null
  cost: string | null
  error_code: string | null
}

export interface OutboundDetail extends OutboundRow {
  block_reason: string | null
  error_summary: string | null
  body_status: 'encrypted_retained' | 'cleared' | 'not_stored'
  body_notice: string | null
}

export interface OutboundQuery {
  purpose?: 'review' | 'chat' | 'test' | 'assist' | 'bid'
  user_id?: string
  from?: string
  to?: string
  status?: string
  page?: number
}

export interface AuditRow {
  id: number
  created_at: string
  user_name: string | null
  action: string
  target_type: string | null
  target_id: string | null
  detail: Record<string, unknown>
  ip: string | null
}

export interface AuditQuery {
  user_id?: string
  action?: string
  from?: string
  to?: string
  page?: number
}

export interface SystemStatus {
  local_models: { id: string; purpose: string; version: string; verification: string; status: 'enabled' | 'disabled' | 'unavailable' }[]
  assistant_sessions: number
  version: string
  queued_jobs: number
  data_free_bytes: number | null
  files_bytes: number | null
  db_bytes: number | null
  backup_dir_bytes: number | null
  latest_backup_bytes: number | null
  backup_free_bytes: number | null
  backup_stats_at: string | null
  estimated_days: number | null
  estimate_reason: 'insufficient_history' | 'no_growth' | 'unavailable' | null
  storage_measured_at: string
}

export interface RetentionForecast { start: string; counts: number[]; total: number }

export interface RetentionSettings {
  temp_idle_hours: number
  original_days: number
  result_days: number
  outbound_days: number
  audit_days: number
  unfinished_days: number
}

export const adminDataApi = {
  getBackupSettings: () => http.get<BackupSettings>('/admin/settings/backup'),
  saveBackupSettings: (time: string, keep: number) => http.put<BackupSettings>('/admin/settings/backup', { time, keep }),
  runBackup: () => http.post<{ queued: boolean }>('/admin/backup/run'),
  backupRecords: () => http.get<BackupRecords>('/admin/backup/records'),
  getRetention: () => http.get<RetentionSettings>('/admin/settings/retention'),
  retentionForecast: () => http.get<RetentionForecast>('/admin/retention/forecast'),
  saveRetention: (values: RetentionSettings) => http.put<RetentionSettings>('/admin/settings/retention', values),
  outboundLogs: (q: OutboundQuery) =>
    http.get<{ items: OutboundRow[]; total: number; page: number; page_size: number }>('/admin/outbound-logs', { ...q }),
  outboundLog: (id: number) => http.get<OutboundDetail>(`/admin/outbound-logs/${id}`),
  systemStatus: () => http.get<SystemStatus>('/admin/system/status'),
  auditLogs: (q: AuditQuery) => http.get<{ items: AuditRow[]; total: number; page: number; page_size: number }>('/admin/audit-logs', { ...q }),
}
