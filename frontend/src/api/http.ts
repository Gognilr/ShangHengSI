/**
 * 请求封装（SPEC 19.1）：前缀 /api/v1；修改类请求自动带 X-CSRF-Token；
 * 401 时清除登录状态并跳转登录页；错误统一为 ApiError（code / message 来自后端）。
 */
import { platform } from '@/platform'

export const API_PREFIX = '/api/v1'

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly data: unknown

  constructor(status: number, code: string, message: string, data?: unknown) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.data = data
  }
}

type Method = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'

interface Hooks {
  /** 收到 401（会话失效或未登录）。 */
  onUnauthorized: () => void
  /** 收到 403 PASSWORD_CHANGE_REQUIRED（须先修改密码）。 */
  onPasswordChangeRequired: () => void
}

let csrfToken = ''
let hooks: Hooks = { onUnauthorized: () => {}, onPasswordChangeRequired: () => {} }

export function setCsrfToken(token: string): void {
  csrfToken = token
}

export function setHttpHooks(next: Hooks): void {
  hooks = next
}

interface RequestOptions {
  body?: unknown
  raw?: Blob
  uploadOffset?: number
  encodedFileName?: string
  /** multipart 表单；浏览器自动生成 Content-Type 和分隔符，不能手动设置。 */
  form?: FormData
  query?: Record<string, string | number | string[] | undefined>
  /** 为 true 时 401 不触发全局跳转（用于登录请求和启动时探测登录状态）。 */
  silent401?: boolean
  /** 关闭标签页时仍须发出的请求（V31-U2 延迟删除），透传给 fetch。 */
  keepalive?: boolean
  signal?: AbortSignal
}

async function request<T>(method: Method, path: string, opts: RequestOptions = {},
  read: (res: Response) => Promise<T> = res => res.json()): Promise<T> {
  let url = API_PREFIX + path
  if (opts.query) {
    const params = new URLSearchParams()
    for (const [k, v] of Object.entries(opts.query)) {
      if (Array.isArray(v)) v.forEach(item => params.append(k, item))  // 列表参数重复键名（FastAPI list[str]）
      else if (v !== undefined && v !== '') params.set(k, String(v))
    }
    const qs = params.toString()
    if (qs) url += '?' + qs
  }

  const headers: Record<string, string> = { Accept: 'application/json' }
  if (opts.body !== undefined && !opts.form) headers['Content-Type'] = 'application/json'
  if (opts.raw) headers['Content-Type'] = 'application/octet-stream'
  if (opts.uploadOffset !== undefined) headers['X-Upload-Offset'] = String(opts.uploadOffset)
  if (opts.encodedFileName) headers['X-File-Name'] = opts.encodedFileName
  if (method !== 'GET' && csrfToken) headers['X-CSRF-Token'] = csrfToken

  const releaseUploadGuard = opts.form || opts.raw ? platform.lifecycle.acquireBusyGuard('upload') : null
  let res: Response
  try {
    res = await fetch(url, {
      method,
      headers,
      credentials: 'same-origin',
      keepalive: opts.keepalive,
      signal: opts.signal,
      body: opts.raw ?? opts.form ?? (opts.body !== undefined ? JSON.stringify(opts.body) : undefined),
    })
  } catch {
    releaseUploadGuard?.()
    throw new ApiError(0, 'NETWORK_ERROR', '无法连接服务器，请检查网络后重试')
  }
  try {
    if (res.ok) {
      if (res.status === 204) return undefined as T
      return await read(res)
    }

    let code = 'HTTP_ERROR'
    let message = `请求失败（${res.status}）`
    let responseData: unknown
    try {
      const data = (await res.json()) as { code?: string; message?: string }
      responseData = data
      if (data.code) code = data.code
      if (data.message) message = data.message
    } catch {
      // 响应不是 JSON（如网关错误页），保留默认说明
    }

    if (res.status === 401 && !opts.silent401) hooks.onUnauthorized()
    if (res.status === 403 && code === 'PASSWORD_CHANGE_REQUIRED') hooks.onPasswordChangeRequired()
    throw new ApiError(res.status, code, message, responseData)
  } finally {
    releaseUploadGuard?.()
  }
}

