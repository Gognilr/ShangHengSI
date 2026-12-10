<script setup lang="ts">
import { computed, ref } from 'vue'
import { BookOpen, Files, Layers, ChevronRight, FolderOpen } from '@lucide/vue'
import type { BidProject, BidConclusionData } from '@/api/bid'
import { scopeStatus } from './results'

const props = defineProps<{ project: BidProject; conclusion?: BidConclusionData; selected: string }>()
const emit = defineEmits<{ tender: []; files: [id: string]; bidder: [id: string]; clear: [] }>()
const expanded = ref(false)
const tender = computed(() => props.project.files.filter(f => !f.bidder_id))
const submitted = computed(() => props.project.files.filter(f => !!f.bidder_id))
const counts = computed(() => props.conclusion?.project_summary.counts)
const scopeState = computed(() => props.conclusion?.project_summary.state)
const viewed = computed(() => props.project.bidders.find(b => b.id === props.selected))
const visible = computed(() => expanded.value || props.project.bidders.length <= 4 ? props.project.bidders : props.project.bidders.slice(0, 4))
</script>

<template>
  <section class="desk si-card" aria-labelledby="material-desk-title">
    <header><h2 id="material-desk-title">材料桌</h2><span>仅核查已获准查阅的材料，不接收未启封的正式投标文件。</span></header>
    <div class="sources">
      <button type="button" class="source source-link" @click="emit('tender')">
        <span class="label"><BookOpen :size="16" />招标依据<ChevronRight class="end" :size="15" /></span>
        <b>{{ tender.length }} 份招标材料</b><span class="sub">{{ tender[0]?.name || '尚无招标文件' }}<template v-if="tender.length > 1"> 等</template></span>
      </button>
      <div class="source"><span class="label"><Files :size="16" />投标材料</span>
        <b>{{ project.bidders.length }} 家 · {{ submitted.length }} 份文件</b>
        <span class="sub">{{ submitted.filter(f => f.state === 'done').length }} 份已读取<template v-if="submitted.some(f => f.state !== 'done')"> · 其余待处理</template></span>
      </div>
      <div class="source"><span class="label"><Layers :size="16" />本次检查范围</span>
        <b>{{ counts ? '已纳入 ' + counts.files + ' 份文件' : conclusion ? '覆盖范围未知' : '正在读取范围' }}</b>
        <span class="sub">{{ conclusion?.collusion?.coverage === 'partial' ? '跨家比对仅覆盖部分材料' : scopeState ? scopeStatus[scopeState] ?? '检查状态待核对' : '以本次检查记录为准' }}</span>
      </div>
    </div>
    <div class="filters" aria-label="投标人筛选">
      <button type="button" :aria-pressed="!selected" @click="emit('clear')">全项目</button>
      <button v-for="b in visible" :key="b.id" type="button" :aria-pressed="selected === b.id" :title="b.name" @click="emit('bidder', b.id)">
        <span class="code">{{ b.code.replace(/[（）()]/g, '') }}</span>{{ b.short || b.name }}
      </button>
      <button v-if="project.bidders.length > 4" type="button" :aria-expanded="expanded" @click="expanded = !expanded">{{ expanded ? '收起' : '另 ' + (project.bidders.length - 4) + ' 家' }}</button>
      <button v-if="viewed" type="button" class="files" @click="emit('files', viewed.id)"><FolderOpen :size="14" />查看{{ viewed.short || viewed.name }}的文件</button>
    </div>
  </section>
</template>

<style scoped>
.desk { margin-top: 18px; padding: 14px 18px 10px; box-shadow: none; }
header,.label,.filters,.filters button { display: flex; align-items: center; gap: 8px; }
header { flex-wrap: wrap; gap: 4px 14px; }
h2 { margin: 0; font: var(--si-font-h2); color: var(--si-ink-1); }
header > span,.sub { font: var(--si-font-caption); color: var(--si-ink-3); }
.sources { display: grid; grid-template-columns: repeat(3, minmax(0,1fr)); margin: 12px 0 10px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-control); overflow:hidden; }
.source { min-width: 0; padding: 10px 16px; display: grid; gap: 2px; border: 0; text-align: start; background: var(--si-surface-1); }
.source + .source { border-left: 1px solid var(--si-hair); }
.source-link { cursor: pointer; }
.source-link:hover { background: var(--si-hover-bg); }
.label { font: var(--si-font-caption); color: var(--si-ink-3); }
.label > svg { color: var(--si-blue-ink); }
.end { margin-left: auto; }
.source b { color: var(--si-ink-1); font: var(--si-font-h3); font-variant-numeric: tabular-nums; }
.sub { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.filters { flex-wrap: wrap; gap: 4px; }
.filters button { max-width:100%; padding:4px 8px; border:1px solid transparent; border-radius:var(--si-radius-sm); background:transparent; cursor:pointer; color:var(--si-ink-2); font:var(--si-font-meta); overflow-wrap:anywhere; }
.filters button[aria-pressed="true"] { border-color:var(--si-hair); color:var(--si-blue-ink); background:var(--si-select-bg); }
.filters button:hover { background:var(--si-hover-bg); }
.code { font:var(--si-font-code-sm); color:var(--si-ink-3); }
.filters .files { margin-left:auto; color:var(--si-blue-ink); }
button:focus-visible { outline: 2px solid var(--si-focus); outline-offset:-2px; }
@media (max-width:780px) { .sources { grid-template-columns:minmax(0,1fr); } .source + .source { border-left:0; border-top:1px solid var(--si-hair); } }
</style>
