<script setup lang="ts">
import { inject, ref } from 'vue'
import type { BidSigning, BidSignMark } from '@/api/bid'
import { bidResultsKey } from './results'

const props = defineProps<{ entry: BidSigning; disabled?: boolean; managed?: boolean }>()
const emit = defineEmits<{ request: [next: BidSignMark] }>()
const ctx = inject(bidResultsKey)!
const pending = ref(false)
const marks = [{ value: 'stamped', label: '已盖章' }, { value: 'missing', label: '缺章' }, { value: 'unclear', label: '看不清' }] as const
async function mark(next: BidSignMark) {
  if (pending.value || props.disabled) return
  if (props.managed) { emit('request', next); return }
  pending.value = true
  try { await ctx.markSigning([props.entry], props.entry.mark === next ? null : next) }
  finally { pending.value = false }
}
</script>

<template>
  <div class="marks" role="radiogroup" :aria-label="entry.title + ' 的人工签章标注'">
    <button v-for="m in marks" :key="m.value" type="button" role="radio" :aria-checked="entry.mark === m.value"
      :class="m.value" :disabled="pending || disabled" @click="mark(m.value)">{{ m.label }}</button>
  </div>
</template>

<style scoped>
.marks { display: flex; flex-wrap: wrap; gap: 4px; }
.marks button { padding: 5px 9px; min-height: 30px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-control); background: var(--si-surface-1); color: var(--si-ink-2); cursor: pointer; font: var(--si-font-meta); }
.marks button[aria-checked=true] { color: var(--si-blue-ink); border-color: var(--si-brand-line); background: var(--si-blue-tint); }
.marks button.missing[aria-checked=true] { color: var(--si-danger-ink); border-color: var(--si-danger); background: var(--si-danger-soft); }
.marks button.unclear[aria-checked=true] { color: var(--si-warn-ink); border-color: var(--si-warn-line); background: var(--si-warn-soft); }
.marks button:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; }
</style>
