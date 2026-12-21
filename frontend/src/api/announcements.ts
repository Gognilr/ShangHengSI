import { http } from './http'

export interface AnnouncementImage {
  id: string
  width: number
  height: number
  size_bytes: number
  url: string
}

export interface Announcement {
  id: string
  title: string
  message: string
  published_at: string
  images: AnnouncementImage[]
}

export interface AdminAnnouncementItem extends Announcement {
  image_count: number
  read_count: number
  total_active_users: number
}

export const announcements = {
  next: () => http.get<Announcement | null>('/auth/announcements/next', undefined, { silent401: true }),
  acknowledge: (id: string) => http.post<void>(`/auth/announcements/${encodeURIComponent(id)}/ack`),
  listAdmin: () => http.get<AdminAnnouncementItem[]>('/admin/ops/announcements'),
  send: (id: string, title: string, message: string, images: File[] = []) => {
    if (images.length > 0) {
      const form = new FormData()
      form.append('id', id)
      form.append('title', title)
      form.append('message', message)
      for (const file of images) form.append('images', file)
      return http.postForm<Announcement>('/admin/ops/announcements', form)
    }
    return http.post<Announcement>('/admin/ops/announcements', { id, title, message })
  },
}
