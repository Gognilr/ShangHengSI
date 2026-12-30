/**
 * 商衡 SI 免登录办公工具箱 API 客户端（固定前缀 /api/toolbox/v1，v2 能力协商）。
 *
 * 隔离约束：
 * - 仅请求同源 /api/toolbox/v1/*，绝不发送主站 Authorization 头或访问主站接口；
 * - 匿名短会话 Cookie (si_tb_sid) 由浏览器同源自动携带；
 * - 一次性任务凭据 job_token 与口令仅驻留页面内存，绝不写入 URL、localStorage 或 sessionStorage；
 * - 上传文件时用序号与受支持扩展名替代原始文件名，不向服务端泄露原始文件名。
 */

export const TOOLBOX_API_PREFIX = '/api/toolbox/v1'
export const JOB_TOKEN_HEADER = 'X-Toolbox-Job-Token'

export type EngineName = 'pdf' | 'office' | 'ocr' | 'mixed'

export type OperationCode =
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
  | 'page_numbers'
  | 'n_up'
  | 'normalize_size'
  | 'crop'
  | 'remove_blank'
  | 'extract_images'
  | 'overlay'
  | 'metadata'
  | 'flatten'
  | 'pdf_text'
  | 'word_pdf'
  | 'excel_pdf'
  | 'slides_pdf'
  | 'doc_docx'
  | 'xls_xlsx'
  | 'office_batch'
  | 'mixed_merge'
  | 'ocr_text'
  | 'searchable_pdf'
  | 'to_docx'
  | 'to_xlsx'
  | 'text_batch'

export interface EngineStatus {
  installed: boolean
  available: boolean
  reason: string | null
}

export type OperationAvailability = 'available' | 'conditional' | 'unavailable' | 'uninstalled'

export interface ToolboxOperationSpec {
  code: OperationCode
  label: string
  engine: EngineName
  available: boolean
  availability?: OperationAvailability
  reason: string | null
  partial_reason?: string | null
  available_extensions?: string[]
  conditional_engines?: string[]
  input_kind: string
  accepted_extensions: string[]
  min_files: number
  max_files: number
  modifies_pdf: boolean
  uses_password: boolean
  output_kind: 'pdf' | 'zip' | 'image_or_zip' | 'txt' | 'docx' | 'xlsx'
  default_params?: Record<string, unknown>
  options?: Record<string, unknown>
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

export interface OcrLimits {
  max_pages: number
  max_batch_files: number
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
  api_version?: number
  service: {
    pdf_available: boolean
    pdf_unavailable_reason: string | null
    cleanup_degraded: boolean
  }
  engines: {
    pdf: EngineStatus
    office: EngineStatus
    ocr: EngineStatus
  }
  session: {
    cookie_name: string
    job_token_header: string
    ttl_seconds: number
  }
  operations: ToolboxOperationSpec[]
  limits: {
    pdf: PdfLimits
    ocr?: OcrLimits
    cad: CadLimits
    invoice: InvoiceLimits
  }
}

export type JobStatus =
  | 'waiting'
  | 'upload_ready'
  | 'processing'
  | 'cancelling'
  | 'cleanup_failed'
  | 'ready'
  | 'failed'
  | 'cancelled'
  | 'expired'
  | 'cleaned'

export interface JobWarning {
  code: string
  message: string
  pages?: number[]
  file_index?: number
}

export interface JobResultSummary {
  output_mime: string
  output_extension: string
  output_bytes: number
  input_bytes: number
  page_count: number | null
  item_count?: number | null
  compression_reduced?: boolean
  warnings?: JobWarning[]
}

export interface JobErrorInfo {
  code: string
  message: string
  file_index?: number | null
  page_number?: number | null
}

export interface ToolboxJob {
  job_id: string
  job_token?: string
  operation: OperationCode
  status: JobStatus
  stage?: string
  cleanup_confirmed?: boolean
  queue_position: number | null
  created_at: string
  remaining_seconds?: number | null
  wait_deadline_at?: string | null
  upload_deadline_at?: string | null
  result_expires_at?: string | null
  max_deadline_at?: string | null
  result?: JobResultSummary | null
  error?: JobErrorInfo | null
}

export interface CancelJobResult {
  httpStatus: number
  job: ToolboxJob | null
  cleanupConfirmed: boolean
}

export class ToolboxApiError extends Error {
  status: number
  code: string
  fileIndex?: number | null
  pageNumber?: number | null

