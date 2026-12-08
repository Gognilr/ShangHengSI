<script setup lang="ts">
import { onBeforeUnmount, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { ServerOff } from '@lucide/vue'
import EmptyState from '@/components/EmptyState.vue'
import SiToast from '@/components/ui/SiToast.vue'
import { platform } from '@/platform'
import { useAuthStore } from '@/stores/auth'
// 短提示（澄明 8.10）：底部居中的深色胶囊，1.8 秒后消失
const messageConfig = { placement: 'bottom' as const, duration: 1800, offset: 32 }
const auth = useAuthStore()
const router = useRouter()

// 桌面通知点击跳转（V39-A-02）与最近站内路由同步（V39-A-04 长闲置销毁后重建恢复）
let stopNotifyNav: (() => void) | null = null
let stopRouteSync: (() => void) | null = null
onMounted(() => {
  stopNotifyNav = platform.notify.onNavigate(route => {
    if (!auth.isLoggedIn || auth.mustChangePassword) return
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
