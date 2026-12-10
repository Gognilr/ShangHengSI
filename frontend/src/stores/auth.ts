import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { authApi, type AdminAlert, type User } from '@/api/auth'
import { ApiError, setCsrfToken } from '@/api/http'
import { platform } from '@/platform'
import type { Perm } from '@/utils/permissions'

/** 登录状态。会话本身在服务端（HttpOnly Cookie），这里只保存当前用户和 CSRF 令牌。 */
export const useAuthStore = defineStore('auth', () => {
  const user = ref<User | null>(null)
  const alerts = ref<AdminAlert[]>([])
  const version = ref('')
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
      await platform.deviceSession.bindAfterLogin(bind_code)
    } catch {
      // 设备绑定失败不阻断正常业务登录
    }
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
      if (allowDesktopResume && platform.isDesktop) {
        const ticket = await platform.deviceSession.requestResumeTicket()
        if (ticket) {
          try {
            const resumed = await authApi.resumeWithTicket(ticket)
            user.value = resumed.user
            setCsrfToken(resumed.csrf_token)
            await refresh(false)
            return
          } catch {
            // 恢复票据无效或设备会话已被撤销，立即清理本地凭据与路由记录并落回登录页
            void platform.deviceSession.clearLocalCredential()
          }
        } else {
          // Rust 侧未能换取有效票据（设备会话已被撤销/过期），同步清理本地状态
          void platform.deviceSession.clearLocalCredential()
        }
      }
      clear()
    }
    loaded.value = true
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

  async function login(username: string, password: string): Promise<void> {
    clear()
    const res = await authApi.login(username, password)
    user.value = res.user
    setCsrfToken(res.csrf_token)
    loaded.value = true
    // 管理员提醒只在 /auth/me 里返回
    await refresh(false)
    await bindDesktopDevice()
  }

  async function logout(): Promise<void> {
    try {
      await authApi.logout()
    } finally {
      clear()
      if (platform.isDesktop) {
        await platform.deviceSession.clearLocalCredential()
      }
    }
  }

  async function changePassword(oldPassword: string, newPassword: string): Promise<void> {
    await authApi.changePassword(oldPassword, newPassword)
    // 改密成功后服务端已吊销旧设备凭据并清除“须改密”标记，重新读取并在桌面端重建绑定
    if (platform.isDesktop) {
      await platform.deviceSession.clearLocalCredential()
    }
    await refresh(false)
    await bindDesktopDevice()
  }

  return {
    user,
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
