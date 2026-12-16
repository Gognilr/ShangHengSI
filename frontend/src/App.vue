<script setup lang="ts">
import { onBeforeUnmount, onMounted, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ServerOff } from '@lucide/vue'
import ReleaseAnnouncement from '@/components/ReleaseAnnouncement.vue'
import EmptyState from '@/components/EmptyState.vue'
import SiToast from '@/components/ui/SiToast.vue'
import { platform } from '@/platform'
import { useAuthStore } from '@/stores/auth'
// 短提示（澄明 8.10）：底部居中的深色胶囊，1.8 秒后消失
const messageConfig = { placement: 'bottom' as const, duration: 1800, offset: 32 }
const auth = useAuthStore()
const router = useRouter()

// 桌面通知点击跳转（V39-A-02）与最近站内路由同步（V39-A-04 长闲置销毁后重建恢复）
let stopUpdateGate: (() => void) | undefined
let stopNotifyNav: (() => void) | null = null
let stopRouteSync: (() => void) | null = null
let stopInvoiceWake: (() => void) | null = null, stopInvoiceAuth: (() => void) | null = null
let active = true, draining = false, wakeAgain = false
async function takeInvoiceNotice() {
  if (!active || !platform.isDesktop || !auth.isLoggedIn || auth.mustChangePassword || !auth.can('use.invoice_folder', 'content.invoice_audit_view', 'content.invoice_audit')) return
  if (draining) { wakeAgain = true; return }
  const owner = auth.user?.id
  if (!owner) return
  draining = true
  try {
    const target = await platform.invoiceFolder.takeNotification(owner)
    if (!active || !target || owner !== auth.user?.id || auth.mustChangePassword || !auth.can('use.invoice_folder', 'content.invoice_audit_view', 'content.invoice_audit')) return
    if (/^\/invoice\/folder\?risk=[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i.test(target)) await router.push(target)
  } catch { /* 通知不可用不影响日常操作；页面取证时再校验会话与归属。 */ }
  finally { draining = false; if (wakeAgain) { wakeAgain = false; void takeInvoiceNotice() } }
}
onMounted(() => {
  if (platform.isDesktop) {
    stopUpdateGate = platform.lifecycle.watchUpdateGate()
    stopInvoiceWake = platform.invoiceFolder.onWake(() => void takeInvoiceNotice())
    stopInvoiceAuth = watch(() => [auth.user?.id, auth.mustChangePassword, auth.can('use.invoice_folder', 'content.invoice_audit_view', 'content.invoice_audit')], () => void takeInvoiceNotice(), { immediate: true })
  }
  stopNotifyNav = platform.notify.onNavigate(route => {
    if (!auth.isLoggedIn || auth.mustChangePassword) return
    if (route.startsWith('/invoice/folder') && !auth.can('use.invoice_folder', 'content.invoice_audit_view', 'content.invoice_audit')) return
    void router.push(route)
  })
  stopRouteSync = router.afterEach(to => {
    if (auth.isLoggedIn && !auth.mustChangePassword && !to.meta.public) {
      platform.lifecycle.reportRoute(to.fullPath)
    }
  })
  const current = router.currentRoute.value
  if (auth.isLoggedIn && !auth.mustChangePassword && !current.meta.public) {
    platform.lifecycle.reportRoute(current.fullPath)
  }
})
onBeforeUnmount(() => {
  stopUpdateGate?.()
  active = false; stopInvoiceWake?.(); stopInvoiceAuth?.()
  stopNotifyNav?.()
  stopNotifyNav = null
  stopRouteSync?.()
  stopRouteSync = null
})
</script>

<template>
  <el-config-provider :message="messageConfig">
    <!-- 首次打开时连不上服务器：路由在等待重试，这里给出提示，恢复后自动进入原页面（V31Q-113） -->
    <div v-if="auth.unavailable" class="server-unavailable" role="alert">
      <EmptyState :icon="ServerOff" tone="neutral" title="暂时连不上服务器"
                  description="服务器可能正在启动或升级，每 5 秒自动重试一次，恢复后自动打开页面。长时间没有恢复请联系系统管理员。">
        <el-button @click="auth.retryNow()">立即重试</el-button>
      </EmptyState>
    </div>
    <router-view />
    <ReleaseAnnouncement v-if="auth.loaded && auth.user && auth.version && !auth.mustChangePassword && !auth.unavailable && router.currentRoute.value.fullPath === '/assistant'"
                         :key="auth.user.id + ':' + auth.version" :owner="auth.user.id" :version="auth.version" />
    <SiToast />
  </el-config-provider>
</template>

<style>
html,
body,
#app {
  margin: 0;
  height: 100%;
}

body {
  /* 桌面端，最小宽度 1280 像素（SPEC 21） */
  min-width: 1280px;
  background: var(--si-bg-canvas);
}

.server-unavailable {
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
}
</style>
