import type { DesktopAppInfo, DesktopServerInfo, PlatformAdapter } from './contracts'

interface TauriInternals {
  invoke<T = unknown>(cmd: string, args?: Record<string, unknown>): Promise<T>
}

function getTauriInternals(): TauriInternals | null {
  if (typeof window === 'undefined') return null
  const internals = (window as unknown as { __TAURI_INTERNALS__?: TauriInternals }).__TAURI_INTERNALS__
  return internals && typeof internals.invoke === 'function' ? internals : null
}

export function isDesktopRuntime(): boolean {
  return getTauriInternals() !== null
}

async function invokeDesktop<T>(cmd: string, args?: Record<string, unknown>): Promise<T> {
  const internals = getTauriInternals()
  if (!internals) throw new Error('当前非商衡桌面客户端环境')
  return internals.invoke<T>(cmd, args)
}

/** 商衡正式桌面客户端（Tauri 2 同源 WebView2）平台适配实现。 */
export const desktopPlatform: PlatformAdapter = {
  isDesktop: true,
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
  },
}
