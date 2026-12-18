<script setup lang="ts">
import { computed, inject, ref, watch } from 'vue'
import { ChevronLeft, ChevronRight, ExternalLink } from '@lucide/vue'
import { bidResultsKey, scopePlace } from './results'
import type { OriginalSource } from './reviewWorkspace'

const props=defineProps<{tender:OriginalSource[];bid:OriginalSource[];bidder:string;bidderId?:string}>()
const emit=defineEmits<{tender:[];files:[id:string]}>()
const ctx=inject(bidResultsKey)!
const positions=ref([0,0])
watch(() => [props.tender, props.bid], () => {positions.value=[0,0]})
const panels=computed(() => [
 {title:'招标原文', subtitle:'招标要求', entries:props.tender},
 {title:'投标原文', subtitle:props.bidder || '投标响应', entries:props.bid},
].map((side,i)=>({...side,i,n:positions.value[i]??0,source:side.entries[positions.value[i]??0]})))
// 只有一侧有原文时，有内容的一侧占满宽度，空的一侧缩成一行说明
const solo=computed(()=>panels.value.filter(p=>p.source).length===1)
const shown=computed(()=>solo.value ? panels.value.filter(p=>p.source) : panels.value)
const missing=computed(()=>solo.value ? panels.value.filter(p=>!p.source) : [])
// 只高亮两侧原文中取值不同的完整数字/日期/期限，不改写原文，也不推断适用性。
const term=/(?:[0-9０-９]+(?:[.．年月日/－-][0-9０-９]+)*[%％年月日天小时周元]?)|(?:[零〇一二三四五六七八九十百千万两]+(?:个日历日|个工作日|日历日|工作日|天|小时|周|月|年))/gu
function segments(text:string, other?:string) {
  if (!other) return [{text,hit:false}]
  const values=new Set(other.match(term)??[])
  if (!values.size) return [{text,hit:false}]
  const out:{text:string;hit:boolean}[]=[]
  let at=0
  for(const m of text.matchAll(term)){
    out.push({text:text.slice(at,m.index),hit:false},{text:m[0],hit:!values.has(m[0])})
    at=m.index+m[0].length
  }
  out.push({text:text.slice(at),hit:false})
  return out
}
</script>
<template>
  <div class="sides-shell">
    <div class="sides" :class="{ solo }">
      <article v-for="panel in shown" :key="panel.title" :aria-label="panel.title" :class="{ bidder:panel.i===1 }">
        <header>
          <h4>{{ panel.title }}<small v-if="panel.i===1">{{ panel.subtitle }}</small></h4>
          <nav v-if="panel.entries.length>1" :aria-label="panel.title+'位置'">
            <button type="button" :disabled="!panel.n" :aria-label="panel.title+'上一处'" @click="positions[panel.i]=panel.n-1"><ChevronLeft :size="14"/></button>
            <span>{{ panel.n+1 }}/{{ panel.entries.length }}</span>
            <button type="button" :disabled="panel.n+1===panel.entries.length" :aria-label="panel.title+'下一处'" @click="positions[panel.i]=panel.n+1"><ChevronRight :size="14"/></button>
          </nav>
          <button v-if="panel.source?.file_id && panel.source.page && panel.source.renderable && ctx.renderable.value[panel.source.file_id]" type="button" class="open-btn"
            :aria-label="'打开'+panel.title+'原件页'" @click="ctx.openPage(panel.source.file_id,panel.source.page,panel.source.loc)"><ExternalLink :size="13"/>查看原件页</button>
        </header>
        <div class="source-content" v-if="panel.source">
          <b class="origin">{{ scopePlace(panel.source,ctx.fileNames.value) || '未记录来源位置' }}</b>
          <blockquote v-if="panel.source.text"><template v-for="(part,k) in segments(panel.source.text,panels[1-panel.i]?.source?.text)" :key="k"><mark v-if="part.hit">{{ part.text }}</mark><template v-else>{{ part.text }}</template></template></blockquote>
          <p v-else class="absent">有来源记录，未保存原文片段。</p>
          <small v-if="!panel.source.file_id || !panel.source.page || !panel.source.renderable || !ctx.renderable.value[panel.source.file_id]" class="absent">无可预览原件页，请按所列出处核对。</small>
        </div>
        <div class="source-content" v-else>
          <p class="absent">未记录{{ panel.title }}片段或定位。{{ panel.i ? '请核对原件。' : '结构化摘要不是原文。' }}</p>
          <button v-if="!panel.i" type="button" @click="emit('tender')">查看招标材料</button>
          <button v-else-if="bidderId" type="button" @click="emit('files',bidderId)">查看本家材料</button>
        </div>
      </article>
    </div>
    <p v-for="panel in missing" :key="panel.title" class="slim"><span>{{ panel.title }}：未记录对应原文片段或定位</span>
      <button v-if="!panel.i" type="button" @click="emit('tender')">查看招标材料</button>
      <button v-else-if="bidderId" type="button" @click="emit('files',bidderId)">查看本家材料</button></p>
  </div>
