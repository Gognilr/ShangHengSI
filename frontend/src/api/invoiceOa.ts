import { http } from './http'

export type FieldKey = 'order_number' | 'declared_at' | 'payment_status' | 'paid_at' | 'attachment_ref'
export interface OaTemplate {
  template_code: string
  company: string
  enabled: boolean
  field_map: Partial<Record<FieldKey, string>>
  paid_values: string[]
  unconfirmed_values: string[]
}
interface Connection {
  base_url: string
  rest_username: string
  login_name: string
  enabled: boolean
}
export interface OaState {
  sources_revision: string
  http_confirmed: boolean
  http_revision: string
  connection: (Connection & { password_set: boolean }) | null
  templates: OaTemplate[]
  field_defaults: Record<FieldKey, string>
}
export interface OaConnectionDraft extends Connection {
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
export const invoiceOa = {
  get: () => http.get<OaState>(base + '/config'),
  testConnection: (body: OaConnectionDraft) => http.post<{ ok: boolean }>(base + '/test-connection', body),
  addressStatus: (base_url: string) => http.post<OaAddressReceipt>(base + '/address-status', { base_url }),
  saveConnection: (body: OaConnectionDraft) => http.put<OaState>(base + '/connection', body),
  revokeHttp: (expected_base_url: string, http_revision: string) =>
    http.put<OaState>(base + '/revoke-http', { expected_base_url, http_revision }),
  saveSources: (expected_base_url: string, templates: OaTemplate[], sources_revision: string) =>
    http.put<OaState>(base + '/sources', { expected_base_url, templates, sources_revision }),
  diagnoseWorkflow: (expected_base_url: string, allow_http: boolean, template: OaTemplate, sample: OaSample) =>
    http.post<OaDiagnosis>(base + '/diagnose-workflow', { expected_base_url, allow_http, template, ...sample }),
}
