import { http } from './http'

export type FieldKey = 'order_number' | 'declared_at' | 'payment_status' | 'paid_at' | 'attachment_ref'
export interface OaTemplate {
  id?: string
  connection_id?: string
  template_code: string
  archive_id?: string | null
  oa_template_id?: string | null
  company: string
  flow_name?: string
  enabled: boolean
  in_use?: boolean
  field_map: Partial<Record<FieldKey, string>>
  paid_values: string[]
  unconfirmed_values: string[]
}
export interface OaConnection {
  id: string
  name: string
  base_url: string
  rest_username: string
  login_name: string
  password_set: boolean
  enabled: boolean
  http_confirmed: boolean
  http_revision: string
  in_use: boolean
  template_count: number
}
export interface OaState {
  sources_revision: string
  http_confirmed: boolean
  http_revision: string
  connection: {
    id?: string
    name?: string
    base_url: string
    rest_username: string
    login_name: string
    password_set: boolean
    enabled: boolean
  } | null
  connections: OaConnection[]
  templates: OaTemplate[]
  field_defaults: Record<FieldKey, string>
}
export interface OaConnectionDraft {
  connection_id?: string
  name?: string
  base_url: string
  rest_username: string
  login_name: string
  enabled: boolean
  password?: string
  allow_http: boolean
  save_http_revision?: string
}
export type OaAddressStatus = 'allowed' | 'not_allowed' | 'not_configured' | 'invalid_address' | 'invalid_allowlist'
export interface OaAddressReceipt {
  status: OaAddressStatus
  requires_http_confirmation: boolean
}
export type StepKey = 'network' | 'rest_login' | 'flow_list' | 'flow_detail' | 'mapping' | 'attachments' | 'bound_login' | 'download'
export type StepStatus = 'passed' | 'failed' | 'unverified'
export interface OaSampleItem {
  index: number
  order_number: string
  proof: string
}
export interface OaSamplePage {
  revision: string
  total: number
  next_offset: number
  skipped: number
  items: OaSampleItem[]
}
export type OaPicker = { offset: number; revision?: string } | { index: number; proof: string; revision: string }
export interface OaDiagnosis {
  samples?: OaSamplePage
  status: StepStatus
  steps: { key: StepKey; status: StepStatus; code: string; count?: number }[]
  field_verified: false
}
export interface OaSample {
  start: string
  end: string
  picker?: OaPicker
  sample_flow_id?: string // 保留负号与前导零，不经 Number
}
const base = '/admin/invoice-oa'
export type ArchiveAction = 'identify' | 'verify'
export interface ArchiveReceipt {
  steps: string[]
  reason: 'ok' | 'conflict' | 'no_history' | 'empty' | 'mismatch' | 'no_active' | 'unavailable'
    | 'no_file' | 'timeout' | 'permission' | 'mapping' | 'download_failed' | 'duplicate'
  samples?: number
  archive_id?: string
  oa_template_id?: string
}

export const invoiceOa = {
  archiveCheck: (action: ArchiveAction, template: OaTemplate, sources_revision: string, expected_base_url: string) =>
    http.post<ArchiveReceipt>(base + '/archive-check', { action, template, sources_revision, expected_base_url }),
  get: () => http.get<OaState>(base + '/config'),
  testConnection: (body: OaConnectionDraft) => http.post<{ ok: boolean }>(base + '/test-connection', body),
  addressStatus: (base_url: string) => http.post<OaAddressReceipt>(base + '/address-status', { base_url }),
  createConnection: (body: OaConnectionDraft) => http.post<OaState>(base + '/connections', body),
  updateConnection: (connectionId: string, body: OaConnectionDraft) =>
    http.put<OaState>(base + '/connections/' + encodeURIComponent(connectionId), body),
  deleteConnection: (connectionId: string) =>
    http.delete<OaState>(base + '/connections/' + encodeURIComponent(connectionId)),
  saveConnection: (body: OaConnectionDraft) => http.put<OaState>(base + '/connection', body),
  revokeHttp: (expected_base_url: string, http_revision: string, connectionId?: string) =>
    connectionId
      ? http.put<OaState>(base + '/connections/' + encodeURIComponent(connectionId) + '/revoke-http', { expected_base_url, http_revision })
      : http.put<OaState>(base + '/revoke-http', { expected_base_url, http_revision }),
  saveSources: (templates: OaTemplate[], sources_revision: string, expected_base_url?: string) =>
    http.put<OaState>(base + '/sources', { templates, sources_revision, ...(expected_base_url ? { expected_base_url } : {}) }),
  diagnoseWorkflow: (connection_id: string | undefined, expected_base_url: string | undefined, allow_http: boolean, template: OaTemplate, sample: OaSample) =>
    http.post<OaDiagnosis>(base + '/diagnose-workflow', {
      ...(connection_id ? { connection_id } : {}),
      ...(expected_base_url ? { expected_base_url } : {}),
      allow_http,
      template,
      ...sample,
    }),
}
