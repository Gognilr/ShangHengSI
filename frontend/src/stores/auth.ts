import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { authApi, type AdminAlert, type User } from '@/api/auth'
import { ApiError, setCsrfToken } from '@/api/http'
import { platform } from '@/platform'
import { toast } from '@/utils/toast'
import type { Perm } from '@/utils/permissions'

/** 登录状态。会话本身在服务端（HttpOnly Cookie），这里只保存当前用户和 CSRF 令牌。 */
export const useAuthStore = defineStore('auth', () => {
  const user = ref<User | null>(null)
  const alerts = ref<AdminAlert[]>([])
  const version = ref('')
  const sessionNotice = ref('')
  let keepLogin = true
  const expiredNotice = '登录已失效，可能是登录有效期已到、密码已修改，或此设备已退出。请重新登录。'
  const dismissedAlerts = ref(new Set<string>())
  const alertKey = (alert: AdminAlert) => JSON.stringify([alert.code ?? '', alert.message])
  const visibleAlerts = computed(() => alerts.value.filter(alert => !dismissedAlerts.value.has(alertKey(alert))))
  function dismissAlert(alert: AdminAlert): void { dismissedAlerts.value.add(alertKey(alert)) }
  // 是否已向服务端确认过登录状态（路由守卫只在首次导航时探测一次）
  const loaded = ref(false)

  const isLoggedIn = computed(() => user.value !== null)
  // 权限点（V31-U5F-07）：持有任一即可；空列表表示所有登录用户
  const perms = computed(() => new Set(user.value?.permissions ?? []))
  function can(...codes: Perm[]): boolean { return codes.length === 0 || codes.some(c => perms.value.has(c)) }
  // 有任何管理权限（非“使用”类）即可看到管理员提醒
  const isAdmin = computed(() => [...perms.value].some(p => !p.startsWith('use.')))
  const mustChangePassword = computed(() => user.value?.must_change_password === true)

  function clear(): void {
    user.value = null
    version.value = ''
    alerts.value = []
    dismissedAlerts.value.clear()
    setCsrfToken('')
  }

  /** 桌面端登录或改密后通过 60 秒一次性 bind_code 绑定持久设备会话（令牌绝不经过 JS）。 */
  async function bindDesktopDevice(): Promise<void> {
    if (!platform.isDesktop || !user.value || user.value.must_change_password) return
    try {
      const { bind_code } = await authApi.createDeviceBindCode()
      if (await platform.deviceSession.bindAfterLogin(bind_code, keepLogin)) return
    } catch {
      // 本次网页登录仍有效。
    }
    if (keepLogin) toast('本次登录已成功，但未能保存到这台电脑，下次打开时可能需要重新登录。')
  }

  async function resumeDesktopDevice(): Promise<boolean> {
    try {
      const ticket = await platform.deviceSession.requestResumeTicket()
      if (!ticket) return false
      await authApi.resumeWithTicket(ticket)
      await refresh(false)
      if (user.value) {
        const saved = await platform.deviceSession.setLoginState(true)
        if (saved !== null) keepLogin = saved
        return true
      }
    } catch (e) {
      if (e !== 'DEVICE_SESSION_EXPIRED' && !(e instanceof ApiError && e.status === 401)) throw e
    }
    sessionNotice.value = expiredNotice
    await platform.deviceSession.clearLocalCredential()
    return false
  }

  let recovering: Promise<boolean> | null = null
  function recoverUnauthorized(): Promise<boolean> {
    recovering ??= (async () => {
      if (platform.isDesktop && user.value) {
        try {
          await refresh()
          if (user.value) return true
        } catch {
          // 暂时无法确认会话，继续保留当前页面和设备凭据。
          return true
        }
      }
      if (platform.isDesktop) sessionNotice.value = expiredNotice
      clear()
      await platform.deviceSession.setLoginState(false)
      return false
    })().finally(() => { recovering = null })
    return recovering
  }

  /** 向服务端确认当前登录状态；未登录不算错误。桌面端 401 时尝试凭一次性 resume-ticket 自动恢复同一设备会话。 */
  async function refresh(allowDesktopResume = true): Promise<void> {
    try {
      const me = await authApi.me()
      if (user.value?.id !== me.user.id) dismissedAlerts.value.clear()
      user.value = me.user
      alerts.value = me.alerts
      version.value = me.version
      setCsrfToken(me.csrf_token)
    } catch (e) {
      if (!(e instanceof ApiError && e.status === 401)) throw e
      if (allowDesktopResume && platform.isDesktop && await resumeDesktopDevice()) return
      clear()
    }
    loaded.value = true
    if (allowDesktopResume && platform.isDesktop) {
      const saved = await platform.deviceSession.setLoginState(Boolean(user.value))
      if (saved !== null) keepLogin = saved
    }
  }

  // 首次打开时服务器暂不可用（启动、升级、重启中）：显示提示并每 5 秒重试，恢复后继续原来的导航（V31Q-113）
  const unavailable = ref(false)
  let wake: (() => void) | null = null
  let loading: Promise<void> | null = null
  function load(): Promise<void> {
    loading ??= retryUntilLoaded().finally(() => { loading = null })
    return loading
  }
  async function retryUntilLoaded(): Promise<void> {
    for (;;) {
      try {
        await refresh()
        unavailable.value = false
        return
      } catch {
        unavailable.value = true
        await new Promise<void>(resolve => {
          const timer = setTimeout(resolve, 5000)
          wake = () => { clearTimeout(timer); resolve() }
        })
        wake = null
      }
    }
  }
  function retryNow(): void { wake?.() }

  async function login(username: string, password: string, keep = true): Promise<void> {
    clear()
    const res = await authApi.login(username, password)
    sessionNotice.value = ''
    keepLogin = keep
    if (platform.isDesktop) await platform.deviceSession.clearLocalCredential(keepLogin)
    user.value = res.user
    setCsrfToken(res.csrf_token)
    loaded.value = true
    // 管理员提醒只在 /auth/me 里返回
    await refresh(false)
    await bindDesktopDevice()
    await platform.deviceSession.setLoginState(Boolean(user.value))
  }

  async function logout(): Promise<void> {
    try {
      await authApi.logout()
    } catch (e) {
      if (!(e instanceof ApiError && e.status === 401)) throw e
    } finally {
      sessionNotice.value = ''
      clear()
      if (platform.isDesktop) {
        await platform.deviceSession.clearLocalCredential()
        await platform.deviceSession.setLoginState(false)
      }
    }
  }

  async function changePassword(oldPassword: string, newPassword: string): Promise<void> {
    await authApi.changePassword(oldPassword, newPassword)
    // 改密成功后服务端已吊销旧设备凭据，保持当前设备的登录偏好并重新绑定。
    if (platform.isDesktop) {
      await platform.deviceSession.clearLocalCredential(keepLogin)
    }
    await refresh(false)
    await bindDesktopDevice()
  }

  return {
    user,
    sessionNotice,
    recoverUnauthorized,
    alerts,
    version,
    visibleAlerts,
    dismissAlert,
    loaded,
    unavailable,
    load,
    retryNow,
    isLoggedIn,
    isAdmin,
    can,
    mustChangePassword,
    clear,
    refresh,
    login,
    logout,
    changePassword,
  }
})
