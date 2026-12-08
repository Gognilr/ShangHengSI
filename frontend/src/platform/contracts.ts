/** 商衡SI 平台适配层最小类型化契约（V39-A-01 / V39Q-15）。
 *
 * 业务页面禁止直接检测 Tauri 全局对象或调用底层 IPC，统一通过本契约访问桌面原生能力。
 */

export interface DesktopAppInfo {
  version: string
  identifier: string
}

export interface DesktopServerInfo {
  serverUrl: string
  origin: string
  certSha256: string
  isDefault: boolean
}

export interface PlatformDeviceSession {
  /** 登录成功后将 60 秒一次性 bindCode 交给 Rust 后台换取并持久化设备令牌（令牌绝不经过 JS）。 */
  bindAfterLogin(bindCode: string): Promise<boolean>
  /** WebView2 401 时向 Rust 请求 60 秒一次性 resume-ticket，用于同源 POST 恢复 Cookie。 */
  requestResumeTicket(): Promise<string | null>
  /** 退出登录或本机被踢出时清理本地 DPAPI 设备凭据。 */
  clearLocalCredential(): Promise<void>
}

export interface PlatformApp {
  getAppInfo(): Promise<DesktopAppInfo | null>
  getServerInfo(): Promise<DesktopServerInfo | null>
  /** 打开独立本地可信“服务器设置 / 切换服务器”小窗。 */
  openServerSettings(): Promise<void>
}

export interface PlatformAdapter {
  readonly isDesktop: boolean
  readonly deviceSession: PlatformDeviceSession
  readonly app: PlatformApp
}
