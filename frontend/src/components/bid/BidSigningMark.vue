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
.marks { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 5px; }
.marks button { padding: 5px 6px; min-height: 30px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-sm); background: var(--si-surface-1); color: var(--si-ink-2); cursor: pointer; font: var(--si-font-badge); font-weight: 500; transition: background-color .14s ease, border-color .14s ease; }
.marks button:hover:not(:disabled) { background: var(--si-surface-2); }
.marks button[aria-checked=true] { color: var(--si-ok-ink); border-color: var(--si-ok); background: var(--si-ok-soft); font-weight: 600; }
.marks button.missing[aria-checked=true] { color: var(--si-danger-ink); border-color: var(--si-danger); background: var(--si-danger-soft); }
.marks button.unclear[aria-checked=true] { color: var(--si-warn-ink); border-color: var(--si-warn); background: var(--si-warn-soft); }
.marks button:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; }
</style>
