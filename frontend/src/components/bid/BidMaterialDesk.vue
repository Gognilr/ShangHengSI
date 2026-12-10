<script setup lang="ts">
import { computed, inject, ref } from 'vue'
import { BookOpen, Files, Layers, ChevronRight, FolderOpen } from '@lucide/vue'
import type { BidFile, BidProject, BidConclusionData, BidManualAction } from '@/api/bid'
import { bidResultsKey, scopeStatus } from './results'
import { fileReadState } from './materialState'

const props = defineProps<{ project: BidProject; conclusion?: BidConclusionData; selected: string }>()
const emit = defineEmits<{ tender: []; files: [id: string]; bidder: [id: string]; clear: [] }>()
const expanded = ref(false)
const tender = computed(() => props.project.files.filter(f => !f.bidder_id))
const submitted = computed(() => props.project.files.filter(f => !!f.bidder_id))
const ctx = inject(bidResultsKey)!
const showGaps = ref(false)
// 记录可能属上次检查：文件“已解析”不能解释成每一页都已进入这次比对。
const readIssues = computed(() => {
  const byFile = new Map<string, BidManualAction[]>()
  for (const a of props.conclusion?.project_summary?.manual_actions ?? []) {
    if (!a.file_id || !['pending_scan', 'empty_scan', 'scan_limit', 'unread_file'].includes(a.type)) continue
    const list = byFile.get(a.file_id) ?? []
    list.push(a); byFile.set(a.file_id, list)
  }
  return byFile
})
function rowFor(f: BidFile) {
  const state = fileReadState(f), issues = readIssues.value.get(f.id) ?? []
  // 有实际定位则使用它；单纯打开文件首页不称为证据定位。
  const first = issues.find(a => a.page && a.page > 0 && a.page <= (f.page_count ?? 0)) ?? issues[0]
  const hasPage = f.original_deleted === false && f.needs_password === false && !!ctx.renderable.value[f.id] && (f.page_count ?? 0) > 0
  const page = hasPage && first?.page && first.page > 0 && first.page <= f.page_count!
    ? { n: first.page, loc: first.loc, label: `查看原件第 ${first.page} 页` }
    : hasPage ? { n: 1, loc: null, label: '查看原件首页' } : null
  const where = first?.page ? `第 ${first.page} 页：` : first?.image ? `第 ${first.image} 张图片：` : ''
  const reason = state.key === 'password' ? '需提供 PDF 打开密码后才能解析。'
    : state.key === 'failed' ? f.error || '未记录具体失败原因。'
    : state.key === 'waiting' ? '尚无解析结果，未记录该文件的队列状态。'
    : state.key === 'done' && first ? `本次检查记录：${where}${first.reason || first.text}${issues.length > 1 ? `（共 ${issues.length} 处，见人工核对）` : ''}`
    : '当前记录不足以判断文件是否已解析。'
  return {file:f, state, gap:state.key !== 'done' || !!issues.length, reason, page}
}
const rows = computed(() => submitted.value.map(rowFor))
const gaps = computed(() => rows.value.filter(row => row.gap))
const readSummary = computed(() => {
  const parsed = rows.value.filter(r => r.state.key === 'done'), limited = parsed.filter(r => r.gap).length
  const counts = new Map<string, number>()
  for (const {state} of gaps.value) if (state.key !== 'done') counts.set(state.label, (counts.get(state.label) ?? 0) + 1)
  return [`已解析 ${parsed.length} 份${limited ? `（其中 ${limited} 份有识读缺口）` : ''}`, ...[...counts].map(([label, n]) => `${label} ${n} 份`)].join(' · ')
})
const counts = computed(() => props.conclusion?.project_summary.counts)
const scopeState = computed(() => props.conclusion?.project_summary.state)
const coverageLabel = computed(() => {
  if (props.conclusion?.collusion?.coverage === 'partial') return '跨家比对仅覆盖部分材料'
  if (props.conclusion && props.conclusion.collusion?.coverage !== 'complete') return '跨家比对范围待核实'
  return scopeState.value ? scopeStatus[scopeState.value] ?? '检查状态待核对' : '以本次检查记录为准'
})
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
      <component :is="gaps.length ? 'button' : 'div'" class="source" :class="{ 'source-link': gaps.length }"
        :type="gaps.length ? 'button' : undefined" :aria-expanded="gaps.length ? showGaps : undefined"
        :aria-controls="gaps.length ? 'material-read-gaps' : undefined" @click="gaps.length && (showGaps = !showGaps)">
        <span class="label"><Files :size="16" />投标材料<ChevronRight v-if="gaps.length" class="end" :class="{ down: showGaps }" :size="15" /></span>
        <b>{{ project.bidders.length }} 家 · {{ submitted.length }} 份文件</b>
        <span class="sub read-summary">{{ readSummary }}</span>
      </component>
      <div class="source"><span class="label"><Layers :size="16" />本次检查范围</span>
        <b>{{ counts ? '已纳入 ' + counts.files + ' 份文件' : conclusion ? '覆盖范围未知' : '正在读取范围' }}</b>
        <span class="sub">{{ coverageLabel }}</span>
      </div>
    </div>
    <ul v-if="gaps.length" v-show="showGaps" id="material-read-gaps" class="gaps" aria-label="需核对读取状态的投标文件">
      <li v-for="{file:f, state, page, reason} in gaps" :key="f.id">
        <div><b>{{ f.name }}</b><span>{{ ctx.shorts.value[f.bidder_id!] || '投标人未记录' }} · {{ state.label }}</span>
          <p>{{ reason }}</p></div>
        <button v-if="page" type="button" class="file-link" :aria-label="`${f.name}：${page.label}`" @click="ctx.openPage(f.id, page.n, page.loc)">{{ page.label }}</button>
        <span v-else>{{ f.original_deleted ? '原件已按保留期清理。' : '无可预览原件页' }}</span>
      </li>
    </ul>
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
.sub.read-summary { white-space: normal; }
.down { transform: rotate(90deg); }
.gaps { margin: 0 0 10px; padding: 0; list-style: none; }
.gaps li { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 4px 12px; padding: 8px 4px; border-bottom: 1px solid var(--si-hair-faint); }
.gaps li > div { min-width: 0; overflow-wrap: anywhere; }
.gaps b { font: var(--si-font-label); color: var(--si-ink-1); margin-inline-end: 8px; }
.gaps span,.gaps p { font: var(--si-font-caption); color: var(--si-ink-3); }
.gaps p { margin: 0; }
.file-link { padding: 4px; border: 0; background: none; color: var(--si-blue-ink); font: var(--si-font-meta); cursor: pointer; }
.file-link:hover { text-decoration: underline; }
.filters { flex-wrap: wrap; gap: 4px; }
.filters button { max-width:100%; padding:4px 8px; border:1px solid transparent; border-radius:var(--si-radius-sm); background:transparent; cursor:pointer; color:var(--si-ink-2); font:var(--si-font-meta); overflow-wrap:anywhere; }
.filters button[aria-pressed="true"] { border-color:var(--si-hair); color:var(--si-blue-ink); background:var(--si-select-bg); }
.filters button:hover { background:var(--si-hover-bg); }
.code { font:var(--si-font-code-sm); color:var(--si-ink-3); }
.filters .files { margin-left:auto; color:var(--si-blue-ink); }
button:focus-visible { outline: 2px solid var(--si-focus); outline-offset:-2px; }
@media (max-width:780px) { .sources { grid-template-columns:minmax(0,1fr); } .source + .source { border-left:0; border-top:1px solid var(--si-hair); } }
</style>
