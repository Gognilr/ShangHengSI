import { http } from './http'

export interface Announcement {
  id: string
  title: string
  message: string
  published_at: string
}

export const announcements = {
  next: () => http.get<Announcement | null>('/auth/announcements/next', undefined, { silent401: true }),
  acknowledge: (id: string) => http.post<void>(`/auth/announcements/${encodeURIComponent(id)}/ack`),
  send: (id: string, title: string, message: string) => http.post<Announcement>('/admin/ops/announcements', { id, title, message }),
}
