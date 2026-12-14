<script setup lang="ts">
import { computed, ref, watch, onBeforeUnmount } from 'vue'
import { useRoute } from 'vue-router'
import { CalendarDays } from '@lucide/vue'
import { invoiceSync, type FolderCoverage } from '@/api/invoiceSync'
import { folderApi } from '@/api/invoiceFolder'
import CoverageSummary from '@/components/invoice/CoverageSummary.vue'
import { useAuthStore } from '@/stores/auth'
import { platform, type InvoiceWatchState } from '@/platform'
import FolderWatch from '@/components/invoice/FolderWatch.vue'
import FolderLedger from '@/components/invoice/FolderLedger.vue'
import FolderEvents from '@/components/invoice/FolderEvents.vue'
import InvoiceModeTabs from '@/components/invoice/InvoiceModeTabs.vue'
import InvoiceQuickCheck from '@/components/invoice/InvoiceQuickCheck.vue'

const auth = useAuthStore(), route = useRoute()
const own = computed(() => auth.can('use.invoice_folder'))
const audit = computed(() => auth.can('content.invoice_audit'))
const tab = ref<'ledger' | 'risks' | 'sources'>('ledger')
const watchState = ref<InvoiceWatchState | null>(null)
const generation = ref(0), refreshId = ref(0)
const scope = ref<FolderCoverage | null>(null), busy = ref(false), expanded = ref(false)
const pending = ref<number | null>(null)
const complete = computed(() => scope.value?.live_allowed && scope.value.ready && !scope.value.failure_count
  && scope.value.covered_from && scope.value.covered_to)
let scopeId = 0, countId = 0

function onStatus(next: InvoiceWatchState | null, reset: boolean) {
  watchState.value = next
  if (reset) generation.value++
}
// 有清单时使用该次核验返回的范围，不能另取一个时间点的覆盖替它背书。
async function updateScope(data: FolderCoverage | null) {
  const id = ++scopeId
  scope.value = data
  busy.value = !data
  if (data) return
  try {
    const next = await invoiceSync.coverage()
    if (id === scopeId) scope.value = next
  } catch { /* 保持不可用，不能把读取失败当成未开启。 */ }
  finally { if (id === scopeId) busy.value = false }
}
async function countPending() {
  const id = ++countId
  pending.value = null
  try {
    const { count } = await folderApi.pending()
    if (id === countId && Number.isInteger(count) && count >= 0) pending.value = count
  } catch { /* 隐去计数，风险列表仍能独立重试。 */ }
}
function refresh() {
  if (tab.value === 'ledger') refreshId.value++
  else void updateScope(null)
  void countPending()
}
watch([() => auth.user?.id, own, audit], () => {
  scopeId++; countId++
  watchState.value = null; scope.value = null; pending.value = null; expanded.value = false
  tab.value = !own.value || route.query.risk ? 'risks' : 'ledger'
  if (auth.user?.id && (own.value || audit.value)) {
    if (tab.value !== 'ledger') void updateScope(null)
    void countPending()
  }
}, { immediate: true })
watch(() => route.query.risk, id => { if (id) tab.value = 'risks' })
watch(tab, value => {
  if (value !== 'ledger' && !scope.value && !busy.value && (own.value || audit.value)) void updateScope(null)
})
onBeforeUnmount(() => { scopeId++; countId++ })
</script>

