export const assetRoot = new URL(import.meta.env.BASE_URL + 'invoice-print/', location.origin).href

export interface PdfOutput {
  addPage(size: [number, number]): { drawImage(image: unknown, bounds: { x: number; y: number; width: number; height: number }): void }
  embedPng(bytes: ArrayBuffer): Promise<unknown>
  save(): Promise<Uint8Array<ArrayBuffer>>
}

export function loadPdfLib(): Promise<{ default: { PDFDocument: { create(): Promise<PdfOutput> } } }> {
  return import(/* @vite-ignore */ assetRoot + 'pdf-lib.mjs')
}

export function loadZip(): Promise<{ default: { loadAsync(data: ArrayBuffer): Promise<unknown> } }> {
  return import(/* @vite-ignore */ assetRoot + 'jszip.mjs')
}

export function canvasBlob(canvas: HTMLCanvasElement): Promise<Blob> {
  return new Promise((resolve, reject) => canvas.toBlob(blob => {
    if (blob) resolve(blob)
    else reject(new Error('无法生成票面图像'))
  }))
}
