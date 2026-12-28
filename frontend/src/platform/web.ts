import type { PlatformAdapter } from './contracts'

/** 普通浏览器环境的默认降级实现：零副作用，保持既有 Web 行为不变。 */
export const webPlatform: PlatformAdapter = {
  isDesktop: false,
  originals: {
    preference: async () => ({mode: 'server'}),
    upload: async () => ({status: 'unbound'}),
    action: async () => ({status: 'unbound'}),
  },
  invoiceFolder: { ledger: async () => null, takeNotification: async () => null, onWake: () => () => {}, status: async () => null, bind: async () => null, pause: async () => null },
  assist: {
    async getStatus() {
      return {
        supported: false,
        componentReady: false,
        unavailableReason: '仅 Windows 桌面客户端支持发起远程协助',
      }
    },
    async confirmInvite() {
      throw new Error('仅 Windows 桌面客户端支持发起远程协助')
    },
    async endSession() {
      // 浏览器端无原生协助进程
    },
    onStateChanged() {
      return () => {}
    },
  },
  deviceSession: {
    async bindAfterLogin() {
      return false
    },
    setLoginState: async () => null,
    async requestResumeTicket() {
      return null
    },
    async clearLocalCredential() {
      // 浏览器端无本地设备凭据
    },
  },
  app: {
    async getAppInfo() {
      return null
    },
    async getServerInfo() {
      return null
    },
    async openServerSettings() {
      // 浏览器端无服务器切换窗口
    },
    async getAutostart() {
      return false
    },
    async setAutostart() {
      return false
    },
  },
  file: {
    async saveBlob() {
      return { status: 'unsupported' }
    },
  },
  print: {
    async printCurrentPage() {
      window.print()
    },
    async listPrinters() {
      return { printers: [], defaultPrinter: null, pdfiumAvailable: false }
    },
    async printPdf(blob: Blob) {
      const url = URL.createObjectURL(blob)
      await new Promise<void>((resolve, reject) => {
        const iframe = document.createElement('iframe')
        iframe.style.position = 'fixed'
        iframe.style.right = '-9999px'
        iframe.style.bottom = '0'
        iframe.style.width = '1px'
        iframe.style.height = '1px'
        iframe.style.border = '0'
        iframe.src = url
        const cleanup = () => {
          iframe.remove()
          URL.revokeObjectURL(url)
        }
        iframe.onload = () => {
          setTimeout(() => {
            try {
              iframe.contentWindow?.focus()
              iframe.contentWindow?.print()
              resolve()
            } catch (e) {
              cleanup()
              reject(e instanceof Error ? e : new Error('未能调起浏览器 PDF 打印'))
            }
          }, 200)
        }
        iframe.onerror = () => {
          cleanup()
          reject(new Error('无法加载待打印 PDF'))
        }
        document.body.appendChild(iframe)
        setTimeout(cleanup, 120_000)
      })
      return { success: true, message: '已调起浏览器 PDF 打印' }
    },
  },
  window: {
    async openUrl(url: string) {
      window.open(url, '_blank', 'noopener')
    },
  },
  notify: {
    async send() {
      // 浏览器端默认不发系统通知
    },
    onNavigate() {
      return () => {}
    },
  },
  updater: {
    async check() {
      return {
        status: 'unsupported',
        currentVersion: '',
        message: '仅正式桌面客户端支持检查更新。',
      }
    },
    async installAndRestart() {
      throw new Error('仅正式桌面客户端支持安装更新')
    },
    onAvailable() {
      return () => {}
    },
    onCheckRequested() {
      return () => {}
    },
    async pickRelease() { return null },
    async publishRelease() { throw new Error('请在管理员 Windows 客户端发布') },
  },
  lifecycle: {
    watchUpdateGate: () => () => {},
    acquireBusyGuard() {
      return () => {}
    },
    reportRoute() {
      // 浏览器端无需上报托盘恢复路由
    },
  },
}
