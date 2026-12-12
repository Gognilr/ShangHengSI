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
