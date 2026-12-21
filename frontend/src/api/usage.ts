/** 管理员使用量统计接口（V3261213-04）：仅返回聚合计数、Token 与 Decimal 费用，不含任何任务标题或正文。 */
import { http } from './http'

export type UsageGranularity = 'day' | 'week' | 'month'
export type UsageRankBy = 'tasks' | 'tokens' | 'cost'
export type UsageSortBy = 'total_tasks' | 'tokens_total' | 'cost' | 'llm_calls' | 'last_active_at'
export type UsageSortOrder = 'desc' | 'asc'
export type UsageModuleKey = 'review' | 'bid' | 'assistant' | 'meeting' | 'translate' | 'invoice'

export const USAGE_MODULE_META: { key: UsageModuleKey; label: string; cssVar: string }[] = [
  { key: 'review', label: '文件审核', cssVar: '--si-m-review' },
  { key: 'bid', label: '标书初审', cssVar: '--si-m-bid' },
  { key: 'assistant', label: '工作台对话', cssVar: '--si-ai' },
  { key: 'meeting', label: '会议纪要', cssVar: '--si-m-meet' },
  { key: 'translate', label: '翻译', cssVar: '--si-m-trans' },
  { key: 'invoice', label: '发票管家', cssVar: '--si-m-inv' },
]

export interface UsageDeptOption {
  id: string
  name: string
}

export interface UsageCompanyOption {
  id: string
  name: string
  departments: UsageDeptOption[]
}

export interface UsageKpi {
  total_tasks: number
  prev_total_tasks: number
  active_users: number
  total_users: number
  llm_calls: number
  tokens_in: number
  tokens_out: number
  tokens_cached: number
  total_cost: string
  error_or_blocked_calls: number
}

export interface UsageSeriesPoint {
  bucket: string
  by_module: Record<UsageModuleKey, number>
  total_tasks: number
  active_users: number
  tokens_total: number
  cost: string
}

export interface UsageModuleShare {
  module: UsageModuleKey
  count: number
  ratio: number
}

export interface UsageTopUser {
  user_id: string
  display_name: string
  username: string
  company_name: string | null
  department_name: string | null
  total_tasks: number
  tokens_total: number
  cost: string
}

export interface UsageSummary {
  granularity: UsageGranularity
  date_from: string
  date_to: string
  kpi: UsageKpi
  series: UsageSeriesPoint[]
  module_share: UsageModuleShare[]
  top_users: UsageTopUser[]
  heatmap: number[][]
  org_options: UsageCompanyOption[]
}

export interface UsageUserRow {
  user_id: string
  display_name: string
  username: string
  company_name: string | null
  department_name: string | null
  total_tasks: number
  by_module: Record<UsageModuleKey, number>
  llm_calls: number
  tokens_in: number
  tokens_out: number
  tokens_cached: number
  tokens_total: number
  cost: string
  last_active_at: string | null
}

export interface UsageUsersPage {
  items: UsageUserRow[]
  total: number
  page: number
  page_size: number
}

export interface UsageUserTrend {
  user: {
    user_id: string
    display_name: string
    username: string
    company_name: string | null
    department_name: string | null
  }
  granularity: UsageGranularity
  date_from: string
  date_to: string
  totals: UsageUserRow
  series: UsageSeriesPoint[]
}

export interface UsageFilterQuery {
  granularity?: UsageGranularity
  from?: string
  to?: string
  company_id?: string
  department_id?: string
  user_id?: string
  rank_by?: UsageRankBy
}

export interface UsageUsersQuery {
  from?: string
  to?: string
  company_id?: string
  department_id?: string
  user_id?: string
  q?: string
  sort_by?: UsageSortBy
  order?: UsageSortOrder
  page?: number
  page_size?: number
}

function buildQuery(params: Record<string, string | number | undefined>): string {
  const qs = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== '') qs.set(k, String(v))
  }
  const str = qs.toString()
  return str ? `?${str}` : ''
}

export const usageApi = {
  summary: (q: UsageFilterQuery) =>
    http.get<UsageSummary>('/admin/usage/summary', {
      granularity: q.granularity,
      from: q.from,
      to: q.to,
      company_id: q.company_id,
      department_id: q.department_id,
      user_id: q.user_id,
      rank_by: q.rank_by,
    }),
  users: (q: UsageUsersQuery) =>
    http.get<UsageUsersPage>('/admin/usage/users', {
      from: q.from,
      to: q.to,
      company_id: q.company_id,
      department_id: q.department_id,
      user_id: q.user_id,
      q: q.q,
      sort_by: q.sort_by,
      order: q.order,
      page: q.page,
      page_size: q.page_size,
    }),
  userTrend: (userId: string, q: Pick<UsageFilterQuery, 'granularity' | 'from' | 'to'>) =>
    http.get<UsageUserTrend>(`/admin/usage/users/${encodeURIComponent(userId)}/trend`, {
      granularity: q.granularity,
      from: q.from,
      to: q.to,
    }),
  exportCsv: (q: Omit<UsageUsersQuery, 'page' | 'page_size'>) =>
    http.getDownload(
      `/admin/usage/export${buildQuery({
        from: q.from,
        to: q.to,
        company_id: q.company_id,
        department_id: q.department_id,
        user_id: q.user_id,
        q: q.q,
        sort_by: q.sort_by,
        order: q.order,
      })}`,
    ),
}
