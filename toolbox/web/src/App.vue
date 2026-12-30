<script setup lang="ts">
import { defineAsyncComponent, onMounted } from 'vue'
import ToolboxIcon from './components/ToolboxIcon.vue'
import ToolboxSprite from './components/ToolboxSprite.vue'
import { formatMinutesText } from './api/toolbox'
import { useToolboxState } from './composables/useToolboxState'
import Home from './views/Home.vue'

// 工作区按需异步加载，避免首屏加载 CAD / PDF.js / 发票重型引擎
const MatchView = defineAsyncComponent(() => import('./views/MatchView.vue'))
const WorkView = defineAsyncComponent(() => import('./views/WorkView.vue'))
const CadViewer = defineAsyncComponent(() => import('./views/CadViewer.vue'))
const InvoiceEntry = defineAsyncComponent(() => import('./views/InvoiceEntry.vue'))

const {
  capabilities,
  leavingInProgress,
  pendingLeaveAction,
  pendingLeaveLabel,
  state,
  loadCapabilities,
  goHome,
  toggleHelp,
  confirmLeave,
  cancelLeave,
} = useToolboxState()

const underMainSite = typeof window !== 'undefined' && window.location.pathname.startsWith('/toolbox')

onMounted(() => {
  void loadCapabilities()
})
</script>

<template>
  <div id="si-office-tools">
    <ToolboxSprite />

    <header class="si-top si-bar">
      <button
        class="si-brand"
        type="button"
        aria-label="商衡 SI 办公工具箱首页"
        @click="goHome()"
      >
        <svg viewBox="0 0 24 24" width="29" height="29" aria-hidden="true">
          <path
            d="M12.5 2.5H8.5a2 2 0 0 0-2 2v15a2 2 0 0 0 2 2h7a2 2 0 0 0 2-2V10"
            stroke="var(--brand)"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
            fill="none"
          />
          <rect x="3" y="10" width="18" height="4" rx="2" fill="var(--brand)" />
          <path
            d="M17.5 1.5c.3 1.9.9 2.6 3 3-2.1.4-2.7 1.1-3 3-.3-1.9-.9-2.6-3-3 2.1-.4 2.7-1.1 3-3z"
            fill="var(--violet)"
            stroke="var(--violet)"
            stroke-width=".8"
          />
        </svg>
        商衡 SI<span class="si-name">办公工具箱</span>
      </button>

      <div class="si-help">
        <a v-if="underMainSite" href="/" style="display:inline-flex;align-items:center;gap:5px;padding:6px 12px;border-radius:8px;border:1px solid var(--line);color:var(--ink);text-decoration:none;font-size:13px;font-weight:500;">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <path d="M19 12H5" />
            <path d="m12 19-7-7 7-7" />
          </svg>返回商衡 SI
        </a>
        <span>
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <circle cx="12" cy="12" r="9" />
            <path d="m8 12 3 3 5-6" />
          </svg>无需登录
        </span>
        <button
          type="button"
          :aria-expanded="state.helpOpen"
          @click="toggleHelp()"
        >
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <circle cx="12" cy="12" r="9" />
            <path d="M9 9a3 3 0 1 1 5 2.2Q12 12 12 14m0 2v2" />
          </svg>文件处理说明
        </button>
      </div>
    </header>

    <div v-if="state.helpOpen" class="si-alert" role="region" aria-label="文件处理说明">
      <div>
        <b>CAD 看图与发票打印仅在本机处理</b>
        打开 DWG、DXF 图纸与电子发票排版均在浏览器本机完成，文件不离开本机，退出即清空本次选择。
      </div>
      <div>
        <b>文档工具点击开始后才送内网处理</b>
        选文件与预览不自动上传；点击“开始内网处理”后仅在内网内存盘临时处理，下载即删，最多保留 {{ formatMinutesText(capabilities.limits.pdf.result_ttl_seconds) }}，原件不覆盖。
      </div>
      <button type="button" class="si-sm" aria-label="关闭说明" @click="toggleHelp(false)">
        <ToolboxIcon name="close" />
      </button>
    </div>

    <main class="si-main">
      <!-- 离开确认条（存在在途任务或未取结果时） -->
      <div v-if="pendingLeaveAction" class="si-box si-bar" style="margin-bottom:15px" role="alert">
        <b>{{ pendingLeaveLabel }}</b>
        <div class="si-line">
          <button type="button" class="si-outline" :disabled="leavingInProgress" @click="cancelLeave">留下</button>
          <button type="button" class="si-action" :disabled="leavingInProgress" @click="void confirmLeave()">
            {{ leavingInProgress ? '正在清理…' : '清除并返回' }}
          </button>
        </div>
      </div>

      <Home v-if="state.activeView === 'home'" />
      <MatchView v-else-if="state.activeView === 'match'" />
      <WorkView v-else-if="state.activeView === 'work'" />
      <CadViewer v-else-if="state.activeView === 'cad'" />
      <InvoiceEntry v-else-if="state.activeView === 'invoice'" />
    </main>
  </div>
</template>
