import { http } from './http'

/** 发票管家（V36-I，设计第六节）：一人同时只有一批；原件与结果只在服务器内存盘，按时清除。 */
export type InvoiceBatchStatus = 'queued' | 'running' | 'done' | 'failed'

export interface InvoiceSourceRef {
  /** 从 1 开始的 multipart files 顺序。ZIP 条目追加 : 和中央目录原始序号（含目录及忽略项）。 */
  source_id: string
  /** 从 1 开始的原件页码。null 表示整个来源项。 */
  page: number | null
}

/** 清单预览的一行（完整的列在 Excel 中）；金额是两位小数的字符串，红字为负数 */
export interface InvoiceRow {
  seq: number
  kind: string
  code: string
  number: string
  date: string
  buyer_name: string
  buyer_tax: string
  seller_name: string
  seller_tax: string
  item: string
  amount: string | null
  tax: string | null
  total: string | null
  rates: string
  remark: string
  files: string[]
  source: string
  hints: string[]
  /** 旧批次可能缺失或为空，票面由用户手动选择。 */
  sources?: InvoiceSourceRef[]
}

export interface InvoiceBatch {
  id: string
  status: InvoiceBatchStatus
  progress: { done: number; total: number; phase?: 'waiting_ocr' | 'recognizing' }
  expires_at: string
  input_count?: number
  previous_batch_id?: string | null
  error?: string
  rows?: InvoiceRow[]
  unrecognized?: { name: string; reason: string; source?: InvoiceSourceRef | null }[]
  summary?: { count: number; amount: string; tax: string; total: string; hinted: number }
}

export const invoiceApi = {
  upload: (files: File[], onProgress: (loaded: number, total: number) => void,
    options: { appendTo?: string; requestId?: string } = {}) => {
    const form = new FormData()
    for (const f of files) form.append('files', f, f.name)
    const query = new URLSearchParams()
    if (options.appendTo) query.set('append_to', options.appendTo)
    if (options.requestId) query.set('request_id', options.requestId)
    const suffix = query.toString()
    return http.postFormWithProgress<{ id: string }>(`/invoice/batches${suffix ? '?' + suffix : ''}`, form, onProgress)
  },
  exclude: (id: string, rows: number[]) => http.post<InvoiceBatch>(`/invoice/batches/${id}/exclude`, { rows }),
  get: (id: string) => http.get<InvoiceBatch>(`/invoice/batches/${id}`),
  excel: (id: string) => http.getDownload(`/invoice/batches/${id}/excel`),
  clear: (id: string) => http.delete<void>(`/invoice/batches/${id}`),
}
