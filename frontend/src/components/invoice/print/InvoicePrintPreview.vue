<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import type { InvoicePrint } from './useInvoicePrint'
import type { PrintLayout, PrintPlacement } from './layout'

const props = defineProps<{
  engine: InvoicePrint
  placements: readonly PrintPlacement[]
  layout: PrintLayout
  index: number
  reading: boolean
}>()

const url = shallowRef<string | null>(null)
const pending = shallowRef(false)
const error = shallowRef('')
const paperRatio = computed(() => props.layout.paperWidthMm / props.layout.paperHeightMm)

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
        error.value = cause instanceof Error ? cause.message : '请重新选择票面后重试。'
      }
    } finally {
      if (!controller.signal.aborted) pending.value = false
    }
  }, { immediate: true, deep: true })
</script>

<template>
  <div class="invoice-print-preview" :style="{ '--paper-ratio': paperRatio }">
    <div class="sheet" :class="{ ready: url }" :aria-busy="reading || pending">
      <img v-if="url" :src="url" :alt="`打印预览，第 ${index + 1} 页`" />
      <SiNotice v-else-if="error" type="error" title="无法显示排版预览" :description="error" />
      <p v-else-if="reading || pending" role="status">{{ reading ? '正在本机读取票面' : '正在本机生成票面预览' }}</p>
      <p v-else-if="!placements.length">勾选票面并选择纸型后可查看预览。</p>
      <p v-else>暂无可预览的页面。</p>
    </div>
  </div>
</template>

<style scoped>
.invoice-print-preview {
  display: grid;
  justify-items: center;
  padding: clamp(8px, 3%, 16px);
  color: var(--si-ink-2);
  background: var(--si-stage);
}
.sheet {
  display: grid;
  place-items: center;
  width: min(100%, calc(var(--paper-ratio) * clamp(260px, 54vh, 540px)));
  aspect-ratio: var(--paper-ratio);
  min-width: 0;
  padding: 12px;
  box-sizing: border-box;
  border-radius: var(--si-radius-sm);
  background: var(--si-surface-1);
  box-shadow: 0 0 0 1px var(--si-hair);
}
.sheet.ready {
  padding: 0;
  background: var(--si-paper);
  box-shadow: var(--si-paper-shadow);
}
.sheet p { margin: 0; font: var(--si-font-body); text-align: center; }
.sheet img {
  display: block;
  width: 100%;
  height: 100%;
  aspect-ratio: var(--paper-ratio);
  object-fit: contain;
  border-radius: inherit;
}
</style>
