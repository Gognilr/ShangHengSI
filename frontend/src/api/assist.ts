/** 局域网远程协助接口封装（对接 SI-02A /api/v1/assist/*）。 */
import { http } from './http'

export type AssistMode = 'view_only' | 'control'
export type AssistReasonCategory =
  | 'print_issue'
  | 'invoice_issue'
  | 'cad_issue'
  | 'login_issue'
  | 'client_config'
  | 'other'
export type AssistSessionStatus = 'pending' | 'accepted' | 'active' | 'ended'
export type AssistDeviceStatus = 'available' | 'busy' | 'locked' | 'component_unavailable' | 'offline'

export type AssistExtra = 'clipboard' | 'files' | 'system_audio' | 'microphone' | 'display_settings'
export interface AssistDisplay {
  screen_id: string
  is_primary: boolean
  width: number
  height: number
  scale_percent: number
}
export interface AssistScope {
  topology_version: string
  displays: AssistDisplay[]
  extras: AssistExtra[]
}
export interface AssistCapabilities extends AssistScope {
  protocol: number
  modes: AssistMode[]
}
export interface AssistInvitation {
  readonly target_device_session_id: string
  readonly reason_category: AssistReasonCategory
  readonly reason_note: string | null
  readonly requested_mode: AssistMode
  readonly topology_version: string
  readonly screen_ids: readonly string[]
  readonly extras: readonly AssistExtra[]
}

export interface AssistDevice {
  capabilities: AssistCapabilities | null
  device_session_id: string
  user_id: string
  username: string
  display_name: string
  device_name: string
  client_version: string | null
  component_version: string | null
  ip: string | null
  reported_at: string | null
  expires_at: string | null
  assist_status: AssistDeviceStatus
  unavailable_reason: string | null
  can_assist: boolean
  is_self_device: boolean
}

export interface AssistSession {
  id: string
  admin_user_id: string
  admin_username: string | null
  admin_display_name: string | null
  admin_device_session_id: string | null
  admin_device_name: string
  admin_ip: string | null
  target_user_id: string
  target_username: string | null
  target_display_name: string | null
  target_device_session_id: string | null
  target_device_name: string
  target_ip: string | null
  requested_mode: AssistMode
  granted_mode: AssistMode | null
  reason_category: AssistReasonCategory
  reason_note: string | null
  screen_id: string | null
  screen_label: string | null
  status: AssistSessionStatus
  end_reason: string | null
  ended_by: string | null
  created_at: string
  invite_expires_at: string
  accepted_at: string | null
  connect_expires_at: string | null
  connected_at: string | null
  server_time: string
  requested_scope: AssistScope | null
  granted_scope: AssistScope | null
  historical_deadline: string | null
  /** 旧面板只会读到 undefined，二期接口不下发此值。 */
  max_expires_at?: never
  ended_at: string | null
  already_ended: boolean
}

export interface AssistAuditPage {
  items: AssistSession[]
  total: number
  page: number
  page_size: number
}

export const ASSIST_REASON_OPTIONS: { value: AssistReasonCategory; label: string }[] = [
  { value: 'print_issue', label: '打印排查' },
  { value: 'invoice_issue', label: '发票与排版排查' },
  { value: 'cad_issue', label: 'CAD 看图与出图排查' },
  { value: 'login_issue', label: '登录与证书排查' },
  { value: 'client_config', label: '客户端配置排查' },
  { value: 'other', label: '其他协助' },
]

export const ASSIST_REASON_LABELS: Record<string, string> = Object.fromEntries(
  ASSIST_REASON_OPTIONS.map(o => [o.value, o.label]),
)

export const ASSIST_MODE_LABELS: Record<string, string> = {
  view_only: '仅查看',
  control: '查看和操作',
}

export const ASSIST_DEVICE_STATUS_LABELS: Record<AssistDeviceStatus, string> = {
  available: '可协助',
  busy: '协助中',
  locked: '已锁屏',
  component_unavailable: '组件未就绪',
  offline: '离线',
}

