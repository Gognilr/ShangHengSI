<script setup lang="ts">
import { computed, inject, ref } from 'vue'
import { BookOpen, Files, Layers, ChevronRight, FolderOpen } from '@lucide/vue'
import type { BidFile, BidProject, BidConclusionData, BidManualAction } from '@/api/bid'
import { bidResultsKey, scopeStatus } from './results'
import { bidderCoverageGap } from './bidCoverage'
import { fileReadState } from './materialState'

const props = defineProps<{ project: BidProject; conclusion?: BidConclusionData; selected: string }>()
const emit = defineEmits<{ tender: []; files: [id: string]; bidder: [id: string]; clear: [] }>()
const onlyIssues = ref(false)
const badges = computed(() => Object.fromEntries((props.conclusion?.bidders ?? []).map(b => [b.id, b])))
const hasIssues = (id: string) => Boolean((badges.value[id]?.severe ?? 0) + (badges.value[id]?.hint ?? 0)) || bidderCoverageGap(props.project,props.conclusion,id)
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
const scopeText=computed(() => (counts.value ? '已纳入 '+counts.value.files+' 份 · ' : '') + coverageLabel.value)
const coverageWarn = computed(() => !!props.conclusion && props.conclusion.collusion?.coverage !== 'complete')
const viewed = computed(() => props.project.bidders.find(b => b.id === props.selected))
const visible = computed(() => props.project.bidders.filter(b => !onlyIssues.value || hasIssues(b.id)))
function toggleIssues() {
  onlyIssues.value = !onlyIssues.value
  if (onlyIssues.value && props.selected && !hasIssues(props.selected)) emit('clear')
}
</script>

<template>
  <section class="desk" aria-labelledby="material-desk-title">
    <h2 id="material-desk-title">材料桌</h2>
    <div class="sources">
      <button type="button" class="source source-link" @click="emit('tender')">
        <span class="label"><BookOpen :size="16" />招标依据<ChevronRight class="end" :size="15" /></span>
        <span class="sub" :title="tender[0]?.name">{{ tender.length }} 份<template v-if="!tender.length"> · 尚无招标文件</template></span>
      </button>
      <component :is="gaps.length ? 'button' : 'div'" class="source" :class="{ 'source-link': gaps.length }"
        :type="gaps.length ? 'button' : undefined" :aria-expanded="gaps.length ? showGaps : undefined"
        :aria-controls="gaps.length ? 'material-read-gaps' : undefined" @click="gaps.length && (showGaps = !showGaps)">
        <span class="label"><Files :size="16" />投标材料<ChevronRight v-if="gaps.length" class="end" :class="{ down: showGaps }" :size="15" /></span>
        <span class="sub read-summary" :title="readSummary">{{ readSummary }}</span>
      </component>
      <div class="source"><span class="label"><Layers :size="16" />本次检查范围</span>
        <span class="sub" :class="{ warn: coverageWarn }" :title="scopeText"><i v-if="coverageWarn" class="dot" aria-hidden="true" />{{ scopeText }}</span>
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
    <div class="filters">
      <div class="filter-scroll" role="group" aria-label="投标人筛选" :class="{ single: project.bidders.length > 4 }">
        <button type="button" :aria-pressed="!selected" @click="emit('clear')">全项目</button>
        <button v-for="b in visible" :key="b.id" type="button" :aria-pressed="selected === b.id" :title="b.name" :aria-label="b.code.replace(/[（）()]/g, '') + ' ' + (b.short || b.name)" :aria-describedby="hasIssues(b.id) ? 'bidder-counts-' + b.id : undefined" @click="emit('bidder', b.id)">
          <span class="code">{{ b.code.replace(/[（）()]/g, '') }}</span>{{ b.short || b.name }}
          <span v-if="hasIssues(b.id)" :id="'bidder-counts-' + b.id" class="counts"><span v-if="badges[b.id]?.severe" class="severity">严重 {{ badges[b.id]!.severe }}</span>
            <span v-if="badges[b.id]?.hint" class="caution">提示 {{ badges[b.id]!.hint }}</span><span v-if="bidderCoverageGap(project,conclusion,b.id)" class="caution">有缺口</span></span>
        </button>
        <span v-if="onlyIssues && !visible.length" class="sub">已列清单中没有标为严重或提示的投标人。</span>
      </div>
      <div class="filter-actions">
        <button type="button" :aria-pressed="onlyIssues" @click="toggleIssues">只看有异常</button>
        <button v-if="viewed" type="button" class="files" @click="emit('files', viewed.id)"><FolderOpen :size="14" />查看{{ viewed.short || viewed.name }}的文件</button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.desk { display:grid; grid-template-columns:auto minmax(0,1.4fr) minmax(0,1fr); gap:4px 8px; align-items:center; margin-top:0; padding:4px 10px; min-width:0; min-height:38px; box-sizing:border-box; border:1px solid var(--si-hair); border-radius:var(--si-radius-control); background:var(--si-surface-2); }
