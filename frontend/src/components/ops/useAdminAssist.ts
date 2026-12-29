import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { assistApi, type AssistSession } from '@/api/assist'
import { ApiError } from '@/api/http'
import { platform, type DesktopAssistStatus } from '@/platform'

/** 页面只跟踪管理员会话。原生端独立维持连接和续期。 */
export function useAdminAssist(refreshDevices: () => Promise<void>) {
  const desktopAssist = ref<DesktopAssistStatus | null>(null)
  const session = ref<AssistSession | null>(null)
  const sessionError = ref('')
  const ending = ref(false)
  const busy = computed(() => Boolean(session.value || desktopAssist.value?.activeSession))
  let disposed = false
  let generation = 0
  let timer: ReturnType<typeof setTimeout> | undefined
  let unsubscribe: (() => void) | undefined
  let finishedId: string | undefined

  function stopPolling() {
    ++generation
    clearTimeout(timer)
  }

  function schedule(id: string) {
    timer = setTimeout(() => poll(id), 2000)
  }

  async function stopLocal(id: string, reason: string) {
    try {
      await platform.assist.endSession(id, reason)
      return true
    } catch {
      // 托盘可能已先收到终止事件。只以本机回执确认原窗口不再运行。
      const status = await platform.assist.getStatus()
      return status.supported && status.activeSession?.sessionId !== id
    }
  }

  function waitForStop(id: string) {
    sessionError.value = '服务端已结束协助，正在确认本机窗口已关闭。'
    schedule(id)
  }

  async function poll(id: string) {
    const request = generation
    try {
      const latest = await assistApi.getSession(id)
      if (request !== generation) return
      if (latest.status === 'ended' && latest.accepted_at) {
        // 员工结束或失联时，网页可能比原生端先收到终态。
        const stopped = await stopLocal(id, 'admin_ended')
        if (request !== generation) return
        if (!stopped) return waitForStop(id)
      }
      showSession(latest)
    } catch (e) {
      if (request !== generation) return
      if (e instanceof ApiError && [403, 404].includes(e.status)) {
        session.value = null
        sessionError.value = '无法再查看本次协助，请核对登录状态和权限。'
        void refreshDevices()
        return
      }
      sessionError.value = '暂时无法确认协助状态，正在重试。'
      schedule(id)
    }
  }

  function showSession(latest: AssistSession) {
    if (disposed || finishedId === latest.id) return
    const previous = session.value
    stopPolling()
    session.value = latest
    sessionError.value = ''
    if (latest.status === 'ended') {
      finishedId = latest.id
      // 结束回执可能早于下一次托盘报到，不再恢复已结束的摘要。
      if (desktopAssist.value?.activeSession?.sessionId === latest.id)
        desktopAssist.value.activeSession = null
      void refreshDevices()
    } else {
      if (previous?.id !== latest.id) void refreshDevices()
      schedule(latest.id)
    }
  }

  function syncDesktop(status: DesktopAssistStatus) {
    if (disposed) return
    const active = status.activeSession
    if (active && active.sessionId === finishedId) return
    desktopAssist.value = status
    if (ending.value) return
    if (active?.role === 'admin' && active.sessionId !== session.value?.id) {
      stopPolling()
      void poll(active.sessionId)
    } else if (session.value && session.value.status !== 'ended' && active?.status !== session.value.status) {
      // 只把状态变更作为重查信号。摘要缺失不等于服务端已结束。
      stopPolling()
      void poll(session.value.id)
    }
  }

  async function endSession() {
    const current = session.value
    if (!current || ending.value || current.status === 'ended') return
    ending.value = true
    stopPolling()
    const reason = current.status === 'pending' ? 'admin_cancelled' : 'admin_ended'
    try {
      // 本机立即停止。Cookie 请求带 CSRF，幂等返回先落库的终态，包括撤回与员工决定的竞态。
      const [stopped, result] = await Promise.all([stopLocal(current.id, reason), assistApi.endSession(current.id, reason)])
      if (disposed) return
      if (!stopped && result.accepted_at) return waitForStop(current.id)
      showSession(result)
    } catch (e) {
      if (disposed) return
      sessionError.value = e instanceof ApiError ? e.message : '未确认结束，请重试。'
      schedule(current.id)
    } finally {
      ending.value = false
    }
  }

  function dismissResult() {
    if (session.value?.status === 'ended') session.value = null
  }

  onMounted(async () => {
    if (!platform.isDesktop) return
    unsubscribe = platform.assist.onStateChanged(syncDesktop)
    const initial = await platform.assist.getStatus()
    if (!desktopAssist.value) syncDesktop(initial)
  })

  onBeforeUnmount(() => {
    disposed = true
    stopPolling()
    unsubscribe?.()
  })

  return { desktopAssist, session, sessionError, ending, busy, showSession, endSession, dismissResult }
}
