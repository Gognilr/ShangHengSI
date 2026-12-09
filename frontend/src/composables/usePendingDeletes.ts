import { onBeforeUnmount, onMounted } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { platform } from '@/platform'
import { dismissToast, toast } from '@/utils/toast'

const UNDO_MS = 5000

interface Pending {
  run: (opts: { keepalive: boolean }) => Promise<unknown>
  onError?: (error: unknown) => void
  release: () => void
  timer: ReturnType<typeof setTimeout>
}

/**
 * 延迟删除（V31-U2 1.4、2.2）：schedule 后显示“已删除 · 撤销”，5 秒后才真删。
 * 同时只显示一条提示；新的删除替换提示时，旧条目立即执行（不丢删除）。
 * 离开路由、组件卸载时立即执行全部；关闭标签页时用 keepalive 发出。
 */
export function usePendingDeletes() {
  const pending = new Map<string, Pending>()

  async function execute(key: string, keepalive = false): Promise<void> {
    const item = pending.get(key)
    if (!item) return
    pending.delete(key)
    clearTimeout(item.timer)
    try { await item.run({ keepalive }) } catch (e) { item.onError?.(e) } finally { item.release() }
  }

  function schedule(key: string, run: Pending['run'], options: { label: string; onUndo: () => void; onError?: (e: unknown) => void }) {
    const release = platform.lifecycle.acquireBusyGuard('editing')
    for (const other of [...pending.keys()]) void execute(other)
    const timer = setTimeout(() => execute(key), UNDO_MS)
    pending.set(key, { run, onError: options.onError, timer, release })
    toast(options.label, {
      duration: UNDO_MS,
      action: {
        label: '撤销',
        onClick: () => {
          const item = pending.get(key)
          if (!item) return
          clearTimeout(item.timer)
          pending.delete(key)
          dismissToast()
          try { options.onUndo() } finally { item.release() }
        },
      },
    })
  }

  /** 立即执行全部等待中的删除；返回的 Promise 在删除请求都结束后完成（提交、前进前须等待）。 */
  function flush(opts: { keepalive?: boolean } = {}): Promise<void> {
    if (!pending.size) return Promise.resolve()
    const runs = [...pending.keys()].map(key => execute(key, opts.keepalive ?? false))
    dismissToast()
    return Promise.all(runs).then(() => undefined)
  }

  const onUnload = () => flush({ keepalive: true })
  onMounted(() => window.addEventListener('beforeunload', onUnload))
  onBeforeUnmount(() => { window.removeEventListener('beforeunload', onUnload); void flush() })
  onBeforeRouteLeave(() => { void flush() })

  return { schedule, flush, has: (key: string) => pending.has(key), size: () => pending.size }
}
