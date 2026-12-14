<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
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
  editable?: boolean
  index: number
  reading: boolean
}>()

const emit = defineEmits<{
  move: [key: string, dx: number, dy: number]
  select: [key: string]
}>()

const root = ref<HTMLElement>()
const visible = ref(false)
let observer: IntersectionObserver | undefined
onMounted(() => {
  observer = new IntersectionObserver(entries => {
    visible.value = entries.some(entry => entry.isIntersecting)
  }, { rootMargin: '150px' })
  observer.observe(root.value!)
})
onUnmounted(() => observer?.disconnect())

let drag: { x: number; y: number; key: string; pointer: number } | undefined
function start(event: PointerEvent, key: string) {
  if (!props.editable || event.button !== 0) return
  const target = event.currentTarget as HTMLElement
  target.setPointerCapture(event.pointerId)
  drag = { x: event.clientX, y: event.clientY, key, pointer: event.pointerId }
  emit('select', key)
}
function end(event: PointerEvent) {
  if (!drag || drag.pointer !== event.pointerId || !props.sheet || !props.editable) return
  const box = (event.currentTarget as HTMLElement).parentElement!.getBoundingClientRect()
  const { paperWidthMm, paperHeightMm } = props.sheet.layout
  emit('move', drag.key, (event.clientX - drag.x) / box.width * paperWidthMm,
    (event.clientY - drag.y) / box.height * paperHeightMm)
  drag = undefined
}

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
  if (!sheet || !props.editable) return []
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

watch(() => [props.sheet, props.face, visible.value] as const,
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
    if (!item || !visible.value) return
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
  <div ref="root" class="invoice-print-preview" :style="{ '--paper-ratio': paperRatio }">
    <div class="sheet" :class="{ ready: url }" :aria-busy="reading || pending">
      <img v-if="url" :src="url" :alt="`${face ? '原页预览' : '排版预览'}，第 ${index + 1} 页`" />
      <SiNotice v-else-if="error" type="error" title="无法显示排版预览" :description="error" />
      <p v-else-if="reading || pending" role="status">{{ reading ? '正在本机读取票面' : '正在本机生成票面预览' }}</p>
      <p v-else>暂无可预览的页面。</p>
      <template v-if="url">
        <span v-for="(slot, position) in slots" :key="position" aria-hidden="true" class="slot-marker"
          @pointerdown="start($event, slot.key)" @pointerup="end" @pointercancel="drag = undefined"
          :class="{ active: slot.key === activeFaceKey }" :style="slot.style" />
      </template>
    </div>
  </div>
</template>

<style scoped>
.invoice-print-preview {
  display: grid;
  place-items: center;
  width: 100%;
  box-sizing: content-box;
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
  touch-action: none; cursor: move;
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
  object-fit: contain; pointer-events: none;
  border-radius: inherit;
}
</style>
