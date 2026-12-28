<script setup lang="ts">
import { ref } from 'vue'
import { FileUp } from '@lucide/vue'

const props = withDefaults(defineProps<{
  accept?: string
  multiple?: boolean
  disabled?: boolean
  title?: string
  hint?: string
  buttonLabel?: string
  compact?: boolean
}>(), {
  accept: '.pdf,.dwg,.dxf,.ofd,.xml,.jpg,.jpeg,.png',
  multiple: true,
  disabled: false,
  title: '拖入文件，或点击选择',
  hint: '选文件仅在本机识别类型，不会自动上传。支持 PDF、DWG/DXF、OFD、XML、JPG、PNG。',
  buttonLabel: '选择文件',
  compact: false,
})

const emit = defineEmits<{
  select: [files: File[]]
}>()

const inputRef = ref<HTMLInputElement>()
const dragging = ref(false)
let dragDepth = 0

function openPicker() {
  if (props.disabled) return
  inputRef.value?.click()
}

function onInputChange(event: Event) {
  const target = event.target as HTMLInputElement
  const files = target.files ? Array.from(target.files) : []
  target.value = ''
  if (files.length) emit('select', files)
}

function onDragEnter(event: DragEvent) {
  if (props.disabled) return
  event.preventDefault()
  dragDepth += 1
  dragging.value = true
}

function onDragOver(event: DragEvent) {
  if (props.disabled) return
  event.preventDefault()
}

function onDragLeave(event: DragEvent) {
  event.preventDefault()
  dragDepth = Math.max(0, dragDepth - 1)
  if (dragDepth === 0) dragging.value = false
}

function onDrop(event: DragEvent) {
  event.preventDefault()
  dragDepth = 0
  dragging.value = false
  if (props.disabled) return
  const files = event.dataTransfer?.files ? Array.from(event.dataTransfer.files) : []
  if (files.length) emit('select', files)
}

defineExpose({ openPicker })
</script>

<template>
  <div
    class="tb-picker"
    :class="{ 'is-dragging': dragging, 'is-disabled': disabled, 'is-compact': compact }"
    role="button"
    tabindex="0"
    :aria-disabled="disabled"
    @click="openPicker"
    @keydown.enter.prevent="openPicker"
    @keydown.space.prevent="openPicker"
    @dragenter="onDragEnter"
    @dragover="onDragOver"
    @dragleave="onDragLeave"
    @drop="onDrop"
  >
    <input
      ref="inputRef"
      class="sr-input"
      type="file"
      :accept="accept"
      :multiple="multiple"
      :disabled="disabled"
      @change="onInputChange"
    />
    <div class="picker-icon" aria-hidden="true">
      <FileUp :size="compact ? 18 : 24" :stroke-width="1.75" />
    </div>
    <div class="picker-copy">
      <strong class="picker-title">{{ dragging ? '松开即可载入文件' : title }}</strong>
      <p class="picker-hint">{{ hint }}</p>
    </div>
    <button
      type="button"
      class="tb-btn tb-btn-primary"
      :class="{ 'tb-btn-sm': compact }"
      :disabled="disabled"
      @click.stop="openPicker"
    >
      {{ buttonLabel }}
    </button>
  </div>
</template>

<style scoped>
.tb-picker {
  display: flex;
  align-items: center;
  gap: 18px;
  padding: 24px 28px;
  border-radius: var(--si-radius-lg);
  border: 1.5px dashed var(--si-hair-strong);
  background: var(--si-surface-1);
  box-shadow: var(--si-shadow-1);
  cursor: pointer;
  transition: border-color 180ms ease, background-color 180ms ease, box-shadow 180ms ease, transform 180ms ease;
}
.tb-picker.is-compact {
  padding: 14px 18px;
  border-radius: var(--si-radius-md);
  gap: 12px;
}
.tb-picker:hover:not(.is-disabled) {
  border-color: var(--si-brand-2);
  box-shadow: var(--si-shadow-2);
  transform: translateY(-1px);
}
.tb-picker:focus-visible {
  outline: none;
  box-shadow: var(--si-ring);
}
.tb-picker.is-dragging {
  border-color: var(--si-brand);
  background: var(--si-blue-tint);
}
.tb-picker.is-disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.sr-input {
  display: none;
}
.picker-icon {
  flex: none;
  width: 52px;
  height: 52px;
  border-radius: 50%;
  display: grid;
  place-items: center;
  background: var(--si-blue-tint);
  color: var(--si-brand);
}
.tb-picker.is-compact .picker-icon {
  width: 38px;
  height: 38px;
}
.picker-copy {
  flex: 1;
  min-width: 0;
}
.picker-title {
  display: block;
  font-size: 16px;
  line-height: 24px;
  font-weight: 600;
  color: var(--si-ink-1);
}
.tb-picker.is-compact .picker-title {
  font-size: 14px;
  line-height: 20px;
}
.picker-hint {
  margin: 4px 0 0;
  font: var(--si-font-aux);
  color: var(--si-ink-3);
}
@media (max-width: 720px) {
  .tb-picker {
    flex-direction: column;
    align-items: flex-start;
    padding: 18px;
  }
}
</style>
