/** 商衡SI 平台适配层最小类型化契约（V39-A-01 / V39-A-02 / V39Q-15）。
 *
 * 业务页面禁止直接检测 Tauri 全局对象或调用底层 IPC，统一通过本契约访问桌面原生能力。
 */

export interface DesktopAppInfo {
  version: string
  identifier: string
  /** 企业离线包编译期停用应用内自动检查与更新入口。 */
  updatesDisabled?: boolean
}

export interface DesktopServerInfo {
  serverUrl: string
  origin: string
  certSha256: string
  isDefault: boolean
}

export interface OriginalSaveTarget {
  ownerId: string
  sessionId: string
  fileId: string
  sha256: string
}

export interface DesktopSaveResult {
  status: 'saved' | 'cancelled' | 'unsupported'
  fileName?: string
}

export interface DesktopNotifyPayload {
  title: string
  body: string
  route?: string
}

export type DesktopUpdateStatus =
  | 'up_to_date'
  | 'available'
  | 'incompatible'
  | 'unconfigured'
  | 'unsupported'
  | 'error'

export interface DesktopUpdateCheckResult {
  status: DesktopUpdateStatus
  currentVersion: string
  latestVersion?: string | null
  serverVersion?: string | null
  minServerVersion?: string | null
  minClientVersion?: string | null
  notes?: string | null
  packageSize?: number | null
  message: string
}

export interface PlatformDeviceSession {
  /** 登录成功后将 60 秒一次性 bindCode 交给 Rust 后台换取并持久化设备令牌（令牌绝不经过 JS）。 */
  bindAfterLogin(bindCode: string, keepLogin: boolean): Promise<boolean>
  /** WebView2 401 时向 Rust 请求 60 秒一次性 resume-ticket，用于同源 POST 恢复 Cookie。 */
  requestResumeTicket(): Promise<string | null>
  /** 同步原生菜单的登录状态，并读取当前凭据是否允许跨进程使用。 */
  setLoginState(loggedIn: boolean): Promise<boolean | null>
  /** 退出登录或本机被踢出时清理本地 DPAPI 设备凭据。 */
  clearLocalCredential(keepLogin?: boolean): Promise<void>
}

export interface PlatformApp {
  getAppInfo(): Promise<DesktopAppInfo | null>
  getServerInfo(): Promise<DesktopServerInfo | null>
  /** 打开独立本地可信“服务器设置 / 切换服务器”小窗。 */
  openServerSettings(): Promise<void>
  getAutostart(): Promise<boolean>
  setAutostart(enabled: boolean): Promise<boolean>
}

export interface PlatformFile {
  /** 桌面端弹出原生系统“另存为”对话框保存文件；Web 端返回 unsupported 交既有逻辑。 */
  saveBlob(blob: Blob, filename: string, newOnly?: boolean, beside?: OriginalSaveTarget): Promise<DesktopSaveResult>
}

export interface PrinterInfo {
  name: string
  isDefault: boolean
}

export interface PrintersState {
  printers: PrinterInfo[]
  defaultPrinter: string | null
  pdfiumAvailable: boolean
}

export interface PdfPrintOptions {
  printerName?: string | null
  copies: number
  duplex?: boolean
  collate?: boolean
  colorMode?: 'color' | 'grayscale' | 'bw'
  paperWidthMm: number
  paperHeightMm: number
  strictPaper?: boolean
  forceCustom?: boolean
  compatFlat?: boolean
}

export interface PdfPrintResult {
  success: boolean
  message: string
  warnings?: string | null
}

export interface PlatformPrint {
  /** 调起当前页面打印（桌面端走 WebView2 原生打印桥接，Web 端走 window.print）。 */
  printCurrentPage(): Promise<void>
  /** 获取本机可用打印机与 PDFium 原生打印引擎状态（Web 端返回空列表）。 */
  listPrinters(): Promise<PrintersState>
  /** 直接打印排好版的 PDF（桌面端走 PDFium 原生打印，Web 端走隐藏 iframe 内置 PDF 打印）。 */
  printPdf(blob: Blob, options: PdfPrintOptions): Promise<PdfPrintResult>
}

export interface PlatformWindow {
  /** 打开站内路径或外链（桌面端站内走受控同源子窗，仅 https:/http: 外链交系统浏览器）。 */
  openUrl(url: string): Promise<void>
}

export interface PlatformNotify {
  /** 发送原生桌面通知（桌面端 Rust 层强制脱敏票号与金额）。 */
  send(payload: DesktopNotifyPayload): Promise<void>
  /** 监听来自桌面通知/托盘的站内安全跳转事件（调用方须先校验登录态与权限）。 */
  onNavigate(handler: (route: string) => void): () => void
}

