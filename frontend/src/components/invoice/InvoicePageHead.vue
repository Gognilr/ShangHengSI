<script setup lang="ts">
import { computed } from 'vue'
import InvoiceModeTabs from './InvoiceModeTabs.vue'
import { useAuthStore } from '@/stores/auth'
import { batchPage, folderPage, quickCheckPage } from '@/utils/permissions'

const props = defineProps<{ mode: 'check' | 'print' | 'folder' }>()
const auth = useAuthStore()
const copy = computed(() => ({
  check: '上传发票至公司服务器，仅查询已同步的 OA 报销记录；不收录到企业发票夹，不发起报销。',
  print: '上传发票至公司服务器自动识别、汇总和排版打印，也可仅在本机排版。',
  folder: auth.can('use.invoice_folder')
    ? '查看本人已收录发票及报销进度，核对重复收票和跨单风险。'
    : '按授权范围查看已启用公司的发票风险。',
}))
const modes = computed(() => [
  ...(auth.can(...quickCheckPage.perms) ? ['check' as const] : []),
  ...(auth.can(...batchPage.perms) ? ['print' as const] : []),
  ...(auth.can(...folderPage.perms) ? ['folder' as const] : []),
].filter(mode => mode !== props.mode))
</script>

<template>
  <header class="invoice-page-head">
    <h1 class="entry-title">{{ batchPage.label }}</h1>
    <InvoiceModeTabs />
    <div class="invoice-intro">
      <p class="entry-lede">{{ copy[mode] }}</p>
      <!-- 只为同权限的说明留位置，换行后也不推挤内容。辅助文案不对读屏输出。 -->
      <p v-for="other in modes" :key="other" class="entry-lede reserve" aria-hidden="true">{{ copy[other] }}</p>
    </div>
  </header>
</template>

<style scoped>
.invoice-page-head { row-gap: 12px; }
.invoice-page-head .entry-title { margin: 0; }
.invoice-intro { display: grid; min-width: 0; }
.invoice-intro .entry-lede { grid-area: 1 / 1; max-width: none; margin: 0; overflow-wrap: anywhere; }
.reserve { visibility: hidden; }
:global(body:has(.invoice-page-head)) { min-width: 0; }
:global(main.main:has(.invoice-page-head)) { scrollbar-gutter: stable; }
</style>
