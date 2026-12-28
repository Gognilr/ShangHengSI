<script setup lang="ts">
import { defineAsyncComponent, onMounted, shallowRef } from 'vue'
import { useToolboxState } from './composables/useToolboxState'
import type { ToolTarget } from './utils/fileRouting'
import Home from './views/Home.vue'

// 三个工具工作台按需异步加载，避免首屏加载 CAD / PDF.js 重型引擎
const PdfTools = defineAsyncComponent(() => import('./views/PdfTools.vue'))
const CadViewer = defineAsyncComponent(() => import('./views/CadViewer.vue'))
const InvoiceEntry = defineAsyncComponent(() => import('./views/InvoiceEntry.vue'))

const { state, loadCapabilities, navigate, clearAll } = useToolboxState()
const pendingFiles = shallowRef<File[]>([])

function openTool(target: ToolTarget, files?: File[]) {
  pendingFiles.value = files ? [...files] : []
  navigate(target)
}

function goHome() {
  pendingFiles.value = []
  navigate('home')
}

function handleClearAll() {
  pendingFiles.value = []
  clearAll()
}

onMounted(() => {
  void loadCapabilities()
})
</script>

<template>
  <div class="tb-shell">
    <header class="tb-topbar">
      <button type="button" class="brand-link" @click="goHome">
        <img src="/favicon.svg" alt="" class="brand-mark" />
        <span class="brand-name">商衡 SI</span>
        <span class="brand-tag">匿名工具箱</span>
      </button>

      <nav class="top-nav" aria-label="工具切换">
        <button
          type="button"
          class="nav-pill"
          :class="{ 'is-active': state.activeView === 'home' }"
          @click="goHome"
        >
          首页
        </button>
        <button
          type="button"
          class="nav-pill"
          :class="{ 'is-active': state.activeView === 'pdf' }"
          @click="openTool('pdf')"
        >
          PDF 工具
        </button>
        <button
          type="button"
          class="nav-pill"
          :class="{ 'is-active': state.activeView === 'cad' }"
          @click="openTool('cad')"
        >
          CAD 看图
        </button>
        <button
          type="button"
          class="nav-pill"
          :class="{ 'is-active': state.activeView === 'invoice' }"
          @click="openTool('invoice')"
        >
          发票打印
        </button>
      </nav>
    </header>

    <Home
      v-if="state.activeView === 'home'"
      @open-tool="openTool"
      @clear-all="handleClearAll"
    />
    <PdfTools
      v-else-if="state.activeView === 'pdf'"
      :initial-files="pendingFiles"
      @back="goHome"
      @switch-to-invoice="files => openTool('invoice', files)"
    />
    <CadViewer
      v-else-if="state.activeView === 'cad'"
      :initial-files="pendingFiles"
      @back="goHome"
    />
    <InvoiceEntry
      v-else-if="state.activeView === 'invoice'"
      :initial-files="pendingFiles"
      @back="goHome"
    />
  </div>
</template>

<style scoped>
.tb-shell {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  background: var(--si-bg-canvas);
}
.tb-topbar {
  flex: none;
  height: 56px;
  padding: 0 24px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  background: var(--si-surface-1);
  border-bottom: 1px solid var(--si-hair);
}
.brand-link {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  border: 0;
  background: transparent;
  padding: 4px 6px;
  border-radius: var(--si-radius-sm);
  cursor: pointer;
}
.brand-mark {
  width: 26px;
  height: 26px;
}
.brand-name {
  font-size: 16px;
  font-weight: 600;
  color: var(--si-ink-1);
}
.brand-tag {
  padding: 2px 8px;
  border-radius: var(--si-radius-pill);
  background: var(--si-blue-tint);
  color: var(--si-blue-ink);
  font: var(--si-font-label);
}
.top-nav {
  display: flex;
  align-items: center;
  gap: 6px;
}
.nav-pill {
  height: 32px;
  padding: 0 12px;
  border: 1px solid transparent;
  border-radius: var(--si-radius-sm);
  background: transparent;
  color: var(--si-ink-2);
  font: var(--si-font-body);
  cursor: pointer;
}
.nav-pill:hover {
  background: var(--si-hover-bg);
  color: var(--si-ink-1);
}
.nav-pill.is-active {
  background: var(--si-blue-tint);
  color: var(--si-blue-ink);
  font-weight: 600;
}
</style>
