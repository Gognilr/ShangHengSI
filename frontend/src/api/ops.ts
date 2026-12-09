import { http } from './http'

export const CACHE_LABELS = {
  invoice_mem: '过期发票批次',
  temp_originals: '过期临时原件',
  temp_residue: '过期解析残留',
} as const
export type CacheCategory = keyof typeof CACHE_LABELS
export function knownCategory(key: string): key is CacheCategory {
  return Object.hasOwn(CACHE_LABELS, key)
}

export interface OpsStatus {
  version: string; observed_at: string; uptime_seconds: number | null
  process: { cpu_seconds: number | null; cpu_percent: number | null; rss_bytes: number | null }
  memory: { used_bytes: number | null; limit_bytes: number | null }
  disks: { key: string; free_bytes: number | null; total_bytes: number | null }[]
  queue: { queued: number | null; running: number | null }
  services: { id: string; state: string; evidence: string }[]
  host: { state: string }
  models_available: boolean
  models: { id:string; purpose:string; version:string; status:string; verification:string }[]
  diagnostics: { state:string; reason:string }
}
export interface CacheRow { category: string; count: number; bytes: number; impact: string }
export interface PreviewRow extends CacheRow { preview_token: string }
export interface CacheSummary { categories: CacheRow[]; total_bytes: number }
export interface CachePreview { categories: PreviewRow[]; total_bytes: number }
const base = '/admin/ops'
export const opsApi = {
  status: () => http.get<OpsStatus>(base + '/status'),
  preview: () => http.get<CachePreview>(base + '/cache/preview'),
  cleanup: (categories: CacheCategory[], preview_tokens: Partial<Record<CacheCategory, string>>) =>
    http.post<CacheSummary>(base + '/cache/cleanup', {confirm:true, categories, preview_tokens}),
}
