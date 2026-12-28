/**
 * 商衡 SI 匿名工具箱 API 客户端（对接 SI-01A 固定前缀 /api/toolbox/v1）。
 *
 * 隔离约束：
 * - 仅请求同源 /api/toolbox/v1/*，不发送任何主站凭据或自定义 Authorization 头；
 * - 匿名短会话 Cookie (si_tb_sid) 由浏览器同源自动携带；
 * - 一次性任务凭据 job_token 仅驻留页面内存，绝不写入 URL、localStorage 或 sessionStorage。
 */

export const TOOLBOX_API_PREFIX = '/api/toolbox/v1'
export const JOB_TOKEN_HEADER = 'X-Toolbox-Job-Token'

export type PdfOperationCode =
  | 'merge'
  | 'rearrange'
  | 'remove_pages'
  | 'rotate'
  | 'split_pages'
  | 'split_by_count'
  | 'compress'
  | 'watermark'
  | 'add_password'
  | 'remove_password'
  | 'pdf_to_img'
  | 'img_to_pdf'

export interface ToolboxOperationSpec {
  code: PdfOperationCode
  label: string
  input_kind: 'pdf' | 'image' | 'pdf_optional_image'
  min_files: number
  max_files: number
  modifies_pdf: boolean
  uses_password: boolean
  output_kind: 'pdf' | 'zip' | 'image_or_zip'
}

export interface PdfLimits {
  max_jobs_per_session: number
  max_jobs_per_ip: number
  ip_requests_per_minute: number
  ip_bytes_per_10min: number
  global_active_slots: number
  global_waiting_slots: number
  max_wait_seconds: number
  upload_window_seconds: number
  max_single_file_bytes: number
  max_batch_files: number
  max_batch_bytes: number
  max_batch_pages: number
  max_output_bytes: number
  max_single_image_pixels: number
  max_total_image_pixels: number
  process_timeout_seconds: number
  result_ttl_seconds: number
  max_job_lifetime_seconds: number
}

export interface CadLimits {
  max_files: number
  max_file_bytes: number
  accepted_extensions: string[]
}

export interface InvoiceLimits {
  max_single_bytes: number
  max_files: number
  max_total_bytes: number
  accepted_extensions: string[]
}

export interface ToolboxCapabilities {
  service: {
    pdf_available: boolean
    pdf_unavailable_reason: string | null
    cleanup_degraded: boolean
  }
  session: {
    cookie_name: string
    job_token_header: string
    ttl_seconds: number
  }
  operations: ToolboxOperationSpec[]
  limits: {
    pdf: PdfLimits
    cad: CadLimits
    invoice: InvoiceLimits
  }
}

export type JobStatus =
  | 'waiting'
  | 'upload_ready'
  | 'processing'
  | 'ready'
  | 'failed'
  | 'cancelled'
  | 'expired'
  | 'cleaned'

export interface JobResultSummary {
  output_mime: string
  output_extension: string
  output_bytes: number
  input_bytes: number
  page_count: number | null
  compression_reduced?: boolean
}

export interface ToolboxJob {
  job_id: string
  job_token?: string
  operation: PdfOperationCode
  status: JobStatus
  queue_position: number | null
  created_at: string
  wait_deadline_at?: string | null
  upload_deadline_at?: string | null
  result_expires_at?: string | null
  max_deadline_at?: string | null
  result?: JobResultSummary | null
  error?: { code: string; message: string } | null
}

export class ToolboxApiError extends Error {
  status: number
  code: string

  constructor(status: number, code: string, message: string) {
    super(message)
    this.name = 'ToolboxApiError'
    this.status = status
    this.code = code
  }
}

