import { http } from './http'

import type { Perm } from '@/utils/permissions'

export interface User {
  id: string
  username: string
  display_name: string
  /** 所兼角色的名称（V31-U5F-07） */
  roles: string[]
  permissions: Perm[]
  must_change_password: boolean
}

/** 登录设备：本人在线会话（区分浏览器与桌面端） */
export interface Device {
  id: string
  ip: string | null
  browser: string
  created_at: string
  last_seen_at: string
  current: boolean
  client_type?: 'web' | 'desktop'
  device_name?: string | null
  client_version?: string | null
  expires_at?: string | null
}

/** 新 IP 登录提醒；没有时 ip 为 null */
export interface LoginNotice { ip: string | null; at: string | null }

export interface HeartbeatResult {
  ok: boolean
  has_unread_feedback_reply: boolean
  open_feedback_count?: number
}

/** 管理员提醒（SPEC 6.7）：code 为 BACKUP_FAILED / BACKUP_SPACE_LOW / CALL_CAP_NEAR，界面只显示 message。 */
export interface AdminAlert {
  code?: string
  message: string
}

export interface LoginResult {
  user: User
  csrf_token: string
}

export interface AccountAssignment {
  company_id: string
  company_name: string
  department_id: string
  department_name: string
  enabled: boolean
}

export interface MeResult extends LoginResult {
  organization: AccountAssignment | null
  alerts: AdminAlert[]
  version: string
}

export interface RecoveryCodeStatus {
  configured: boolean
  remaining: number
  created_at: string | null
}

export interface RecoveryCodesResult {
  codes: string[]
  created_at: string
}

export const authApi = {
  login: (username: string, password: string) =>
    http.post<LoginResult>('/auth/login', { username, password }, { silent401: true }),
  recoverLogin: (username: string, recoveryCode: string, newPassword: string) =>
    http.post<LoginResult>(
      '/auth/login',
      { username, recovery_code: recoveryCode, new_password: newPassword },
      { silent401: true },
    ),
  logout: () => http.post<void>('/auth/logout', undefined, { silent401: true }),
  // 探测登录状态：未登录是正常情况，由调用方（路由守卫）决定去向，不触发全局 401 跳转
  me: () => http.get<MeResult>('/auth/me', undefined, { silent401: true }),
  changePassword: (oldPassword: string, newPassword: string) =>
    http.post<void>('/auth/password', { old_password: oldPassword, new_password: newPassword }),
  recoveryCodeStatus: () => http.get<RecoveryCodeStatus>('/auth/recovery-codes/status'),
  regenerateRecoveryCodes: (currentPassword: string) =>
    http.post<RecoveryCodesResult>('/auth/recovery-codes/regenerate', { current_password: currentPassword }),
  devices: () => http.get<Device[]>('/auth/sessions'),
  endDevice: (id: string) => http.delete<void>(`/auth/sessions/${id}`),
  endOtherDevices: () => http.post<void>('/auth/sessions/logout-others'),
  // 定时查询，不触发全局 401 跳转（过期由下一次正常请求处理）
  notice: () => http.get<LoginNotice>('/auth/notice', undefined, { silent401: true }),
  dismissNotice: () => http.post<void>('/auth/notice/dismiss'),
  heartbeat: () => http.post<HeartbeatResult>('/auth/heartbeat', undefined, { silent401: true }),
  // 桌面持久设备会话（V39-A-01）：仅传输 60 秒一次性票据，设备令牌绝不经过 JS
  createDeviceBindCode: () => http.post<{ bind_code: string; expires_in: number }>('/auth/device/bind-code'),
  resumeWithTicket: (ticket: string) =>
    http.post<LoginResult>('/auth/device/resume', { ticket }, { silent401: true }),
}