/** 取二进制响应（原件预览与导出下载）：带 Cookie、统一处理 401 和错误码，并持桌面端下载忙态守卫。 */
async function requestDownload(
  path: string,
  opts?: { method?: 'GET' | 'POST'; body?: unknown },
): Promise<{ blob: Blob; filename: string; headers: Headers }> {
  const releaseDownloadGuard = platform.lifecycle.acquireBusyGuard('download')
  try {
    const method = opts?.method ?? 'GET'
    const headers: Record<string, string> = {}
    if (opts?.body !== undefined) headers['Content-Type'] = 'application/json'
    if (method !== 'GET' && csrfToken) headers['X-CSRF-Token'] = csrfToken
    let res: Response
    try {
      res = await fetch(API_PREFIX + path, {
        method,
        headers,
        credentials: 'same-origin',
        body: opts?.body !== undefined ? JSON.stringify(opts.body) : undefined,
      })
    } catch {
      throw new ApiError(0, 'NETWORK_ERROR', '无法连接服务器，请检查网络后重试')
    }
    if (res.ok) {
      const disposition = res.headers.get('Content-Disposition') ?? ''
      const encoded = /filename\*=UTF-8''([^;]+)/i.exec(disposition)?.[1]
      const fallback = /filename="([^"]+)"/i.exec(disposition)?.[1] ?? 'report.docx'
      let filename = fallback
      try { if (encoded) filename = decodeURIComponent(encoded) } catch { /* 使用响应头中的回退文件名 */ }
      return { blob: await res.blob(), filename, headers: res.headers }
    }

    let code = 'HTTP_ERROR'
    let message = `请求失败（${res.status}）`
    try {
      const data = (await res.json()) as { code?: string; message?: string }
      if (data.code) code = data.code
      if (data.message) message = data.message
    } catch {
      // 响应不是 JSON，保留默认说明
    }
    if (res.status === 401) hooks.onUnauthorized()
    if (res.status === 403 && code === 'PASSWORD_CHANGE_REQUIRED') hooks.onPasswordChangeRequired()
    throw new ApiError(res.status, code, message)
  } finally {
    releaseDownloadGuard()
  }
}

/** 助手大文件上传；与普通请求共用 Cookie、CSRF 和会话失效处理，上传期间持桌面端忙态守卫。 */
export function postFormWithProgress<T>(path: string, form: FormData, onProgress: (loaded: number, total: number) => void): Promise<T> {
  const releaseUploadGuard = platform.lifecycle.acquireBusyGuard('upload')
  return new Promise<T>((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', API_PREFIX + path)
    xhr.withCredentials = true
    xhr.setRequestHeader('Accept', 'application/json')
    if (csrfToken) xhr.setRequestHeader('X-CSRF-Token', csrfToken)
    xhr.upload.onprogress = event => {
      if (event.lengthComputable) onProgress(event.loaded, event.total)
    }
    xhr.onerror = () => reject(new ApiError(0, 'NETWORK_ERROR', '无法连接服务器，请检查网络后重试'))
    xhr.onabort = xhr.onerror
    xhr.onload = () => {
      let data: { code?: string; message?: string } | undefined
      try { data = JSON.parse(xhr.responseText) } catch { /* 网关可能返回非 JSON 错误页。 */ }
      if (xhr.status >= 200 && xhr.status < 300) {
        if (xhr.status === 204) resolve(undefined as T)
        else if (data !== undefined) resolve(data as T)
        else reject(new ApiError(xhr.status, 'HTTP_ERROR', '服务器响应无法读取，请重试'))
        return
      }
      const code = data?.code ?? 'HTTP_ERROR'
      if (xhr.status === 401) hooks.onUnauthorized()
      if (xhr.status === 403 && code === 'PASSWORD_CHANGE_REQUIRED') hooks.onPasswordChangeRequired()
      reject(new ApiError(xhr.status, code, data?.message ?? `请求失败（${xhr.status}）`, data))
    }
    xhr.send(form)
  }).finally(() => {
    releaseUploadGuard()
  })
}

export const http = {
  postFormWithProgress,
  postRaw: <T>(path: string, file: File, asDraft = false) => request<T>('POST', path, {raw: file, encodedFileName: asDraft ? encodeURIComponent(file.name) : undefined}),
  getBlob: async (path: string) => (await requestDownload(path)).blob,
  getDownload: (path: string) => requestDownload(path),
  postDownload: (path: string, body?: unknown) => requestDownload(path, { method: 'POST', body }),
  get: <T>(path: string, query?: RequestOptions['query'], opts?: Pick<RequestOptions, 'silent401' | 'signal'>) =>
    request<T>('GET', path, { query, ...opts }),
  post: <T>(path: string, body?: unknown, opts?: Pick<RequestOptions, 'silent401'>) =>
    request<T>('POST', path, { body, ...opts }),
  postForm: <T>(path: string, form: FormData, signal?: AbortSignal) => request<T>('POST', path, { form, signal }),
  postFormBlob: (path: string, form: FormData, signal?: AbortSignal) =>
    request<Blob>('POST', path, { form, signal }, res => res.blob()),
  put: <T>(path: string, body?: unknown) => request<T>('PUT', path, { body }),
  putChunk: <T>(path: string, raw: Blob, uploadOffset: number, signal?: AbortSignal) => request<T>('PUT', path, {raw, uploadOffset, signal}),
  deleteConfirmed: <T>(path: string) => request<T>('DELETE', path, {body:{confirm:true}}),
  patch: <T>(path: string, body?: unknown) => request<T>('PATCH', path, { body }),
  delete: <T>(path: string, opts?: Pick<RequestOptions, 'keepalive' | 'silent401'>) => request<T>('DELETE', path, { ...opts }),
}
