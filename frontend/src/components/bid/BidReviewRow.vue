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
      :aria-label="state === 'pending' ? '标为已过目：' + label : '标回未过目：' + label"
      @click="emit('read')"
    >{{ state === 'confirmed' ? '✓' : '' }}</button>
    <span v-else class="circle" :class="state" aria-hidden="true">{{ state === 'dismissed' ? '×' : state === 'clarify' ? '⚑' : '' }}</span>
    <button type="button" class="row-body" :aria-pressed="selected" @click="emit('select')">
      <span class="title-line">
        <b class="title">{{ label }}</b>
        <span v-if="state === 'clarify'" class="status-tag clarify">拟澄清</span>
        <span v-else-if="importantScan" class="status-tag warn">低置信</span>
      </span>
      <span v-if="bidder || category || page" class="row-sub">
        <span v-if="bidder" class="who">{{ bidder }}</span>
        <span v-if="category" class="cat">{{ category }}</span>
        <span v-if="page" class="pg">{{ page }}</span>
      </span>
      <small v-else-if="$slots.default" class="fallback"><slot /></small>
    </button>
  </div>
</template>
<style scoped>
.review-row {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 10px 14px 10px 12px;
  margin: 0;
  border: 0;
  border-bottom: 1px solid var(--si-hair-faint);
  border-inline-start: 2px solid transparent;
  background: transparent;
  transition: background-color .14s ease, border-color .14s ease;
}
.review-row:hover {
  background: var(--si-hover-bg);
}
.review-row.severe {
  border-inline-start-color: var(--si-danger-line);
}
.review-row.selected {
  border-inline-start-color: var(--si-brand);
  background: var(--si-blue-tint);
}
.review-row.confirmed,
.review-row.dismissed {
  opacity: .68;
}
.review-row.confirmed:hover,
.review-row.dismissed:hover {
  opacity: .94;
}
.review-row.confirmed.selected,
.review-row.dismissed.selected {
  background: var(--si-blue-tint);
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
.title-line {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
}
.row-sub {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  font: var(--si-font-badge);
  color: var(--si-ink-3);
}
.who {
  color: var(--si-ink-2);
  max-width: 130px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.selected .who {
  color: var(--si-blue-ink);
}
.cat {
  color: var(--si-ink-4);
}
.pg {
  margin-inline-start: auto;
  color: var(--si-ink-4);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.status-tag {
  flex: none;
  padding: 0 5px;
  border-radius: var(--si-radius-tag);
  font: var(--si-font-badge);
  white-space: nowrap;
}
.status-tag.warn,
.status-tag.clarify {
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
