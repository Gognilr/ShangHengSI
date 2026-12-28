import type {
  AssistConfirmInviteParams,
  AssistConfirmInviteResult,
  BoundOriginal, StorageMode,
  BusyGuardKind,
  DesktopAssistStatus,
  InvoiceWatchState,
  DesktopAppInfo,
  DesktopNotifyPayload,
  DesktopSaveResult,
  DesktopServerInfo,
  DesktopUpdateCheckResult,
  PdfPrintOptions,
  PdfPrintResult,
  PlatformAdapter, OriginalSaveTarget,
  PrintersState,
} from './contracts'

interface TauriInvokeOptions {
  headers?: Record<string, string>
}

interface TauriInternals {
  invoke<T = unknown>(
    cmd: string,
    args?: Record<string, unknown> | Uint8Array | ArrayBuffer,
    options?: TauriInvokeOptions,
  ): Promise<T>
  transformCallback?: (callback: (payload: unknown) => void, once?: boolean) => number
}

function getTauriInternals(): TauriInternals | null {
  if (typeof window === 'undefined') return null
  const internals = (window as unknown as { __TAURI_INTERNALS__?: TauriInternals }).__TAURI_INTERNALS__
  return internals && typeof internals.invoke === 'function' ? internals : null
}

export function isDesktopRuntime(): boolean {
  return getTauriInternals() !== null
}

async function invokeDesktop<T>(
  cmd: string,
  args?: Record<string, unknown> | Uint8Array | ArrayBuffer,
  options?: TauriInvokeOptions,
): Promise<T> {
  const internals = getTauriInternals()
  if (!internals) throw new Error('当前非商衡桌面客户端环境')
  return internals.invoke<T>(cmd, args, options)
}

let busyGuardSeq = 0
const busyTokens = new Set<string>()
let freezeNonce: string | null = null

function acquireDesktopBusyGuard(kind: BusyGuardKind): () => void {
  if (freezeNonce) throw new Error('客户端正在准备更新，请稍后重试')
  const token = `${kind}-${++busyGuardSeq}-${Date.now().toString(36)}`
  busyTokens.add(token) // JS is authoritative even while native guard IPC is still in flight.
  let released = false
  void invokeDesktop<number>('desktop_set_busy_guard', { token, kind, active: true }).catch(() => {})
  return () => {
    if (released) return
    released = true
    busyTokens.delete(token)
    void invokeDesktop<number>('desktop_set_busy_guard', { token, kind, active: false }).catch(() => {})
  }
}

function listenEvent(name: string, handler: (payload: unknown) => void, ready?: () => void): () => void {
  const ipc = getTauriInternals()
  if (!ipc?.transformCallback) return () => {}
  let disposed = false, eventId: number | null = null
  const cb = ipc.transformCallback((event: unknown) => { if (!disposed) handler((event as { payload?: unknown })?.payload) })
  const off = (id: number) => void ipc.invoke('plugin:event|unlisten', { event: name, eventId: id }).catch(() => {})
  void ipc.invoke<number>('plugin:event|listen', { event: name, target: { kind: 'Any' }, handler: cb })
    .then(id => { if (disposed) off(id); else { eventId = id; ready?.() } }).catch(() => {})
  return () => { disposed = true; if (eventId !== null) off(eventId) }
}

/** A positive ACK is a lease: never start work or replay a stale request while native checks the queue. */
function listenForUpdateGate(): () => void {
  const body = document.body
  const finalNonces = new Set<string>() // bounded; nonce values are not data or credentials
  let focus: HTMLElement | null = null, stopAsk: (() => void) | undefined
  const valid = (n: unknown): n is string => typeof n === 'string' && /^[a-f0-9]{32}$/.test(n)
  const capture = (e: Event) => {
    if (freezeNonce) { e.preventDefault(); e.stopImmediatePropagation() }
  }
  const events = ['beforeinput','keydown','keyup','pointerdown','pointerup','click','paste','cut','drop','submit','compositionstart']
  for (const name of events) window.addEventListener(name, capture, true)
  const forget = (n: string) => {
    finalNonces.add(n)
    if (finalNonces.size > 32) finalNonces.delete(finalNonces.values().next().value!)
  }
  const release = (n: unknown) => {
    if (!valid(n)) return
    forget(n)
    if (freezeNonce !== n) return
    freezeNonce = null
    body.inert = false
    if (focus?.isConnected) focus.focus({preventScroll:true})
    focus = null
  }
  // Resume must be registered before accepting a lease (including partially unavailable runtimes).
  const stopResume = listenEvent('desktop:update-resume', release, () => {
    stopAsk = listenEvent('desktop:update-quiesce', n => {
      if (!valid(n) || n === freezeNonce || finalNonces.has(n)) return
      // 仅检查真实业务忙态守卫（录音/上传/下载/未保存草稿）与阻塞弹窗，不再因窗口失焦、最小化或普通筛选/密码输入误拦截。
      const ready = !freezeNonce && busyTokens.size === 0 && !body.inert && !document.querySelector('dialog[open]')
      if (ready) {
        focus = document.activeElement instanceof HTMLElement ? document.activeElement : null
        freezeNonce = n
        body.inert = true // Includes overlays teleported outside #app.
      } else forget(n)
      void invokeDesktop<void>('desktop_update_ack', { nonce:n, ready }).catch(() => release(n))
    })
  })
  return () => {
    stopAsk?.(); stopResume()
    if (freezeNonce) release(freezeNonce)
    for (const name of events) window.removeEventListener(name, capture, true)
  }
}

