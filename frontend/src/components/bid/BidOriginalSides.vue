<script setup lang="ts">
import { computed, inject, ref, watch } from 'vue'
import { ChevronLeft, ChevronRight, ExternalLink } from '@lucide/vue'
import { bidResultsKey, scopePlace } from './results'
import type { OriginalSource } from './reviewWorkspace'
const props=defineProps<{tender:OriginalSource[];bid:OriginalSource[];bidder:string}>()
const ctx=inject(bidResultsKey)!
const positions=ref([0,0])
watch(() => [props.tender, props.bid], () => {positions.value=[0,0]})
const panels=computed(() => [
 {title:'招标原文', subtitle:'招标要求', entries:props.tender},
 {title:'投标原文', subtitle:props.bidder || '投标响应', entries:props.bid},
].map((side,i)=>({...side,n:positions.value[i]??0,source:side.entries[positions.value[i]??0]})))
</script>
<template>
      <div class="sides">
        <article v-for="(panel,i) in panels" :key="panel.title" :aria-label="panel.title">
          <header><span class="stripe" :class="i?'bid':''"/><h4>{{ panel.title }}</h4><small>{{ panel.subtitle }}</small></header>
          <div v-if="panel.source">
            <div class="origin"><b>{{ scopePlace(panel.source,ctx.fileNames.value) || '未记录来源位置' }}</b>
              <button v-if="panel.source.file_id && panel.source.page && panel.source.renderable && ctx.renderable.value[panel.source.file_id]" type="button" class="link" :aria-label="'打开'+panel.title+'原件页'" @click="ctx.openPage(panel.source.file_id,panel.source.page,panel.source.loc)"><ExternalLink :size="13"/>原件页</button>
            </div>
            <blockquote v-if="panel.source.text">{{ panel.source.text }}</blockquote>
            <p v-else class="absent">有来源记录，未保存原文片段。</p>
            <small v-if="!panel.source.file_id || !panel.source.page || !panel.source.renderable || !ctx.renderable.value[panel.source.file_id]" class="absent">无可预览原件页，请按所列出处核对。</small>
            <nav v-if="panel.entries.length>1" :aria-label="panel.title+'位置'">
              <button type="button" :disabled="!panel.n" :aria-label="panel.title+'上一处'" @click="positions[i]=panel.n-1"><ChevronLeft :size="14"/></button>
              {{ panel.n+1 }} / {{ panel.entries.length }}
              <button type="button" :disabled="panel.n+1===panel.entries.length" :aria-label="panel.title+'下一处'" @click="positions[i]=panel.n+1"><ChevronRight :size="14"/></button>
            </nav>
          </div>
          <p v-else class="absent">未记录{{ panel.title }}片段或定位。{{ i ? '请核对原件。' : '结构化摘要不是原文。' }}</p>
        </article>
      </div>
</template>
<style scoped>
.source-review { min-width:0;margin-block:12px; }
.verdict {display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:0 0 12px;color:var(--si-ink-2);font:var(--si-font-label);}
.verdict p {flex-basis:100%;margin:0;font:var(--si-font-body);}
.sides {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;}
article { min-width:0;padding:14px;border:1px solid var(--si-hair);border-radius:var(--si-radius-control);background:var(--si-surface-1); }
header,.origin,nav,.link {display:flex;align-items:center;gap:6px;flex-wrap:wrap;}
h4 {margin:0;font:var(--si-font-h3);color:var(--si-ink-1);}
header small,.absent,nav {font:var(--si-font-meta);color:var(--si-ink-3);}
.stripe {width:3px;height:15px;background:var(--si-warn);} .stripe.bid {background:var(--si-brand);}
.origin {margin:10px 0;color:var(--si-ink-2);font:var(--si-font-meta);overflow-wrap:anywhere;justify-content:space-between;}
blockquote {white-space:pre-wrap;overflow-wrap:anywhere;margin:8px 0;font:var(--si-font-body);color:var(--si-ink-1);}
button {border:1px solid var(--si-hair);padding:3px 6px;border-radius:var(--si-radius-sm);background:var(--si-surface-1);color:var(--si-blue-ink);cursor:pointer;}
button:disabled {color:var(--si-ink-4);cursor:default;} button:focus-visible {outline:2px solid var(--si-focus);}
nav {justify-content:flex-end;margin-top:8px;}
@media(max-width:760px){.sides{grid-template-columns:minmax(0,1fr);}}
</style>
