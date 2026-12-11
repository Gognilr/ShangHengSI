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
  connection: (Connection & { password_set: boolean }) | null
  templates: OaTemplate[]
  field_defaults: Record<FieldKey, string>
}
export interface OaConnectionDraft extends Connection {
  password?: string
  allow_http: boolean
}
export interface OaCandidate extends OaConnectionDraft {
  templates: OaTemplate[]
}
export type StepKey = 'network' | 'rest_login' | 'flow_list' | 'flow_detail' | 'mapping' | 'attachments' | 'bound_login' | 'download'
export type StepStatus = 'passed' | 'failed' | 'unverified'
export interface OaDiagnosis {
  status: StepStatus
  steps: { key: StepKey; status: StepStatus; code: string; count?: number }[]
  field_verified: false
}
export interface OaSample {
  template_code: string
  start: string
  end: string
  sample_flow_id?: string // 保留负号与前导零，不经 Number
}
const base = '/admin/invoice-oa'
export const invoiceOa = {
  get: () => http.get<OaState>(base + '/config'),
  testConnection: (body: OaConnectionDraft) => http.post<{ ok: boolean }>(base + '/test-connection', body),
  save: (body: OaCandidate) => http.put<OaState>(base + '/config', body),
  diagnose: (config: OaCandidate, sample: OaSample) =>
    http.post<OaDiagnosis>(base + '/diagnose', { config, ...sample }),
}
