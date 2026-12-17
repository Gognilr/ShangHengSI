<script setup lang="ts">
import type { OpsStatus } from '@/api/ops'
import SiBadge from '@/components/ui/SiBadge.vue'
defineProps<{ models: OpsStatus['models'] }>()
const checks: Record<string,string> = {sha256_verified:'SHA-256 已校验',package_verified:'安装包已校验',container_verified:'容器已校验',manifest_only:'仅核对清单',unavailable:'未取得校验结果'}
const modelStates: Record<string,string> = {enabled:'配置已启用',disabled:'配置未启用',unavailable:'不可用'}
</script>

<template>
  <ul class="models">
    <li v-for="model in models" :key="model.id" class="model-row">
      <b>{{ model.purpose || model.id }}</b>
      <span>{{ modelStates[model.status] ?? '配置状态未知' }}</span>
      <SiBadge :tone="['sha256_verified', 'package_verified', 'container_verified'].includes(model.verification) ? 'ok' : 'neutral'">
        {{ checks[model.verification] ?? '未取得校验结果' }}
      </SiBadge>
      <details v-if="model.version" class="model-version">
        <summary>查看版本</summary>
        <code>{{ model.version }}</code>
      </details>
    </li>
  </ul>
</template>

<style scoped>
.models { margin: 6px 0 0; padding: 0; list-style: none; }
.model-row { display: grid; grid-template-columns: minmax(6em, 1.15fr) minmax(6em, 1fr) max-content minmax(5em, auto); align-items: start; gap: 5px 10px; padding-block: 6px; border-top: 1px solid var(--si-hair-faint); font: var(--si-font-meta); color: var(--si-ink-2); }
.model-row > b { min-width: 0; overflow-wrap: anywhere; }
.model-version { justify-self: end; }
.model-version[open] { grid-column: 1 / -1; width: 100%; }
.model-version summary { cursor: pointer; color: var(--si-blue-ink); }
.model-version code { display: block; margin-top: 4px; padding: 6px; border-radius: var(--si-radius-control); background: var(--si-surface-1); color: var(--si-ink-1); font: var(--si-font-code-sm); white-space: normal; overflow-wrap: anywhere; }
@container (max-width: 540px) {
  .model-row { display: flex; flex-wrap: wrap; align-items: baseline; }
  .model-row > b { flex-basis: 100%; }
  .model-version[open] { flex-basis: 100%; }
}
</style>
