<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref } from 'vue'
import { invoiceSync, type FolderCoverage } from '@/api/invoiceSync'
import SettingSection from '@/components/SettingSection.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import SiCardSkeleton from '@/components/ui/SiCardSkeleton.vue'
import CoverageSummary from '@/components/invoice/CoverageSummary.vue'
import { useAuthStore } from '@/stores/auth'
import FolderWatch from '@/components/invoice/FolderWatch.vue'
import type { InvoiceWatchState } from '@/platform'
import FolderLedger from '@/components/invoice/FolderLedger.vue'
import FolderEvents from '@/components/invoice/FolderEvents.vue'
import InvoiceModeTabs from '@/components/invoice/InvoiceModeTabs.vue'

const auth = useAuthStore()
const watchState = ref<InvoiceWatchState | null>(null)
const generation = ref(0)
function onStatus(next: InvoiceWatchState | null, reset: boolean) {
  watchState.value = next
  if (reset) generation.value++
}
const data = ref<FolderCoverage | null>(null), loading = ref(true), error = ref(false)
let active = true
async function refresh() {
  loading.value = true; error.value = false
  try { const v = await invoiceSync.coverage(); if (active) data.value = v }
  catch { if (active) { data.value = null; error.value = true } }
  finally { if (active) loading.value = false }
}
onMounted(refresh)
onBeforeUnmount(() => { active = false })
</script>

<template>
  <section class="invoice-page si-stagger">
    <header class="invoice-page-head">
      <div>
        <h1 class="entry-title">企业发票夹</h1>
        <p class="entry-lede">{{ auth.can('use.invoice_folder') ? '逐票核对报销进度，查看重复收票和跨单风险。' : '按授权范围核实两家公司的发票风险。' }}</p>
      </div>
      <InvoiceModeTabs />
    </header>
    <div class="folder-sections">
      <FolderLedger v-if="auth.can('use.invoice_folder')" :key="auth.user?.id" :state="watchState" :generation="generation" />
      <FolderWatch v-if="auth.can('use.invoice_folder')" :key="'watch-' + auth.user?.id" @status="onStatus" />
      <FolderEvents />
      <SettingSection title="两家公司共同覆盖的日期" description="只列两家模板均已处理的日期。区间内的未知或失败项仍须核验。">
        <template #actions><el-button :disabled="loading" @click="refresh">刷新范围</el-button></template>
        <SiCardSkeleton v-if="loading" :count="1" />
        <SiNotice v-else-if="error" type="error" title="未能读取覆盖范围" description="请检查网络与发票夹权限，再刷新范围。" />
        <template v-else-if="data">
          <SiNotice v-if="!data.live_allowed" type="info" title="真实 OA 同步未开放" description="当前记录不能证明生产覆盖。现场出口验收须另行完成。" />
          <SiNotice v-else-if="!data.ready || data.failure_count > 0 || !data.covered_from || !data.covered_to" type="warning" title="查重范围尚不完整" description="未覆盖日期或待核验项目不能据此判定没有重复。" />
          <CoverageSummary :data="data" />
          <p class="hint">以上为服务器记录，不代表全部历史报销或银行实际付款。</p>
        </template>
      </SettingSection>
    </div>
  </section>
</template>

<style scoped>
.folder-sections { display: grid; gap: 16px; }
.folder-sections :deep(.setting-section) { margin-top: 0; }
.hint { font: var(--si-font-meta); color: var(--si-ink-3); margin: 14px 0 0; }
</style>