export interface PlatformUpdater {
  /** 通过内网独立签名更新通道检查当前电脑客户端是否有兼容新版本。 */
  check(): Promise<DesktopUpdateCheckResult>
  /** 下载并严格验签安装包，安全停止后台任务后拉起被动覆盖安装程序并自动重启。 */
  installAndRestart(): Promise<string>
  /** 监听后台静默巡检发现的新版本提醒事件（Web 端为空实现）。 */
  onAvailable(handler: (result: DesktopUpdateCheckResult) => void): () => void
  /** 监听托盘菜单触发的「检查更新」请求（Web 端为空实现）。 */
  onCheckRequested(handler: () => void): () => void
  pickRelease(): Promise<{ filename: string; version: string; sha256: string; size: number } | null>
  publishRelease(ticket: string): Promise<void>
}

export type BusyGuardKind = 'recording' | 'upload' | 'download' | 'editing'

export interface PlatformLifecycle {
  /** Watch the native foreground update handshake; the Web adapter never installs listeners. */
  watchUpdateGate(): () => void
  /** 注册前端活动忙态守卫（录音、上传、下载、确认页未保存编辑），返回幂等释放函数；活动期禁止挂起/销毁主窗口。 */
  acquireBusyGuard(kind: BusyGuardKind): () => void
  /** 向桌面端同步当前站内路由路径（仅驻留内存，用于长闲置销毁主窗口后点击托盘重建恢复）。 */
  reportRoute(route: string): void
}

/** 目录路径仅用于本机页面展示，绝不上传至公司服务器；原件字节与设备凭据永不进入 WebView。 */
export interface InvoiceWatchState {
  bound: boolean; paused: boolean; recursive: boolean; pending: number; state: string; root_path?: string | null
}
export interface PlatformInvoiceFolder {
  ledger(ownerId: string, offset: number): Promise<import('@/api/invoiceFolder').LedgerPage | null>
  takeNotification(ownerId: string): Promise<string | null>
  onWake(handler: () => void): () => void
  status(ownerId: string): Promise<InvoiceWatchState | null>
  bind(ownerId: string, recursive: boolean): Promise<InvoiceWatchState | null>
  pause(ownerId: string, paused: boolean): Promise<InvoiceWatchState | null>
}

export type StorageMode = 'server' | 'local'
export type OriginalAction = 'status' | 'restore' | 'rebind' | 'open' | 'folder' | 'save-location'
export type OriginalStatus = 'ready' | 'cancelled' | 'changed' | 'missing' | 'unavailable' | 'unbound'
export interface BoundOriginal { status: OriginalStatus; fileId?: string; sha256?: string; name?: string; sizeBytes?: number }
export interface PlatformOriginals {
  preference(ownerId: string, mode?: StorageMode): Promise<{mode: StorageMode}>
  upload(ownerId: string, conversationId: string, prevFileId?: string): Promise<BoundOriginal>
  action(ownerId: string, conversationId: string, fileId: string, expectedSha256: string, action: OriginalAction): Promise<BoundOriginal>
}
export interface AssistActiveSessionSummary {
  sessionId: string
  role: 'admin' | 'target'
  status: 'pending' | 'accepted' | 'active'
  peerDisplayName: string
  peerDeviceName: string
  peerIp?: string | null
  requestedMode: 'view_only' | 'control'
  grantedMode?: 'view_only' | 'control' | null
  screenId?: string | null
  screenLabel?: string | null
  elapsedSeconds?: number | null
}

export interface DesktopAssistStatus {
  supported: boolean
  componentReady: boolean
  componentVersion?: string | null
  unavailableReason?: string | null
  activeSession?: AssistActiveSessionSummary | null
  lastEndedReason?: string | null
}

export interface AssistConfirmInviteParams {
  targetDeviceSessionId: string
  requestedMode: 'view_only' | 'control'
  reasonCategory: string
}

export interface AssistConfirmInviteResult {
  confirmToken: string
  expiresAt: string
}

/** 管理员端远程协助最小平台契约（员工确认仅走 Windows 原生弹窗，不暴露给 WebView）。 */
export interface PlatformAssist {
  getStatus(): Promise<DesktopAssistStatus>
  confirmInvite(params: AssistConfirmInviteParams | import('../api/assist').AssistInvitation): Promise<AssistConfirmInviteResult>
  endSession(sessionId: string, reason?: string): Promise<void>
  onStateChanged(handler: (status: DesktopAssistStatus) => void): () => void
}

export interface PlatformAdapter {
  readonly originals: PlatformOriginals
  readonly invoiceFolder: PlatformInvoiceFolder
  readonly assist: PlatformAssist
  readonly isDesktop: boolean
  readonly deviceSession: PlatformDeviceSession
  readonly app: PlatformApp
  readonly file: PlatformFile
  readonly print: PlatformPrint
  readonly window: PlatformWindow
  readonly notify: PlatformNotify
  readonly updater: PlatformUpdater
  readonly lifecycle: PlatformLifecycle
}