<template>
  <section v-if="own || audit" class="invoice-page si-stagger">
    <header class="invoice-page-head">
      <div class="headline">
        <div>
          <h1 class="entry-title">企业发票夹</h1>
          <p class="entry-lede">{{ own ? '核对报销进度，查看重复收票和跨单风险。' : '按授权范围核实两家公司的发票风险。' }}</p>
        </div>
        <InvoiceQuickCheck v-if="own" :key="auth.user?.id" :scope="scope" />
      </div>
      <InvoiceModeTabs />
    </header>

    <div class="coverage-line" :class="{ incomplete: !busy && !complete }">
      <div class="scope-title" role="status">
        <CalendarDays :size="16" aria-hidden="true" />
        <span v-if="busy">正在读取 OA 核对范围</span>
        <span v-else-if="!scope">未能读取 OA 核对范围，请刷新重试</span>
        <span v-else-if="!scope.live_allowed">OA 同步未开放，暂不能判断是否报销，请联系管理员。</span>
        <span v-else-if="!complete">OA 核对范围不完整，未查到仍需人工核对。</span>
        <span v-else>两家公司共同覆盖 {{ scope.covered_from }} 至 {{ scope.covered_to }}</span>
      </div>
      <el-button v-if="scope" text :aria-expanded="expanded" @click="expanded = !expanded">{{ expanded ? '收起范围' : '查看范围' }}</el-button>
      <el-button v-else text :disabled="busy" @click="refresh">刷新范围</el-button>
      <div v-if="expanded && scope" class="scope-detail">
        <CoverageSummary :data="scope" />
        <p>只核对已同步的已结束报销单。支付登记不是银行流水。</p>
        <el-button text @click="refresh">刷新范围</el-button>
      </div>
    </div>

    <div class="workbench">
      <div class="folders" role="group" aria-label="企业发票夹视图">
        <button v-if="own" type="button" :aria-pressed="tab === 'ledger'" @click="tab = 'ledger'">我的发票</button>
        <button type="button" :aria-pressed="tab === 'risks'" @click="tab = 'risks'">
          {{ audit ? '两家公司风险' : '风险提醒' }}<b v-if="pending" :aria-label="'待核实 ' + pending + ' 项'">{{ pending }}</b>
        </button>
        <button v-if="own" type="button" :aria-pressed="tab === 'sources'" @click="tab = 'sources'">收录记录</button>
      </div>
      <FolderLedger v-if="own" v-show="tab === 'ledger'" :key="auth.user?.id" :state="watchState"
        :active="tab === 'ledger'" :generation="generation" :refresh-id="refreshId" @scope="updateScope">
        <FolderWatch v-if="platform.isDesktop" @status="onStatus" />
      </FolderLedger>
      <div v-show="tab !== 'ledger'">
        <FolderEvents :key="'events-' + auth.user?.id" :view="tab" @changed="countPending" />
      </div>
    </div>
  </section>
</template>

<style scoped>
.invoice-page { padding-top: 32px; }
.invoice-page-head { margin-bottom: 16px; }
.headline, .coverage-line, .scope-title, .folders, .scope-detail { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; }
.headline { justify-content: space-between; }
.coverage-line { gap: 4px 12px; margin-bottom: 16px; color: var(--si-ink-2); font: var(--si-font-body); }
.coverage-line.incomplete { padding: 4px 12px; background: var(--si-warn-soft); color: var(--si-warn-ink); border-radius: 10px; }
.scope-title { flex: 1 1 260px; gap: 8px; flex-wrap: nowrap; }
.scope-title svg { flex: none; }
.scope-detail { width: 100%; padding: 0 0 8px; gap: 4px; }
.scope-detail :deep(dl) { width: 100%; margin: 4px 0; }
.scope-detail p { margin: 0 auto 0 0; }
.workbench { background: var(--si-surface-1); border: 1px solid var(--si-hair); border-radius: 14px; box-shadow: var(--si-shadow-1); container-type: inline-size; }
.folders { padding: 0 20px; gap: 0 24px; border-bottom: 1px solid var(--si-hair); }
.folders button { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; padding: 16px 0; font: var(--si-font-label); color: var(--si-ink-3); background: transparent; border: 0; border-bottom: 2px solid transparent; }
.folders [aria-pressed="true"] { border-bottom-color: var(--si-blue-ink); color: var(--si-blue-ink); font-weight: 600; }
.folders b { background: var(--si-warn-soft); color: var(--si-warn-ink); font: var(--si-font-badge); padding: 2px 6px; border-radius: 12px; }
.folders button:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; }
@container (max-width: 400px) { .folders { gap: 0 12px; padding: 0 12px; } }
</style>
