/**
 * 匿名工具箱纯浏览器下载保存工具：不调用主站工作文件夹或桌面桥，不覆盖原件。
 */
export type SaveResult = 'saved' | 'cancelled' | 'downloaded'

export async function saveBlob(blob: Blob, filename: string): Promise<SaveResult> {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.rel = 'noopener'
  document.body.appendChild(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  return 'downloaded'
}
