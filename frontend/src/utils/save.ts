import { ElMessage } from 'element-plus'
import { platform } from '@/platform'
import type { OriginalSaveTarget } from '@/platform/contracts'
import { saveInto } from '@/utils/workFolder'

type SaveHandle = { name: string; createWritable(): Promise<{ write(data: Blob): Promise<void>; close(): Promise<void>; abort(): Promise<void> }> }
type SaveWindow = Window & {
  showSaveFilePicker?: (options: { suggestedName: string; types?: { description: string; accept: Record<string, string[]> }[] }) => Promise<SaveHandle>
}
export type SaveResult = 'saved' | 'cancelled' | 'downloaded'

const TYPES: Record<string, { description: string; mime: string }> = {
  docx: { description: 'Word 文档', mime: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' },
  xlsx: { description: 'Excel 工作簿', mime: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' },
}

/**
 * 系统“另存为”（V31-U3 1.5，V31Q-82）。不支持、点击的激活已过期或写入失败时，
 * 返回 undefined，调用方改为普通下载。
 */
async function saveAs(blob: Blob, filename: string): Promise<'saved' | 'cancelled' | undefined> {
  const picker = (window as SaveWindow).showSaveFilePicker
  const active = (navigator as Navigator & { userActivation?: { isActive: boolean } }).userActivation?.isActive
  if (typeof picker !== 'function' || !window.isSecureContext || !active) return
  const ext = filename.slice(filename.lastIndexOf('.') + 1).toLowerCase()
  const type = TYPES[ext]
  let handle: SaveHandle
  try {
    handle = await picker.call(window, { suggestedName: filename, types: type ? [{ description: type.description, accept: { [type.mime]: [`.${ext}`] } }] : undefined })
  } catch (e) {
    if (e instanceof DOMException && e.name === 'AbortError') { ElMessage.info('已取消保存'); return 'cancelled' }
    return
  }
  let writable: Awaited<ReturnType<SaveHandle['createWritable']>>
  try { writable = await handle.createWritable() } catch { return }
  try { await writable.write(blob); await writable.close() }
  catch { try { await writable.abort() } catch { /* 已失败 */ } return }
  ElMessage.success(`已保存：${handle.name}`)
  return 'saved'
}

/**
 * 导出文件的统一保存入口（V3-A 7.2、V31-U3 1.5）：有工作文件夹且已授权时写入该文件夹（同名加序号，不覆盖）；
 * 否则弹出系统“另存为”；不支持、激活已过期或写入失败时按普通下载。
 * 区分保存、取消和普通下载，供调用方更新导出状态。
 */
export async function saveBlob(blob: Blob, filename: string, newOnly = false, beside?: OriginalSaveTarget): Promise<SaveResult> {
  if (platform.isDesktop) {
    const res = await platform.file.saveBlob(blob, filename, newOnly, beside)
    if (res.status === 'saved') {
      ElMessage.success(`已保存：${res.fileName ?? filename}`)
      return 'saved'
    }
    if (res.status === 'cancelled') {
      ElMessage.info('已取消保存')
      return 'cancelled'
    }
    if (newOnly) throw new Error('当前桌面客户端不支持安全另存，请更新客户端。')
  }
  // 浏览器无法保证系统选择器中的同名目标未被替换。安全另存只发起下载，不宣称落盘。
  if (newOnly) return download(blob, filename)
  try {
    const saved = await saveInto(blob, filename)
    if (saved) { ElMessage.success(`已保存到工作文件夹：${saved}`); return 'saved' }
  } catch (e) {
    ElMessage.error(`写入工作文件夹失败（${e instanceof Error && e.message ? e.message : '未知原因'}），已改为普通下载`)
    return download(blob, filename)
  }
  return await saveAs(blob, filename) ?? download(blob, filename)
}

function download(blob: Blob, filename: string): 'downloaded' {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  // 给浏览器处理下载点击的时间，再释放临时 URL。
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  return 'downloaded'
}
