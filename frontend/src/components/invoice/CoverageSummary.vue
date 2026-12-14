<script setup lang="ts">
import type { FolderCoverage } from '@/api/invoiceSync'
import { formatDateTimeMinute } from '@/utils/time'
import SiBadge from '@/components/ui/SiBadge.vue'

defineProps<{ data: FolderCoverage }>()
</script>

<template>
  <div class="coverage-wrap">
    <dl class="coverage">
      <div><dt>共同覆盖起始日</dt><dd>{{ data.covered_from ?? '尚无记录' }}</dd></div>
      <div><dt>共同覆盖截止日</dt><dd>{{ data.covered_to ?? '尚无记录' }}</dd></div>
      <div><dt>最近成功时间</dt><dd>{{ data.last_success_at ? formatDateTimeMinute(data.last_success_at) : '尚无记录' }}</dd></div>
      <div><dt>待处理异常</dt><dd>{{ data.failure_count }} 项</dd></div>
    </dl>
    <div v-if="data.companies?.length" class="per-company">
      <div v-for="c in data.companies" :key="c.company" class="co-chip">
        <div class="co-head">
          <strong>{{ c.company }}</strong>
          <SiBadge :tone="c.complete ? 'ok' : 'warn'">{{ c.complete ? '已补齐' : `待处理 ${c.failure_count} 项` }}</SiBadge>
        </div>
        <span class="co-range">
          {{ c.covered_from && c.covered_to ? `${c.covered_from} 至 ${c.covered_to}` : '尚无连续覆盖' }}
          <template v-if="c.flow_count > 1"> · {{ c.flow_count }} 个流程</template>
          <template v-if="c.gap_between_flows"> · 新旧流程存在断档</template>
        </span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.coverage-wrap { width: 100%; display: grid; gap: 10px; }
.coverage { display: grid; grid-template-columns: repeat(auto-fit, minmax(135px, 1fr)); gap: 10px 16px; margin: 4px 0; font-variant-numeric: tabular-nums; }
.coverage div { min-width: 0; }
dt { color: var(--si-ink-3); font: var(--si-font-meta); }
dd { margin: 4px 0 0; color: var(--si-ink-1); font: var(--si-font-body); }
.per-company { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 8px; }
.co-chip { padding: 8px 10px; border-radius: var(--si-radius-control); background: var(--si-surface-1); border: 1px solid var(--si-hair); display: grid; gap: 4px; }
.co-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
.co-head strong { font: var(--si-font-meta); font-weight: 600; color: var(--si-ink-1); }
.co-range { font: var(--si-font-meta); color: var(--si-ink-3); font-variant-numeric: tabular-nums; }
</style>
