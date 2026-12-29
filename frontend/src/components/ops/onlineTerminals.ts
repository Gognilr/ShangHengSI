import type { UserRow } from '@/api/admin'
import { ASSIST_DEVICE_STATUS_LABELS, type AssistDevice } from '@/api/assist'

export type FilterKind = 'online' | 'assistable' | 'all' | 'offline'
export interface Terminal {
  key: string
  name: string
  ip: string | null
  device?: AssistDevice
  web?: boolean
  label: string
}

export function canAssist(user: UserRow, device: AssistDevice): boolean {
  return user.is_online && device.user_id === user.id && device.can_assist
    && !device.is_self_device && device.assist_status === 'available'
}

export function deviceState(user: UserRow, device?: AssistDevice) {
  if (!device || !user.is_online || device.is_self_device) return
  if (device.assist_status !== 'available' || device.can_assist) return device.assist_status
}

export function deviceLabel(user: UserRow, device: AssistDevice): string {
  if (!user.is_online) return '离线'
  if (device.is_self_device) return '当前本机'
  if (device.assist_status === 'available' && !device.can_assist) return device.unavailable_reason || '不可协助'
  return ASSIST_DEVICE_STATUS_LABELS[device.assist_status] || '不可协助'
}

export function personRow(user: UserRow, devices: AssistDevice[], fallback: string) {
  const terminals: Terminal[] = devices.map(device => ({
    key: device.device_session_id, name: device.device_name, ip: device.ip, device,
    label: deviceLabel(user, device),
  }))
  // 登录会话与设备会话的标识不同。名称和 IP 只用于减少重复展示，不能据此关联邀请。
  for (const client of user.active_clients) {
    const web = client.kind === 'web'
    if (!web && devices.some(d => d.device_name === client.device_name && d.ip === client.ip)) continue
    terminals.push({
      key: 'login-' + client.session_id, ip: client.ip, web,
      name: web ? 'Web 浏览器' : client.device_name || 'Windows 客户端',
      label: web ? '仅浏览器' : fallback,
    })
  }
  const available = devices.filter(d => canAssist(user, d)).length
  const computers = terminals.filter(t => !t.web).length
  return { user, terminals, available, computers }
}

export type PersonRow = ReturnType<typeof personRow>

export function matchingRows(rows: PersonRow[], filter: FilterKind, query: string) {
  const q = query.trim().toLowerCase()
  const matches = (s?: string | null) => s?.toLowerCase().includes(q)
  return rows.flatMap(row => {
    const { user } = row
    if ((filter === 'online' && !user.is_online) || (filter === 'offline' && user.is_online)) return []
    const personMatch = !q || [user.display_name, user.username, user.organization?.department_name].some(matches)
    const terminals = row.terminals.filter(t => personMatch || matches(t.name) || matches(t.ip))
    if (!personMatch && !terminals.length) return []
    const eligible = terminals.some(t => t.device && canAssist(user, t.device))
    if (filter === 'assistable' && !eligible) return []
    return [{ ...row, terminals, eligible }]
  }).sort((a, b) => Number(b.eligible) - Number(a.eligible)
    || Number(b.user.is_online) - Number(a.user.is_online)
    || (Date.parse(b.user.last_active_at ?? '') || 0) - (Date.parse(a.user.last_active_at ?? '') || 0))
}
