<script setup lang="ts">
import type { BidReviewState } from '@/api/bid'

// 清单卡片行：顶部一行是“投标人 · 类别 · 页码”扫描锚点，主体是清晰加粗的事项标题；已过目项整体视觉退后。
defineProps<{
  label: string
  selected: boolean
  state: BidReviewState
  markable: boolean
  importantScan?: boolean
  level?: string
  bidder?: string
  category?: string
  page?: string
}>()
const emit = defineEmits<{ select: []; read: [] }>()
</script>
<template>
  <div class="review-row" :class="[state, { selected, todo: state === 'pending' && markable, severe: level === 'severe' }]">
    <button
      v-if="markable && (state === 'pending' || state === 'confirmed')"
      type="button"
      class="circle"
      :class="state"
      :aria-label="state === 'pending' ? '标为已读：' + label : '标回未读：' + label"
      @click="emit('read')"
    >{{ state === 'confirmed' ? '✓' : '' }}</button>
    <span v-else class="circle" :class="state" aria-hidden="true">{{ state === 'dismissed' ? '×' : state === 'clarify' ? '⚑' : '' }}</span>
    <button type="button" class="row-body" :aria-pressed="selected" @click="emit('select')">
      <span v-if="bidder || category || page || importantScan || state === 'clarify'" class="row-top">
        <span v-if="bidder" class="who">{{ bidder }}</span>
        <span v-if="category" class="cat">{{ category }}</span>
        <span v-if="importantScan" class="tag warn">关键页低置信</span>
        <span v-if="state === 'clarify'" class="tag clarify">待澄清</span>
        <span v-if="page" class="pg">{{ page }}</span>
      </span>
      <b class="title">{{ label }}</b>
      <small v-if="$slots.default && !bidder && !category && !page" class="fallback"><slot /></small>
    </button>
  </div>
</template>
<style scoped>
.review-row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 11px 12px;
  margin: 0 8px 6px;
  border: 1px solid var(--si-hair-faint);
  border-inline-start: 3px solid transparent;
  border-radius: var(--si-radius-control);
  background: var(--si-surface-1);
  transition: background-color .14s ease, border-color .14s ease, box-shadow .14s ease;
}
.review-row:hover {
  border-color: var(--si-hair);
  box-shadow: var(--si-shadow-1);
}
.review-row.severe {
  border-inline-start-color: var(--si-danger);
}
.review-row.selected {
  border-color: var(--si-brand-line);
  border-inline-start-color: var(--si-brand);
  background: var(--si-blue-tint);
  box-shadow: var(--si-shadow-1);
}
.review-row.confirmed,
.review-row.dismissed {
  background: transparent;
  border-color: transparent;
  opacity: .72;
}
.review-row.confirmed:hover,
.review-row.dismissed:hover {
  background: var(--si-surface-1);
  opacity: .95;
}
.review-row.confirmed.selected,
.review-row.dismissed.selected {
  background: var(--si-blue-tint);
  border-color: var(--si-brand-line);
  border-inline-start-color: var(--si-brand);
  opacity: 1;
}
.circle {
  box-sizing: border-box;
  flex: none;
  width: 18px;
  height: 18px;
  margin-top: 2px;
  display: grid;
  place-items: center;
  border-radius: 50%;
  border: 1.5px solid var(--si-hair-strong);
  background: var(--si-surface-1);
  color: var(--si-ink-3);
  padding: 0;
  font: var(--si-font-badge);
  line-height: 1;
}
button.circle { cursor: pointer; }
button.circle:hover { border-color: var(--si-brand); color: var(--si-brand); }
.circle.confirmed {
  background: var(--si-ok-soft);
  border-color: transparent;
  color: var(--si-ok-ink);
}
.circle.clarify {
  background: var(--si-warn-soft);
  border-color: transparent;
  color: var(--si-warn-ink);
}
.circle.dismissed {
  background: var(--si-surface-2);
  border-color: transparent;
  color: var(--si-ink-4);
}
.row-body {
  padding: 0;
  display: grid;
  gap: 5px;
  flex: 1;
  min-width: 0;
  background: none;
  border: 0;
  text-align: start;
  cursor: pointer;
}
.row-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  min-width: 0;
}
.who {
  display: inline-block;
  padding: 1px 6px;
  border-radius: var(--si-radius-tag);
  background: var(--si-surface-2);
  color: var(--si-ink-2);
  font: var(--si-font-badge);
  max-width: 120px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.selected .who {
  background: var(--si-surface-1);
  color: var(--si-blue-ink);
}
.cat {
  font: var(--si-font-badge);
  color: var(--si-ink-3);
}
.pg {
  margin-inline-start: auto;
  font: var(--si-font-badge);
  color: var(--si-ink-4);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.tag {
  padding: 1px 6px;
  border-radius: var(--si-radius-tag);
  font: var(--si-font-badge);
  white-space: nowrap;
}
.tag.warn {
  background: var(--si-warn-soft);
  color: var(--si-warn-ink);
}
.tag.clarify {
  background: var(--si-warn-soft);
  color: var(--si-warn-ink);
}
.title {
  font: var(--si-font-label);
  font-weight: 500;
  color: var(--si-ink-2);
  overflow-wrap: anywhere;
  line-height: 1.45;
}
.todo .title {
  font-weight: 600;
  color: var(--si-ink-1);
}
.severe .title {
  color: var(--si-danger-ink);
}
.confirmed .title,
.dismissed .title {
  font-weight: 400;
  color: var(--si-ink-3);
}
.dismissed .title {
  text-decoration: line-through;
}
.fallback {
  display: block;
  color: var(--si-ink-3);
  font: var(--si-font-badge);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
button:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 1px; }
</style>
