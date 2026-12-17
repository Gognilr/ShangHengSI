/** 不抢占输入、菜单、弹窗、浏览器组合键及输入法。 */
export function workdeskKey(event: KeyboardEvent, exceptDialog?: HTMLElement | null) {
  if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.isComposing || event.keyCode === 229) return false
  if (event.target instanceof Element && event.target.closest('input,textarea,select,[contenteditable]:not([contenteditable="false"]),[role="menu"],[role="listbox"]')) return false
  return !Array.from(document.querySelectorAll<HTMLElement>('[role="dialog"],[aria-modal="true"],dialog[open]')).some(
    dialog => dialog !== exceptDialog && !dialog.contains(exceptDialog ?? document.documentElement) && dialog.getClientRects().length && getComputedStyle(dialog).visibility !== 'hidden')
}
