import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { assistApi, type AssistSession } from '@/api/assist'
import { ApiError } from '@/api/http'
import { platform, type DesktopAssistStatus } from '@/platform'

interface Tracked {
  session: AssistSession | null
  error: string
  ending: boolean
  generation: number
  timer?: ReturnType<typeof setTimeout>
}

/** 页面只跟踪管理员会话。原生端独立维持连接和续期。 */
export function useAdminAssist(refreshDevices: () => Promise<void>) {
  const desktopAssist = ref<DesktopAssistStatus | null>(null)
  const sessions = reactive(new Map<string, Tracked>())
  const finished = new Set<string>()
  const busy = computed(() => desktopAssist.value?.activeSessions?.some(s => s.role === 'target') ?? false)
  let disposed = false
  let unsubscribe: (() => void) | undefined

  function track(id: string) {
    if (!sessions.has(id)) sessions.set(id, { session: null, error: '', ending: false, generation: 0 })
    return sessions.get(id)!
  }

  function stopPolling(item: Tracked) {
    ++item.generation
    clearTimeout(item.timer)
  }

  function schedule(id: string, item: Tracked) {
    item.timer = setTimeout(() => poll(id, item), 2000)
  }

  async function stopLocal(id: string, reason: string) {
    try {
      await platform.assist.endSession(id, reason)
      return true
    } catch {
      // 原生端可能先收到终止事件。必须从完整摘要确认指定窗口已关闭。
      const status = await platform.assist.getStatus()
      return status.supported && Array.isArray(status.activeSessions)
        && !status.activeSessions.some(s => s.sessionId === id)
    }
  }

  function waitForStop(id: string, item: Tracked) {
    item.error = '服务端已结束协助，正在确认本机窗口已关闭。'
    schedule(id, item)
  }

  async function poll(id: string, item: Tracked) {
    stopPolling(item)
    const request = item.generation
    try {
      const latest = await assistApi.getSession(id)
      if (request !== item.generation) return
      if (latest.id !== id) throw new Error('协助会话不匹配')
      if (latest.status === 'ended' && latest.accepted_at) {
        const stopped = await stopLocal(id, 'admin_ended')
        if (request !== item.generation) return
        if (!stopped) return waitForStop(id, item)
      }
      showSession(latest)
    } catch (e) {
      if (request !== item.generation) return
      if (e instanceof ApiError && [403, 404].includes(e.status)) {
        item.session = null
        item.error = '无法再查看本次协助，请核对登录状态和权限。'
        void refreshDevices()
        return
      }
      item.error = '暂时无法确认协助状态，正在重试。'
      schedule(id, item)
    }
  }

  function showSession(latest: AssistSession) {
    if (disposed || finished.has(latest.id)) return
    const item = track(latest.id)
    const first = !item.session
    stopPolling(item)
    item.session = latest
    item.error = ''
    if (latest.status === 'ended') {
      finished.add(latest.id)
      void refreshDevices()
    } else {
      if (first) void refreshDevices()
      schedule(latest.id, item)
    }
  }

  function syncDesktop(status: DesktopAssistStatus) {
    if (disposed) return
    desktopAssist.value = status
    const active = new Map((status.activeSessions ?? []).filter(s => s.role === 'admin')
      .map(s => [s.sessionId, s.status]))
    for (const id of active.keys()) {
      if (!finished.has(id)) track(id)
    }
    for (const [id, item] of sessions) {
      if (item.ending || finished.has(id)) continue
      // 摘要缺失只触发对本会话的重查。终态必须以服务端回执为准。
      if (!item.session || active.get(id) !== item.session.status) void poll(id, item)
    }
  }

  async function endSession(id: string) {
    const item = sessions.get(id)
    const current = item?.session
    if (!item || !current || item.ending || current.status === 'ended') return
    item.ending = true
    stopPolling(item)
    const reason = current.status === 'pending' ? 'admin_cancelled' : 'admin_ended'
    try {
      const [stopped, result] = await Promise.all([stopLocal(id, reason), assistApi.endSession(id, reason)])
      if (disposed) return
      if (result.id !== id) throw new Error('协助会话不匹配')
      if (!stopped && result.accepted_at) return waitForStop(id, item)
      showSession(result)
    } catch (e) {
      if (disposed) return
      item.error = e instanceof ApiError ? e.message : '未确认结束，请重试。'
      schedule(id, item)
    } finally {
      item.ending = false
    }
  }

  function dismissResult(id: string) {
    if (sessions.get(id)?.session?.status === 'ended') sessions.delete(id)
  }

  onMounted(async () => {
    if (!platform.isDesktop) return
    unsubscribe = platform.assist.onStateChanged(syncDesktop)
    const initial = await platform.assist.getStatus()
    if (!desktopAssist.value) syncDesktop(initial)
  })

  onBeforeUnmount(() => {
    disposed = true
    sessions.forEach(stopPolling)
    unsubscribe?.()
  })

  return { desktopAssist, sessions, busy, showSession, endSession, dismissResult }
}