.label, .filters, .filters button { display:flex; align-items:center; gap:4px; }
h2 { margin:0; font:var(--si-font-label); color:var(--si-ink-1); white-space:nowrap; }
.sub { font: var(--si-font-caption); color: var(--si-ink-3); overflow-wrap: anywhere; }
.sub.warn { color: var(--si-warn-ink); }
.dot { display:inline-block; width:6px; height:6px; margin-inline-end:5px; border-radius:50%; background:var(--si-warn); vertical-align:middle; }
.sources { display: grid; grid-template-columns: auto minmax(0,1fr) minmax(0,1.25fr); margin:0; }
.source { min-width: 0; padding: 2px 5px; display: flex; min-height: 28px; align-items: center; flex-wrap: wrap; gap: 2px 8px; border: 0; text-align: start; background: transparent; }
.source + .source { border-left: 1px solid var(--si-hair); }
.source-link { cursor: pointer; }
.source-link:hover { background: var(--si-hover-bg); }
.label { font: var(--si-font-label-sm); color: var(--si-ink-2); }
.label > svg { color: var(--si-ink-3); flex: none; }
.end { color: var(--si-ink-3); }
.down { transform: rotate(90deg); }
.gaps { grid-column:1/-1; max-height:24vh; overflow:auto; margin: 0 0 5px; padding: 0; list-style: none; }
.gaps li { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 4px 12px; padding: 8px 4px; border-bottom: 1px solid var(--si-hair-faint); }
.gaps li > div { min-width: 0; overflow-wrap: anywhere; }
.gaps b { font: var(--si-font-label); color: var(--si-ink-1); margin-inline-end: 8px; }
.gaps span,.gaps p { font: var(--si-font-caption); color: var(--si-ink-3); }
.gaps p { margin: 0; }
.file-link { padding: 4px; border: 0; background: none; color: var(--si-blue-ink); font: var(--si-font-meta); cursor: pointer; }
.file-link:hover { text-decoration: underline; }
.filters { margin:0; grid-column:3; grid-row:1; gap:4px; min-width:0; }
.filter-scroll, .filter-actions { display:flex; align-items:center; flex-wrap:wrap; gap: 2px; }
.filter-scroll { flex:1; min-width:0; flex-wrap:nowrap; overflow-x:auto; scrollbar-width:thin; }
.filter-scroll > button { flex:none; white-space:nowrap; }
.filter-scroll.single { flex-wrap: nowrap; overflow-x: auto; }
.filter-scroll.single button { flex: none; white-space: nowrap; }
.counts { display:flex; gap:4px; }
.severity,.caution { white-space: nowrap; font: var(--si-font-caption); }
.severity { color: var(--si-danger-ink); }
.caution { color: var(--si-warn-ink); }
.filters button { max-width:100%; padding:3px 5px; border:1px solid transparent; border-radius:var(--si-radius-sm); background:transparent; cursor:pointer; color:var(--si-ink-2); font:var(--si-font-meta); overflow-wrap:anywhere; }
.filters button[aria-pressed="true"] { border-color:var(--si-brand-line); color:var(--si-blue-ink); background:var(--si-surface-1); font-weight:600; box-shadow:var(--si-shadow-1); }
.filters button:hover { background:var(--si-hover-bg); }
.code { font:var(--si-font-code-sm); color:var(--si-ink-3); }
.filters .files { margin-left:auto; color:var(--si-blue-ink); }
button:focus-visible { outline: 2px solid var(--si-focus); outline-offset:-2px; }
@media (max-width: 930px) {
  .desk { grid-template-columns:auto minmax(0,1fr); }
  .filters { grid-column:1/-1; grid-row:2; }
  .gaps { grid-row:3; }
}
@media (max-width: 640px) {
  .sources { grid-template-columns: minmax(0, 1fr); }
  .source + .source { border-inline-start: 0; border-top: 1px solid var(--si-hair); }
  .filters { align-items: start; flex-wrap: wrap; }
}
@media (min-width:931px) {
  .desk { grid-template-columns:auto minmax(0,1.55fr) minmax(0,1fr); }
  .source { flex-wrap:nowrap; }
  .source .label { flex:none;white-space:nowrap; }
  .source .sub { min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis; }
  .sources { grid-template-columns:auto minmax(0,.70fr) minmax(0,1.3fr); }
}
</style>
