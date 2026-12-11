<script setup lang="ts">
import { FolderClosed, Printer } from '@lucide/vue'
import { useAuthStore } from '@/stores/auth'
const auth = useAuthStore()
</script>

<template>
  <nav v-if="auth.can('use.export') && auth.can('use.invoice_folder', 'content.invoice_audit')" class="modes" aria-label="发票管家分页">
    <router-link to="/invoice"><Printer :size="16" :stroke-width="1.75" />批量识别与打印</router-link>
    <router-link to="/invoice/folder"><FolderClosed :size="16" :stroke-width="1.75" />企业发票夹</router-link>
  </nav>
</template>

<style scoped>
.modes { display: flex; flex-wrap: wrap; gap: 8px; font: var(--si-font-label); }
.modes a { display: inline-flex; align-items: center; gap: 8px; min-height: 36px; padding: 0 12px; border: 1px solid var(--si-hair-strong); border-radius: var(--si-radius-control); background: var(--si-surface-1); color: var(--si-ink-1); text-decoration: none; }
.modes a:hover { background: var(--si-hover-bg); }
.modes a[aria-current="page"] { color: var(--si-blue-ink); background: var(--si-blue-tint); border-color: var(--si-brand-line); font-weight: 600; }
.modes a:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; }
</style>