</template>
<style scoped>
.sides-shell { container-type: inline-size; display: flex; flex-direction: column; gap: 10px; }
.sides { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.sides.solo { grid-template-columns: minmax(0, 1fr); }
.slim { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin: 0; padding: 9px 14px; border: 1px dashed var(--si-hair); border-radius: var(--si-radius-control); background: var(--si-surface-1); color: var(--si-ink-3); font: var(--si-font-meta); }
article { min-width: 0; border: 1px solid var(--si-hair); border-radius: var(--si-radius-card); background: var(--si-paper); box-shadow: var(--si-shadow-1); overflow: hidden; }
header, nav, button { display: flex; align-items: center; gap: 5px; }
header { padding: 11px 16px; background: var(--si-surface-2); border-bottom: 1px solid var(--si-hair-faint); flex-wrap: wrap; }
.bidder header { background: var(--si-zone-l); }
h4 { margin: 0 auto 0 0; color: var(--si-ink-1); font: var(--si-font-h4); }
h4 small { display: inline-block; margin-inline-start: 8px; padding: 1px 8px; color: var(--si-blue-ink); background: var(--si-surface-1); border-radius: var(--si-radius-badge); font: var(--si-font-badge); font-weight: 500; }
.source-content { padding: 16px 18px 18px; }
.absent, .origin, nav { color: var(--si-ink-3); font: var(--si-font-meta); }
.origin { display: block; margin-bottom: 10px; overflow-wrap: anywhere; font-weight: 500; color: var(--si-ink-3); }
.sides blockquote { white-space: pre-wrap; overflow-wrap: anywhere; margin: 0; padding: 12px 14px; border-radius: var(--si-radius-sm); background: var(--si-card-2); font: var(--si-font-reading); color: var(--si-paper-ink); }
mark { background: var(--si-warn-soft); color: var(--si-warn-ink); padding: 0 2px; border-radius: 3px; box-shadow: inset 0 -2px var(--si-warn); }
button { min-height: 26px; border: 1px solid var(--si-hair); padding: 3px 9px; border-radius: var(--si-radius-sm); background: var(--si-surface-1); color: var(--si-blue-ink); cursor: pointer; font: var(--si-font-badge); }
button:hover:not(:disabled) { background: var(--si-blue-tint); border-color: var(--si-brand-line); }
.open-btn { border-color: var(--si-brand-line); background: var(--si-surface-1); font-weight: 600; }
button:disabled { color: var(--si-ink-4); cursor: default; } button:focus-visible { outline: 2px solid var(--si-focus); }
nav { white-space: nowrap; font-variant-numeric: tabular-nums; }
@container (width < 700px) { .sides { grid-template-columns: minmax(0, 1fr); } }
</style>
