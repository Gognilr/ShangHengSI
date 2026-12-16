// V31-U5F-04：Ctrl+V 粘贴文件（资源管理器复制的文件、截图），与拖入走同一流程
import { onBeforeUnmount, onMounted } from 'vue'

function stamp(): string {
  const d = new Date(), p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`
}

/** 优先使用完整文件清单；有些剪贴板或拖放来源只在 items 提供文件。 */
export function transferFiles(data: DataTransfer | null): File[] {
  if (!data) return []
  const files = Array.from(data.files)
  return files.length ? files : Array.from(data.items)
    .filter(item => item.kind === 'file')
    .map(item => item.getAsFile())
    .filter((file): file is File => file !== null)
}

/** 剪贴板中的文件；截图没有真实文件名（浏览器给 image.png），改为“截图-时间.png”。 */
export function pastedFiles(event: ClipboardEvent): File[] {
  const list = transferFiles(event.clipboardData)
  return list.map((file, i) => /^image\.\w+$/i.test(file.name) && file.type.startsWith('image/')
    ? new File([file], `截图-${stamp()}${list.length > 1 ? `-${i + 1}` : ''}.${file.name.split('.').pop()}`, { type: file.type, lastModified: file.lastModified })
    : file)
}

/** 页面级粘贴不抢编辑区或模态框；明确接收附件的编辑器可直接调用 pastedFiles。 */
export function usePasteFiles(handler: (files: File[]) => void, enabled: (event: ClipboardEvent) => boolean = () => true) {
  function onPaste(event: ClipboardEvent) {
    const target = event.target
    if (event.defaultPrevented || !enabled(event)) return
    if (target instanceof Element && ((target instanceof HTMLElement && target.isContentEditable) ||
      target.closest('input, textarea, select, [role="textbox"], [role="combobox"]'))) return
    if (Array.from(document.querySelectorAll('[aria-modal="true"]')).some(el => el.getClientRects().length)) return
    const files = pastedFiles(event)
    if (!files.length) return
    event.preventDefault()
    handler(files)
  }
  onMounted(() => document.addEventListener('paste', onPaste))
  onBeforeUnmount(() => document.removeEventListener('paste', onPaste))
}
