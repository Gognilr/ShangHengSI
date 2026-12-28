/**
 * 匿名工具箱平台垫片：严格纯浏览器模式，不引入商衡主站桌面桥或任何宿主 IPC。
 */
export interface PrinterInfo {
  name: string
  isDefault: boolean
}

export interface PdfPrintResult {
  success: boolean
  message: string
  warnings?: string
}

export const platform = {
  isDesktop: false,
  print: {
    async listPrinters(): Promise<{
      printers: PrinterInfo[]
      defaultPrinter: string | null
      pdfiumAvailable: boolean
    }> {
      return { printers: [], defaultPrinter: null, pdfiumAvailable: false }
    },
    async printPdf(_blob: Blob, _options?: Record<string, unknown>): Promise<PdfPrintResult> {
      return { success: false, message: '匿名工具箱仅支持浏览器本机打印' }
    },
  },
} as const