/** 默认兜底配额（仅在 /capabilities 暂不可达时供 CAD 与发票本机限额校验使用）。 */
export const FALLBACK_CAPABILITIES: ToolboxCapabilities = {
  service: {
    pdf_available: false,
    pdf_unavailable_reason: '未能连接内网 PDF 服务，CAD 看图与发票打印仍可在本机使用。',
    cleanup_degraded: false,
  },
  session: {
    cookie_name: 'si_tb_sid',
    job_token_header: JOB_TOKEN_HEADER,
    ttl_seconds: 3600,
  },
  operations: [
    { code: 'merge', label: '合并 PDF', input_kind: 'pdf', min_files: 2, max_files: 30, modifies_pdf: true, uses_password: false, output_kind: 'pdf' },
    { code: 'rearrange', label: '提取与重排页面', input_kind: 'pdf', min_files: 1, max_files: 1, modifies_pdf: true, uses_password: false, output_kind: 'pdf' },
    { code: 'remove_pages', label: '删除页面', input_kind: 'pdf', min_files: 1, max_files: 1, modifies_pdf: true, uses_password: false, output_kind: 'pdf' },
    { code: 'rotate', label: '整份旋转', input_kind: 'pdf', min_files: 1, max_files: 1, modifies_pdf: true, uses_password: false, output_kind: 'pdf' },
    { code: 'split_pages', label: '按分割点拆分', input_kind: 'pdf', min_files: 1, max_files: 1, modifies_pdf: true, uses_password: false, output_kind: 'zip' },
    { code: 'split_by_count', label: '按每份页数拆分', input_kind: 'pdf', min_files: 1, max_files: 1, modifies_pdf: true, uses_password: false, output_kind: 'zip' },
    { code: 'compress', label: '压缩 PDF', input_kind: 'pdf', min_files: 1, max_files: 1, modifies_pdf: true, uses_password: false, output_kind: 'pdf' },
    { code: 'watermark', label: '添加水印', input_kind: 'pdf_optional_image', min_files: 1, max_files: 2, modifies_pdf: true, uses_password: false, output_kind: 'pdf' },
    { code: 'add_password', label: 'PDF 加密', input_kind: 'pdf', min_files: 1, max_files: 1, modifies_pdf: true, uses_password: true, output_kind: 'pdf' },
    { code: 'remove_password', label: 'PDF 解密', input_kind: 'pdf', min_files: 1, max_files: 1, modifies_pdf: true, uses_password: true, output_kind: 'pdf' },
    { code: 'pdf_to_img', label: 'PDF 转图片', input_kind: 'pdf', min_files: 1, max_files: 1, modifies_pdf: false, uses_password: false, output_kind: 'image_or_zip' },
    { code: 'img_to_pdf', label: '图片转 PDF', input_kind: 'image', min_files: 1, max_files: 30, modifies_pdf: false, uses_password: false, output_kind: 'pdf' },
  ],
  limits: {
    pdf: {
      max_jobs_per_session: 1,
      max_jobs_per_ip: 2,
      ip_requests_per_minute: 6,
      ip_bytes_per_10min: 300 * 1024 * 1024,
      global_active_slots: 1,
      global_waiting_slots: 4,
      max_wait_seconds: 90,
      upload_window_seconds: 60,
      max_single_file_bytes: 30 * 1024 * 1024,
      max_batch_files: 30,
      max_batch_bytes: 100 * 1024 * 1024,
      max_batch_pages: 200,
      max_output_bytes: 100 * 1024 * 1024,
      max_single_image_pixels: 24_000_000,
      max_total_image_pixels: 100_000_000,
      process_timeout_seconds: 180,
      result_ttl_seconds: 180,
      max_job_lifetime_seconds: 900,
    },
    cad: {
      max_files: 1,
      max_file_bytes: 15 * 1024 * 1024,
      accepted_extensions: ['.dwg', '.dxf'],
    },
    invoice: {
      max_single_bytes: 20 * 1024 * 1024,
      max_files: 100,
      max_total_bytes: 200 * 1024 * 1024,
      accepted_extensions: ['.pdf', '.ofd', '.xml', '.jpg', '.jpeg', '.png'],
    },
  },
}

