import type { PlatformAdapter } from './contracts'
import { desktopPlatform, isDesktopRuntime } from './desktop'
import { webPlatform } from './web'

export type {
  DesktopAppInfo,
  InvoiceWatchState,
  PlatformInvoiceFolder,
  DesktopNotifyPayload,
  DesktopSaveResult,
  DesktopServerInfo,
  PlatformAdapter,
  PlatformApp,
  PlatformDeviceSession,
  PlatformFile,
  PlatformNotify,
  PlatformPrint,
  PlatformWindow,
} from './contracts'

/** 全局唯一平台适配入口（业务页一律由此导入，禁止散落环境判断）。 */
export const platform: PlatformAdapter = isDesktopRuntime() ? desktopPlatform : webPlatform