  constructor(
    status: number,
    code: string,
    message: string,
    fileIndex?: number | null,
    pageNumber?: number | null,
  ) {
    super(message)
    this.name = 'ToolboxApiError'
    this.status = status
    this.code = code
    this.fileIndex = fileIndex
    this.pageNumber = pageNumber
  }
}

/** 默认兜底配额（仅在 /capabilities 不可达时供 CAD 与发票本机限额校验使用）。 */
export const FALLBACK_CAPABILITIES: ToolboxCapabilities = {
  api_version: 2,
  service: {
    pdf_available: false,
    pdf_unavailable_reason: '未能连接内网处理服务，CAD 看图与发票打印仍可在本机使用。',
    cleanup_degraded: false,
  },
  engines: {
    pdf: {
      installed: true,
      available: false,
      reason: '未能连接内网 PDF 处理服务，CAD 看图与发票打印仍可在本机使用。',
    },
    office: {
      installed: true,
      available: false,
      reason: '未能连接内网 Office 转换服务，请稍后重试。',
    },
    ocr: {
      installed: true,
      available: false,
      reason: '未能连接内网识别服务，请稍后重试。',
    },
  },
  session: {
    cookie_name: 'si_tb_sid',
    job_token_header: JOB_TOKEN_HEADER,
    ttl_seconds: 3600,
  },
  operations: [],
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
    ocr: {
      max_pages: 30,
      max_batch_files: 20,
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

function safeExt(filename: string): string {
  const idx = filename.lastIndexOf('.')
  if (idx < 0) return '.bin'
  const raw = filename.slice(idx).toLowerCase()
  return /^\.[a-z0-9]{1,8}$/.test(raw) ? raw : '.bin'
}

/** 构造匿名顺序上传文件名（input_01.pdf），避免原始文件名离开浏览器。 */
export function buildAnonymousUploadName(file: File, index: number): string {
  const seq = String(index + 1).padStart(2, '0')
  return `input_${seq}${safeExt(file.name)}`
}

/** 根据原件名与任务名在浏览器本机生成可读下载文件名（不依赖服务端返回名）。 */
export function buildLocalOutputFilename(
  toolTitle: string,
  files: readonly File[],
  outputExt: string,
  multiLabel?: string,
): string {
  const ext = outputExt.startsWith('.') ? outputExt : `.${outputExt}`
  if (files.length === 1) {
    const stem = files[0].name.replace(/\.[^.]+$/, '') || '文档'
    return `${stem}_${toolTitle}${ext}`
  }
  if (multiLabel) return `${multiLabel}${ext}`
  return `${toolTitle}${ext}`
}

async function parseError(res: Response): Promise<ToolboxApiError> {
  try {
    const body = await res.json()
    if (body?.error?.code || body?.error?.message) {
      return new ToolboxApiError(
        res.status,
        String(body.error.code || 'request_failed'),
        String(body.error.message || '请求未能完成，请稍后重试。'),
        body.error.file_index ?? null,
        body.error.page_number ?? null,
      )
    }
  } catch {
    /* 非 JSON 错误体 */
  }
  return new ToolboxApiError(res.status, 'http_error', `服务响应异常（${res.status}），请稍后重试。`)
}

export async function fetchCapabilities(signal?: AbortSignal): Promise<ToolboxCapabilities> {
  const res = await fetch(`${TOOLBOX_API_PREFIX}/capabilities?api_version=2`, {
    method: 'GET',
    credentials: 'same-origin',
    cache: 'no-store',
    signal,
  })
  if (!res.ok) throw await parseError(res)
  const raw = (await res.json()) as Partial<ToolboxCapabilities>
  return {
    ...FALLBACK_CAPABILITIES,
    ...raw,
    service: { ...FALLBACK_CAPABILITIES.service, ...(raw.service || {}) },
    engines: {
      pdf: raw.engines?.pdf ?? {
        installed: true,
        available: !!raw.service?.pdf_available,
        reason: raw.service?.pdf_unavailable_reason ?? null,
      },
      office: raw.engines?.office ?? { installed: false, available: false, reason: 'Office 转换服务未启用。' },
      ocr: raw.engines?.ocr ?? { installed: false, available: false, reason: '识别服务未启用。' },
    },
    limits: {
      pdf: { ...FALLBACK_CAPABILITIES.limits.pdf, ...(raw.limits?.pdf || {}) },
      ocr: { ...FALLBACK_CAPABILITIES.limits.ocr!, ...(raw.limits?.ocr || {}) },
      cad: { ...FALLBACK_CAPABILITIES.limits.cad, ...(raw.limits?.cad || {}) },
      invoice: { ...FALLBACK_CAPABILITIES.limits.invoice, ...(raw.limits?.invoice || {}) },
    },
    operations: raw.operations ?? [],
  }
}

export async function createJob(
  payload: {
    operation: OperationCode
    file_count: number
    total_bytes_estimate: number
    input_kinds?: string[]
  },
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

export async function uploadJobInput(
  jobId: string,
  jobToken: string,
  files: readonly File[],
  params: Record<string, unknown>,
  secrets?: { password?: string; owner_password?: string },
  signal?: AbortSignal,
): Promise<ToolboxJob> {
  const form = new FormData()
  files.forEach((file, idx) => {
    form.append('files', file, buildAnonymousUploadName(file, idx))
  })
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

export async function getJob(jobId: string, jobToken: string, signal?: AbortSignal): Promise<ToolboxJob> {
  const res = await fetch(`${TOOLBOX_API_PREFIX}/jobs/${encodeURIComponent(jobId)}`, {
    method: 'GET',
    credentials: 'same-origin',
    cache: 'no-store',
    headers: { [JOB_TOKEN_HEADER]: jobToken },
    signal,
  })
  if (res.status !== 200) throw await parseError(res)
  return (await res.json()) as ToolboxJob
}

export function isCleanupConfirmed(jobId: string, job: ToolboxJob): boolean {
  return job.job_id === jobId && job.cleanup_confirmed === true &&
    ['cancelled', 'expired', 'failed', 'cleaned'].includes(job.status)
}

export async function downloadJobResult(
  jobId: string,
  jobToken: string,
  signal?: AbortSignal,
): Promise<{ blob: Blob; filename: string; mime: string }> {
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
  const mime = res.headers.get('content-type') || 'application/octet-stream'
  const blob = await res.blob()
  return { blob, filename, mime }
}

/**
 * 取消或删除任务。
 * 严格区分服务端响应：
 * - 200：cleanup_confirmed === true 时才表示临时文件已确认清理；
 * - 202：status === 'cancelling' 且 cleanup_confirmed === false，调用方须继续轮询至终态；
 * - 503 cleanup_failed 或网络异常：抛出错误，调用方须保留任务凭据供重试；
 * - 404：不视作已清理证明，返回 cleanupConfirmed=false 交调用方按状态核实。
 */
export async function cancelJob(jobId: string, jobToken: string): Promise<CancelJobResult> {
  const res = await fetch(`${TOOLBOX_API_PREFIX}/jobs/${encodeURIComponent(jobId)}`, {
    method: 'DELETE',
    credentials: 'same-origin',
    cache: 'no-store',
    headers: { [JOB_TOKEN_HEADER]: jobToken },
  })
  if (res.status === 404) {
    return { httpStatus: 404, job: null, cleanupConfirmed: false }
  }
  if (!res.ok) throw await parseError(res)
  const job = (await res.json()) as ToolboxJob
  const cleanupConfirmed = res.status === 200 && isCleanupConfirmed(jobId, job)
  return { httpStatus: res.status, job, cleanupConfirmed }
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export function formatMinutesText(seconds?: number): string {
  const s = seconds && seconds > 0 ? seconds : 180
  if (s % 60 === 0) return `${Math.round(s / 60)} 分钟`
  return `${s} 秒`
}
