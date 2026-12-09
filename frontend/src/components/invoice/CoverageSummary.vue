<script setup lang="ts">
import type { Coverage } from '@/api/invoiceSync'
import { formatDateTimeMinute } from '@/utils/time'

defineProps<{ data: Coverage }>()
</script>

<template>
  <dl class="coverage">
    <div><dt>OA 历史覆盖起始日</dt><dd>{{ data.covered_from ?? '尚无记录' }}</dd></div>
    <div><dt>覆盖截止日</dt><dd>{{ data.covered_to ?? '尚无记录' }}</dd></div>
    <div><dt>最近成功时间</dt><dd>{{ data.last_success_at ? formatDateTimeMinute(data.last_success_at) : '尚无记录' }}</dd></div>
    <div><dt>待处理异常</dt><dd>{{ data.failure_count }} 项</dd></div>
  </dl>
</template>

<style scoped>
.coverage { display: grid; grid-template-columns: repeat(auto-fit, minmax(135px, 1fr)); gap: 10px 16px; margin: 12px 0; }
.coverage div { min-width: 0; }
dt { color: var(--si-ink-3); font: var(--si-font-meta); }
dd { margin: 4px 0 0; color: var(--si-ink-1); font: var(--si-font-body); }
</style>
