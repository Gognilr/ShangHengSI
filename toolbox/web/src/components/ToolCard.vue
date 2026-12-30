<script setup lang="ts">
import type { ToolCatalogItem } from '../catalog/toolCatalog'

defineProps<{
  tool: ToolCatalogItem
  disabled?: boolean
  reason?: string | null
}>()

defineEmits<{
  select: [toolId: string]
}>()
</script>

<template>
  <button
    type="button"
    class="si-tool"
    :class="{ 'si-dim': disabled }"
    :disabled="disabled"
    :title="disabled && reason ? reason : undefined"
    @click="$emit('select', tool.id)"
  >
    <svg
      class="si-symbol"
      viewBox="0 0 44 46"
      :style="{ color: tool.color }"
      aria-hidden="true"
      v-html="tool.svgInner"
    />
    <span>
      <b>{{ tool.title }}</b>
      <small>{{ disabled && reason ? '暂不可用' : tool.sub }}</small>
    </span>
  </button>
</template>