/** 商衡正式桌面客户端（Tauri 2 同源 WebView2）平台适配实现。 */
export const desktopPlatform: PlatformAdapter = {
  isDesktop: true,
  originals: {
    preference: (ownerId, mode) => invokeDesktop<{mode: StorageMode}>('desktop_binding_preference', { ownerId, mode }),
    upload: async (ownerId, conversationId, prevFileId) => {
      const done = acquireDesktopBusyGuard('upload')
      try { return await invokeDesktop<BoundOriginal>('desktop_binding_upload', { ownerId, conversationId, prevFileId }) } finally { done() }
    },
    action: async (ownerId, conversationId, fileId, expectedSha256, action) => {
      const done = action === 'restore' || action === 'rebind' ? acquireDesktopBusyGuard('upload') : () => {}
      try { return await invokeDesktop<BoundOriginal>('desktop_binding_action', { ownerId, conversationId, fileId, expectedSha256, action }) } finally { done() }
    },
  },
  invoiceFolder: {
    ledger: (ownerId, offset) => invokeDesktop<import('@/api/invoiceFolder').LedgerPage>('desktop_invoice_ledger', { ownerId, offset }),
    takeNotification: ownerId => invokeDesktop<string | null>('desktop_invoice_take_notification', { ownerId }),
    onWake: handler => listenEvent('desktop:invoice-wake', handler),
    status: ownerId => invokeDesktop<InvoiceWatchState>('desktop_invoice_status', { ownerId }),
    bind: (ownerId, recursive) => invokeDesktop<InvoiceWatchState>('desktop_invoice_bind', { ownerId, recursive }),
    pause: (ownerId, paused) => invokeDesktop<InvoiceWatchState>('desktop_invoice_pause', { ownerId, paused }),
  },
  assist: {
    async getStatus(): Promise<DesktopAssistStatus> {
      try {
        return await invokeDesktop<DesktopAssistStatus>('desktop_assist_status')
      } catch {
        return {
          supported: false,
          componentReady: false,
          unavailableReason: '当前桌面端暂未启用远程协助能力',
        }
      }
    },
    async confirmInvite(params: AssistConfirmInviteParams): Promise<AssistConfirmInviteResult> {
      return await invokeDesktop<AssistConfirmInviteResult>('desktop_assist_confirm_invite', {
        targetDeviceSessionId: params.targetDeviceSessionId,
        requestedMode: params.requestedMode,
        reasonCategory: params.reasonCategory,
      })
    },
    async endSession(sessionId: string, reason?: string): Promise<void> {
      await invokeDesktop<void>('desktop_assist_end_session', { sessionId, reason })
    },
    onStateChanged(handler: (status: DesktopAssistStatus) => void) {
      return listenEvent('desktop:assist-state', (payload: unknown) => {
        if (payload && typeof payload === 'object' && 'supported' in payload) {
          handler(payload as DesktopAssistStatus)
        }
      })
    },
  },
  deviceSession: {
    async bindAfterLogin(bindCode: string, keepLogin: boolean) {
      try {
        return await invokeDesktop<boolean>('desktop_bind_device', { bindCode, keepLogin })
      } catch {
        return false
      }
    },
    requestResumeTicket: () => invokeDesktop<string | null>('desktop_request_resume_ticket'),
    setLoginState: loggedIn => invokeDesktop<boolean | null>('desktop_set_login_state', { loggedIn }).catch(() => null),
    async clearLocalCredential(keepLogin?: boolean) {
      try {
        await invokeDesktop<void>('desktop_clear_device_credential', { keepLogin })
      } catch {
        // 清理失败不影响退出流程
      }
    },
  },
  app: {
    async getAppInfo() {
      try {
        return await invokeDesktop<DesktopAppInfo>('desktop_get_app_info')
      } catch {
        return null
      }
    },
    async getServerInfo() {
      try {
        return await invokeDesktop<DesktopServerInfo>('desktop_get_server_info')
      } catch {
        return null
      }
    },
    async openServerSettings() {
      await invokeDesktop<void>('desktop_open_server_settings')
    },
    async getAutostart() {
      try {
        return await invokeDesktop<boolean>('desktop_get_autostart')
      } catch {
        return false
      }
    },
    async setAutostart(enabled: boolean) {
      return await invokeDesktop<boolean>('desktop_set_autostart', { enabled })
    },
  },
  file: {
    async saveBlob(blob: Blob, filename: string, newOnly = false, beside?: OriginalSaveTarget): Promise<DesktopSaveResult> {
      const release = acquireDesktopBusyGuard('download')
      try {
        const bytes = new Uint8Array(await blob.arrayBuffer())
        const headers: Record<string, string> = { 'x-si-filename': encodeURIComponent(filename) }
        if (beside) Object.assign(headers, {
          'x-si-owner': beside.ownerId, 'x-si-conversation': beside.sessionId,
          'x-si-file': beside.fileId, 'x-si-sha256': beside.sha256,
        })
        const res = await invokeDesktop<{ status: 'saved' | 'cancelled'; fileName?: string }>(
          beside ? 'desktop_save_beside_original' : newOnly ? 'desktop_save_new_file' : 'desktop_save_file',
          bytes,
          { headers },
        )
        return { status: res.status, fileName: res.fileName }
      } catch (cause) {
        if (newOnly) {
          const message = String(cause)
          if (beside && /无法确认原件目录|写入原件目录失败|同名文件过多|not found|not allowed|unknown command|not permitted/i.test(message)) {
            throw new Error('无法自动保存到原文件目录。请取消勾选，然后选择保存位置。')
          }
          if (/not found|not allowed|unknown command|not permitted/i.test(message)) {
            throw new Error('当前桌面客户端不支持安全另存。请更新客户端，或在浏览器打开本次审核下载新稿。')
          }
          // 不把原生异常中的本机路径泄露给业务页面。
          throw new Error(message.includes('目标已存在') ? '目标已存在，请另选新文件名；原文件未覆盖。' : '本机未确认保存成功，请检查权限和剩余空间后重试。')
        }
        return { status: 'unsupported' }
      } finally {
        release()
      }
    },
  },
  print: {
    async printCurrentPage() {
      try {
        await invokeDesktop<void>('desktop_print_window')
      } catch {
        window.print()
      }
    },
    async listPrinters(): Promise<PrintersState> {
      try {
        return await invokeDesktop<PrintersState>('desktop_list_printers')
      } catch {
        return { printers: [], defaultPrinter: null, pdfiumAvailable: false }
      }
    },
    async printPdf(blob: Blob, options: PdfPrintOptions): Promise<PdfPrintResult> {
      const release = acquireDesktopBusyGuard('download')
      try {
        const bytes = new Uint8Array(await blob.arrayBuffer())
        let binary = ''
        const chunk = 0x8000
        for (let i = 0; i < bytes.length; i += chunk) {
          binary += String.fromCharCode(...bytes.subarray(i, i + chunk))
        }
        const pdfBase64 = btoa(binary)
        return await invokeDesktop<PdfPrintResult>('desktop_print_pdf', { pdfBase64, options })
      } finally {
        release()
      }
    },
  },
  window: {
    async openUrl(url: string) {
      await invokeDesktop<void>('desktop_open_url', { url })
    },
  },
  notify: {
    async send(payload: DesktopNotifyPayload) {
      try {
        await invokeDesktop<void>('desktop_notify', { payload })
      } catch {
        // 通知失败不阻断业务主流程
      }
    },
    onNavigate(handler: (route: string) => void) {
      return listenEvent('desktop:navigate', (payload: unknown) => {
        if (typeof payload === 'string' && payload.startsWith('/') && !payload.startsWith('//')) handler(payload)
      })
    },
  },
  updater: {
    async check(): Promise<DesktopUpdateCheckResult> {
      try {
        return await invokeDesktop<DesktopUpdateCheckResult>('desktop_check_update')
      } catch (err) {
        return {
          status: 'error',
          currentVersion: '',
          message: err instanceof Error ? err.message : '检查更新失败',
        }
      }
    },
    async installAndRestart(): Promise<string> {
      return await invokeDesktop<string>('desktop_install_update')
    },
    onAvailable(handler: (result: DesktopUpdateCheckResult) => void) {
      return listenEvent('desktop:update-available', (payload: unknown) => {
        if (payload && typeof payload === 'object' && 'status' in payload) {
          handler(payload as DesktopUpdateCheckResult)
        }
      })
    },
    onCheckRequested(handler: () => void) {
      return listenEvent('desktop:update-check', () => handler())
    },
    pickRelease: () => invokeDesktop('desktop_release_pick'),
    publishRelease: ticket => invokeDesktop('desktop_release_publish', { ticket }),
  },
  lifecycle: {
    acquireBusyGuard: acquireDesktopBusyGuard,
    watchUpdateGate: listenForUpdateGate,
    reportRoute(route: string) {
      if (!route || !route.startsWith('/') || route.startsWith('/login')) return
      void invokeDesktop<void>('desktop_report_route', { route }).catch(() => {})
    },
  },
}
