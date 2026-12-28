import type { PlatformAdapter } from './contracts'
import { desktopPlatform, isDesktopRuntime } from './desktop'
import { webPlatform } from './web'

export type {
  AssistActiveSessionSummary,
  AssistConfirmInviteParams,
  AssistConfirmInviteResult,
  DesktopAppInfo,
  DesktopAssistStatus,
  InvoiceWatchState,
  PlatformAssist,
  PlatformInvoiceFolder,
  DesktopNotifyPayload,
  DesktopSaveResult,
  DesktopServerInfo,
  DesktopUpdateCheckResult,
  PdfPrintOptions,
  PdfPrintResult,
  PlatformAdapter,
  PlatformApp,
  PlatformDeviceSession,
  PlatformFile,
  PlatformNotify,
  PlatformPrint,
  PlatformWindow,
  PrinterInfo,
  PrintersState,
} from './contracts'

/** 全局唯一平台适配入口（业务页一律由此导入，禁止散落环境判断）。 */
const adapter = isDesktopRuntime() ? desktopPlatform : webPlatform
let activeGuards = 0
/** Web 和桌面都能判断业务是否空闲，不读取文件、草稿或录音内容。 */
export const hasBusinessActivity = () => activeGuards > 0
export const platform: PlatformAdapter = {
  ...adapter,
  lifecycle: {
    ...adapter.lifecycle,
    acquireBusyGuard(kind) {
      const release = adapter.lifecycle.acquireBusyGuard(kind)
      activeGuards++
      let active = true
      return () => {
        if (!active) return
        active = false; activeGuards--; release()
      }
    },
  },
}
