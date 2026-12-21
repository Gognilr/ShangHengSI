import { ref } from 'vue'
import { http } from './http'

export type FeedbackCategory = 'bug' | 'feature'
export type FeedbackStatus = 'open' | 'in_progress' | 'resolved' | 'wontfix'

export interface FeedbackImage {
  id: string
  width: number
  height: number
  size_bytes: number
  url: string
}

export interface FeedbackContext {
  route: string | null
  client_kind: 'web' | 'windows' | null
  client_version: string | null
  user_agent: string | null
}

export interface UserFeedbackItem {
  id: string
  category: FeedbackCategory
  title: string
  description: string
  status: FeedbackStatus
  context_json: FeedbackContext | null
  admin_reply: string | null
  replied_at: string | null
  user_read_reply_at: string | null
  has_unread_reply: boolean
  images: FeedbackImage[]
  created_at: string
  updated_at: string
}

export interface UserFeedbackList {
  items: UserFeedbackItem[]
  total: number
  page: number
  page_size: number
}

export interface AdminFeedbackItem {
  id: string
  user_id: string
  username: string
  display_name: string
  company_name: string | null
  department_name: string | null
  category: FeedbackCategory
  title: string
  description: string
  status: FeedbackStatus
  context_json: FeedbackContext | null
  admin_reply: string | null
  admin_note: string | null
  handled_by: string | null
  handled_by_name: string | null
  replied_at: string | null
  user_read_reply_at: string | null
  images: FeedbackImage[]
  created_at: string
  updated_at: string
}

export interface FeedbackCounts {
  open: number
  in_progress: number
  resolved: number
  wontfix: number
  total: number
}

export interface AdminFeedbackList {
  items: AdminFeedbackItem[]
  counts: FeedbackCounts
  total: number
  page: number
  page_size: number
}

export interface FeedbackSubmitInput {
  category: FeedbackCategory
  title: string
  description: string
  include_context: boolean
  route?: string
  images?: File[]
}

export interface AdminFeedbackQuery {
  category?: FeedbackCategory | ''
  status?: FeedbackStatus | ''
  user_id?: string
  q?: string
  from?: string
  to?: string
  page?: number
  page_size?: number
}

export interface AdminFeedbackPatch {
  status?: FeedbackStatus
  admin_reply?: string | null
  admin_note?: string | null
}

/** 心跳同步的轻量反馈角标状态（避免额外引入独立 store 文件）。 */
export const hasUnreadFeedbackReply = ref(false)
export const openFeedbackCount = ref(0)

export const FEEDBACK_STATUS_LABELS: Record<FeedbackStatus, string> = {
  open: '待处理',
  in_progress: '处理中',
  resolved: '已解决',
  wontfix: '不予采纳',
}

export const FEEDBACK_CATEGORY_LABELS: Record<FeedbackCategory, string> = {
  bug: 'BUG 反馈',
  feature: '功能需求',
}

export const feedbackApi = {
  submit: (input: FeedbackSubmitInput) => {
    const form = new FormData()
    form.append('category', input.category)
    form.append('title', input.title)
    form.append('description', input.description)
    form.append('include_context', input.include_context ? 'true' : 'false')
    if (input.route) form.append('route', input.route)
    for (const file of input.images ?? []) form.append('images', file)
    return http.postForm<UserFeedbackItem>('/feedback', form)
  },
  listMine: (page = 1, pageSize = 50) =>
    http.get<UserFeedbackList>('/feedback/mine', { page, page_size: pageSize }),
  markReplyRead: (id: string) =>
    http.post<void>(`/feedback/${encodeURIComponent(id)}/read-reply`),
  listAdmin: (query: AdminFeedbackQuery = {}) =>
    http.get<AdminFeedbackList>('/admin/feedback', {
      category: query.category || undefined,
      status: query.status || undefined,
      user_id: query.user_id || undefined,
      q: query.q?.trim() || undefined,
      from: query.from || undefined,
      to: query.to || undefined,
      page: query.page ?? 1,
      page_size: query.page_size ?? 20,
    }),
  updateAdmin: (id: string, body: AdminFeedbackPatch) =>
    http.patch<AdminFeedbackItem>(`/admin/feedback/${encodeURIComponent(id)}`, body),
}
