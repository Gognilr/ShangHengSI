<script setup lang="ts">
import { useAuthStore } from '@/stores/auth'
const auth = useAuthStore()
</script>

<template>
  <nav v-if="auth.can('use.export') && auth.can('use.invoice_folder', 'content.invoice_audit')" class="modes" aria-label="发票管家分页">
    <router-link to="/invoice">批量识别与打印</router-link>
    <router-link to="/invoice/folder">企业发票夹</router-link>
  </nav>
</template>

<style scoped>
.modes { display: flex; flex-wrap: wrap; gap: 6px; margin: 8px 0 14px; font: var(--si-font-label); }
.modes a { padding: 7px 12px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-control); color: var(--si-ink-2); text-decoration: none; }
.modes a:hover { background: var(--si-hover-bg); }
.modes a[aria-current="page"] { color: var(--si-blue-ink); background: var(--si-blue-tint); border-color: transparent; font-weight: 600; }
</style>
