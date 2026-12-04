<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import type { InvoicePrint } from './useInvoicePrint'
import type { InvoiceFace } from './faces'
import type { PrintSheet } from './layout'
import { faceKey } from './selection'

const props = defineProps<{
  engine: InvoicePrint
  sheet?: PrintSheet<InvoiceFace>
  face?: InvoiceFace
  activeFaceKey?: string
  index: number
  reading: boolean
}>()

const url = shallowRef<string | null>(null)
const pending = shallowRef(false)
const error = shallowRef('')
const paperRatio = computed(() => {
  if (props.sheet) return props.sheet.layout.paperWidthMm / props.sheet.layout.paperHeightMm
  if (props.face) return props.face.widthMm / props.face.heightMm
  return 210 / 297
})
const slots = computed(() => {
  const sheet = props.sheet
  if (!sheet || sheet.placements.length < 2) return []
  const { paperWidthMm, paperHeightMm } = sheet.layout
  return sheet.placements.map((face, index) => {
    const slot = sheet.slots[index]
    return {
      key: faceKey(face),
      style: {
        left: `${slot.x / paperWidthMm * 100}%`,
        top: `${slot.y / paperHeightMm * 100}%`,
        width: `${slot.width / paperWidthMm * 100}%`,
        height: `${slot.height / paperHeightMm * 100}%`,
      },
    }
  })
})

watch(() => [props.sheet, props.face] as const,
  async ([sheet, face], _previous, onCleanup) => {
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
    const item = sheet ? { sheet } : face ? { face } : null
    if (!item) return
    pending.value = true
    try {
      const preview = await engine.preview(item, controller.signal)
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
  }, { immediate: true })
</script>

<template>
  <div class="invoice-print-preview" :style="{ '--paper-ratio': paperRatio }">
    <div class="sheet" :class="{ ready: url }" :aria-busy="reading || pending">
      <img v-if="url" :src="url" :alt="`${face ? '原页预览' : '排版预览'}，第 ${index + 1} 页`" />
      <SiNotice v-else-if="error" type="error" title="无法显示排版预览" :description="error" />
      <p v-else-if="reading || pending" role="status">{{ reading ? '正在本机读取票面' : '正在本机生成票面预览' }}</p>
      <p v-else>暂无可预览的页面。</p>
      <template v-if="url">
        <span v-for="(slot, position) in slots" :key="position" aria-hidden="true" class="slot-marker"
          :class="{ active: slot.key === activeFaceKey }" :style="slot.style" />
      </template>
    </div>
  </div>
</template>

<style scoped>
.invoice-print-preview {
  display: grid;
  place-items: center;
  height: var(--preview-height, auto);
  box-sizing: content-box;
  padding: 12px;
  color: var(--si-ink-2);
  background: var(--si-stage);
}
.sheet {
  position: relative;
  display: grid;
  place-items: center;
  width: min(100%, calc(var(--paper-ratio) * var(--preview-height, clamp(180px, 42vh, 500px))));
  aspect-ratio: var(--paper-ratio);
  min-width: 0;
  padding: 12px;
  box-sizing: border-box;
  border-radius: var(--si-radius-sm);
  background: var(--si-surface-1);
  box-shadow: 0 0 0 1px var(--si-hair);
}
.slot-marker {
  position: absolute;
  pointer-events: none;
  border: 1px dashed var(--si-ink-3);
  box-sizing: border-box;
}
.slot-marker.active {
  border: 2px solid var(--si-focus);
  z-index: 1;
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
