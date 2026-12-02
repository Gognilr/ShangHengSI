<script setup lang="ts">
import { shallowRef, watch } from 'vue'
import type { InvoicePrint } from './useInvoicePrint'
import type { PrintLayout, PrintPlacement } from './layout'

const props = defineProps<{
  engine: InvoicePrint
  placements: readonly PrintPlacement[]
  layout: PrintLayout
  index: number
}>()

const url = shallowRef<string | null>(null)
const pending = shallowRef(false)
const error = shallowRef('')

watch(() => [props.engine.faces.value, props.placements, props.layout, props.index] as const,
  async ([faces, placements, layout, index], _previous, onCleanup) => {
    const engine = props.engine
    const controller = new AbortController()
    let ownedUrl: string | null = null
    onCleanup(() => {
      controller.abort()
      if (ownedUrl) engine.releaseUrl(ownedUrl)
    })
    url.value = null
    pending.value = false
    error.value = ''
    if (!faces.length || !placements.length) return
    pending.value = true
    try {
      const preview = await engine.preview(placements, layout, index, controller.signal)
      if (controller.signal.aborted) {
        if (preview) engine.releaseUrl(preview)
        return
      }
      ownedUrl = preview
      url.value = preview
    } catch (cause) {
      if (!controller.signal.aborted) {
        error.value = cause instanceof Error ? cause.message : '无法显示排版预览'
      }
    } finally {
      if (!controller.signal.aborted) pending.value = false
    }
  }, { immediate: true, deep: true })
</script>

<template>
  <div class="invoice-print-preview" :aria-busy="pending">
    <p v-if="pending" role="status">正在本机生成票面预览</p>
    <p v-else-if="error" role="alert">{{ error }}</p>
    <img v-else-if="url" :src="url" :alt="`打印预览，第 ${index + 1} 页`" />
    <p v-else>选择要排版的票面</p>
  </div>
</template>

<style scoped>
.invoice-print-preview {
  display: grid;
  justify-items: center;
  padding: 16px;
  color: var(--si-ink-2);
  background: var(--si-stage);
}
.invoice-print-preview img {
  display: block;
  max-width: 100%;
  max-height: 75vh;
  box-shadow: var(--si-paper-shadow);
}
</style>