export const ASSIST_SESSION_STATUS_LABELS: Record<string, string> = {
  pending: '等待回应',
  accepted: '连接中',
  active: '协助中',
  ended: '已结束',
}

export const ASSIST_END_REASON_LABELS: Record<string, string> = {
  admin_cancelled: '管理员已撤回',
  target_rejected: '员工已拒绝',
  invite_timeout: '60 秒未回应自动拒绝',
  invite_expired: '60 秒未回应自动拒绝',
  connect_timeout: '20 秒建连超时',
  admin_ended: '管理员已结束',
  target_ended: '员工已结束',
  idle_timeout: '空闲超时自动结束',
  heartbeat_timeout: '心跳失联已断开',
  max_duration_reached: '旧版协助已达时限',
  screen_locked: '锁屏或安全桌面触发结束',
  connect_failed: '局域网直连失败',
  client_exit: '客户端退出或注销',
  permission_revoked: '权限或登录失效',
  session_invalidated: '账号或设备会话已失效',
  device_changed: '设备实例变化',
  ip_changed: '内网 IP 变化',
}

export function assistEndReasonLabel(code: string | null | undefined): string {
  if (!code) return '—'
  return ASSIST_END_REASON_LABELS[code] ?? code
}

/** 从最后一次刷新核实的设备生成快照，确认期间设备、表单变化均不得改变此请求。 */
export function assistInvitation(
  target: AssistDevice,
  request: Pick<AssistInvitation, 'reason_category'> & Partial<Omit<AssistInvitation,
    'target_device_session_id' | 'topology_version' | 'reason_category'>>,
): AssistInvitation {
  const caps = target.capabilities
  const mode = request.requested_mode ?? 'view_only'
  if (!target.can_assist || target.is_self_device || !caps || caps.protocol !== 2 || !caps.modes.includes(mode))
    throw new Error('电脑或权限不可用，请刷新后重新申请')
  const primary = caps.displays.find(d => d.is_primary)
  const ids = request.screen_ids ? [...request.screen_ids] : primary ? [primary.screen_id] : []
  const extras = [...new Set(request.extras)]
  if (ids.length !== 1 || !caps.displays.some(d => d.screen_id === ids[0])
      || extras.some(e => !caps.extras.includes(e) || (mode === 'view_only' && e !== 'system_audio')))
    throw new Error('屏幕或权限不可用，请刷新后重新申请')
  const note = request.reason_note?.trim() || null
  if (note && Array.from(note).length > 120) throw new Error('补充说明最多 120 字')
  return Object.freeze({
    target_device_session_id: target.device_session_id, requested_mode: mode,
    reason_category: request.reason_category, reason_note: note,
    screen_ids: Object.freeze(ids), topology_version: caps.topology_version, extras: Object.freeze(extras),
  })
}

export async function sendAssistInvitation(
  snapshot: AssistInvitation,
  confirm: (request: AssistInvitation) => Promise<{ confirmToken: string }>,
  stillCurrent: () => boolean,
): Promise<AssistSession> {
  const { confirmToken } = await confirm(snapshot)
  if (!stillCurrent()) throw new Error('电脑状态已改变，请重新申请')
  return http.post<AssistSession>('/assist/sessions', { ...snapshot, confirm_token: confirmToken })
}

export const assistApi = {
  listDevices: (params?: { username?: string; ip?: string }) =>
    http.get<{ items: AssistDevice[] }>('/assist/devices', params),

  createSession: (payload: {
    target_device_session_id: string
    requested_mode: AssistMode
    reason_category: AssistReasonCategory
    reason_note?: string | null
    confirm_token: string
  }) => http.post<AssistSession>('/assist/sessions', payload),

  getSession: (sessionId: string) => http.get<AssistSession>(`/assist/sessions/${sessionId}`),

  endSession: (sessionId: string, reason?: string) =>
    http.post<AssistSession>(`/assist/sessions/${sessionId}/end`, reason ? { reason } : {}),

  listAudit: (params?: { user_id?: string; status?: string; page?: number; page_size?: number }) =>
    http.get<AssistAuditPage>('/assist/audit', params),
}
