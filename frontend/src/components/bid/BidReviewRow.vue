<script setup lang="ts">
import { ChevronRight } from '@lucide/vue'
import type { BidReviewState } from '@/api/bid'
defineProps<{ label:string; selected:boolean; state:BidReviewState; markable:boolean; importantScan?:boolean }>()
const emit = defineEmits<{ select:[]; read:[] }>()
</script>
<template>
  <div class="review-row" :class="{ selected, unread:state==='pending' && markable }">
    <button v-if="markable && (state==='pending' || state==='confirmed')" type="button" class="circle" :class="state"
      :aria-label="state==='pending' ? '标为已读：'+label : '标回未读：'+label" @click="emit('read')">{{ state==='confirmed' ? '✓' : '' }}</button>
    <span v-else class="circle" :class="state" aria-hidden="true">{{ state==='dismissed' ? '×' : state==='clarify' ? '⚑' : '' }}</span>
    <button type="button" class="row-body" :aria-pressed="selected" @click="emit('select')">
      <span><b :class="{ dismissed:state==='dismissed' }">{{ label }}</b><small><slot /><span v-if="importantScan" class="scan">关键页低置信</span><span v-if="state==='clarify'" class="clarify">待澄清</span></small></span>
      <ChevronRight :size="14" aria-hidden="true" />
    </button>
  </div>
</template>
<style scoped>
.review-row {display:flex;align-items:flex-start;gap:6px;padding:7px 9px 7px 11px;border-bottom:1px solid var(--si-hair-faint);border-inline-start:2px solid transparent;}
.review-row:hover {background:var(--si-hover-bg);} .review-row.selected{border-inline-start-color:var(--si-brand);background:var(--si-zone-l);}
.circle {box-sizing:border-box;flex:none;width:16px;height:16px;margin-top:3px;display:grid;place-items:center;border-radius:50%;border:1px solid var(--si-trip-idle);background:var(--si-surface-1);color:var(--si-ink-3);padding:0;font:var(--si-font-caption);line-height:1;}
button.circle{cursor:pointer;} .circle.confirmed,.circle.clarify,.circle.dismissed{background:var(--si-surface-2);border-color:var(--si-hair);}
.row-body {padding:0;display:flex;justify-content:space-between;align-items:center;gap:5px;flex:1;min-width:0;background:none;border:0;color:var(--si-ink-1);text-align:start;cursor:pointer;}
.row-body span:first-child{min-width:0;overflow-wrap:anywhere;} .row-body svg {flex:none;color:var(--si-ink-3);}
b {font:var(--si-font-label);} .unread b{font-weight:600;} .dismissed{text-decoration:line-through;color:var(--si-ink-3);}
small{display:block;color:var(--si-ink-3);font:var(--si-font-caption);}
.scan,.clarify{display:inline-block;background:var(--si-surface-2);color:var(--si-ink-2);padding:0 4px;margin-inline-start:4px;border-radius:var(--si-radius-tag);}
.scan{background:var(--si-warn-soft);color:var(--si-warn-ink);}
button:focus-visible{outline:2px solid var(--si-focus);outline-offset:1px;}
</style>
