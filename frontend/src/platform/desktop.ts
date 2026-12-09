import type {
  BoundOriginal, StorageMode,
  BusyGuardKind,
  InvoiceWatchState,
  DesktopAppInfo,
  DesktopNotifyPayload,
  DesktopSaveResult,
  DesktopServerInfo,
  DesktopUpdateCheckResult,
  PlatformAdapter,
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

function acquireDesktopBusyGuard(kind: BusyGuardKind): () => void {
  const token = `${kind}-${++busyGuardSeq}-${Date.now().toString(36)}`
  let released = false
  void invokeDesktop<number>('desktop_set_busy_guard', { token, kind, active: true }).catch(() => {})
  return () => {
    if (released) return
    released = true
    void invokeDesktop<number>('desktop_set_busy_guard', { token, kind, active: false }).catch(() => {})
  }
}

function listenEvent(name: string, handler: (payload: unknown) => void): () => void {
  const ipc = getTauriInternals()
  if (!ipc?.transformCallback) return () => {}
  let disposed = false, eventId: number | null = null
  const cb = ipc.transformCallback((event: unknown) => { if (!disposed) handler((event as { payload?: unknown })?.payload) })
  const off = (id: number) => void ipc.invoke('plugin:event|unlisten', { event: name, eventId: id }).catch(() => {})
  void ipc.invoke<number>('plugin:event|listen', { event: name, target: { kind: 'Any' }, handler: cb })
    .then(id => { if (disposed) off(id); else eventId = id }).catch(() => {})
  return () => { disposed = true; if (eventId !== null) off(eventId) }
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
    takeNotification: ownerId => invokeDesktop<string | null>('desktop_invoice_take_notification', { ownerId }),
    onWake: handler => listenEvent('desktop:invoice-wake', handler),
    status: ownerId => invokeDesktop<InvoiceWatchState>('desktop_invoice_status', { ownerId }),
    bind: (ownerId, recursive) => invokeDesktop<InvoiceWatchState>('desktop_invoice_bind', { ownerId, recursive }),
    pause: (ownerId, paused) => invokeDesktop<InvoiceWatchState>('desktop_invoice_pause', { ownerId, paused }),
  },
  deviceSession: {
    async bindAfterLogin(bindCode: string) {
      try {
        return await invokeDesktop<boolean>('desktop_bind_device', { bindCode })
      } catch {
        return false
      }
    },
    async requestResumeTicket() {
      try {
        return await invokeDesktop<string | null>('desktop_request_resume_ticket')
      } catch {
        return null
      }
    },
    async clearLocalCredential() {
      try {
        await invokeDesktop<void>('desktop_clear_device_credential')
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
    async saveBlob(blob: Blob, filename: string): Promise<DesktopSaveResult> {
      const release = acquireDesktopBusyGuard('download')
      try {
        const bytes = new Uint8Array(await blob.arrayBuffer())
        const res = await invokeDesktop<{ status: 'saved' | 'cancelled'; fileName?: string }>(
          'desktop_save_file',
          bytes,
          { headers: { 'x-si-filename': encodeURIComponent(filename) } },
        )
        return { status: res.status, fileName: res.fileName }
      } catch {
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
  },
  lifecycle: {
    acquireBusyGuard: acquireDesktopBusyGuard,
    reportRoute(route: string) {
      if (!route || !route.startsWith('/') || route.startsWith('/login')) return
      void invokeDesktop<void>('desktop_report_route', { route }).catch(() => {})
    },
  },
}