async function parseError(res: Response): Promise<ToolboxApiError> {
  try {
    const body = await res.json()
    if (body?.error?.code || body?.error?.message) {
      return new ToolboxApiError(
        res.status,
        String(body.error.code || 'request_failed'),
        String(body.error.message || '请求未能完成，请稍后重试。'),
      )
    }
  } catch {
    /* 非 JSON 错误体 */
  }
  return new ToolboxApiError(res.status, 'http_error', `服务响应异常（${res.status}），请稍后重试。`)
}

export async function fetchCapabilities(signal?: AbortSignal): Promise<ToolboxCapabilities> {
  const res = await fetch(`${TOOLBOX_API_PREFIX}/capabilities`, {
    method: 'GET',
    credentials: 'same-origin',
    cache: 'no-store',
    signal,
  })
  if (!res.ok) throw await parseError(res)
  return (await res.json()) as ToolboxCapabilities
}

export async function createPdfJob(
  payload: { operation: PdfOperationCode; file_count: number; total_bytes_estimate: number },
  signal?: AbortSignal,
): Promise<ToolboxJob> {
  const res = await fetch(`${TOOLBOX_API_PREFIX}/jobs`, {
    method: 'POST',
    credentials: 'same-origin',
    cache: 'no-store',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
    signal,
  })
  if (!res.ok) throw await parseError(res)
  return (await res.json()) as ToolboxJob
}

export async function uploadPdfJobInput(
  jobId: string,
  jobToken: string,
  files: readonly File[],
  params: Record<string, unknown>,
  secrets?: { password?: string; owner_password?: string },
  signal?: AbortSignal,
): Promise<ToolboxJob> {
  const form = new FormData()
  for (const file of files) {
    form.append('files', file, file.name)
  }
  form.append('params', JSON.stringify(params))
  if (secrets?.password) form.append('password', secrets.password)
  if (secrets?.owner_password) form.append('owner_password', secrets.owner_password)

  const res = await fetch(`${TOOLBOX_API_PREFIX}/jobs/${encodeURIComponent(jobId)}/input`, {
    method: 'POST',
    credentials: 'same-origin',
    cache: 'no-store',
    headers: { [JOB_TOKEN_HEADER]: jobToken },
    body: form,
    signal,
  })
  if (!res.ok) throw await parseError(res)
  return (await res.json()) as ToolboxJob
}

export async function getPdfJob(jobId: string, jobToken: string, signal?: AbortSignal): Promise<ToolboxJob> {
  const res = await fetch(`${TOOLBOX_API_PREFIX}/jobs/${encodeURIComponent(jobId)}`, {
    method: 'GET',
    credentials: 'same-origin',
    cache: 'no-store',
    headers: { [JOB_TOKEN_HEADER]: jobToken },
    signal,
  })
  if (!res.ok) throw await parseError(res)
  return (await res.json()) as ToolboxJob
}

export async function downloadPdfJobResult(
  jobId: string,
  jobToken: string,
  signal?: AbortSignal,
): Promise<{ blob: Blob; filename: string }> {
  const res = await fetch(`${TOOLBOX_API_PREFIX}/jobs/${encodeURIComponent(jobId)}/result`, {
    method: 'GET',
    credentials: 'same-origin',
    cache: 'no-store',
    headers: { [JOB_TOKEN_HEADER]: jobToken },
    signal,
  })
  if (!res.ok) throw await parseError(res)
  const disp = res.headers.get('content-disposition') || ''
  const match = disp.match(/filename="([^"]+)"/i)
  const filename = match?.[1] || `toolbox-result-${jobId.slice(0, 8)}.bin`
  const blob = await res.blob()
  return { blob, filename }
}

export async function cancelPdfJob(jobId: string, jobToken: string): Promise<ToolboxJob | null> {
  const res = await fetch(`${TOOLBOX_API_PREFIX}/jobs/${encodeURIComponent(jobId)}`, {
    method: 'DELETE',
    credentials: 'same-origin',
    cache: 'no-store',
    headers: { [JOB_TOKEN_HEADER]: jobToken },
  })
  if (res.status === 404) return null
  if (!res.ok) throw await parseError(res)
  return (await res.json()) as ToolboxJob
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}
