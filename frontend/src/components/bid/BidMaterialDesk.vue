<script setup lang="ts">
import { computed, inject, ref } from 'vue'
import { BookOpen, Files, Layers, ChevronRight } from '@lucide/vue'
import type { BidFile, BidProject, BidConclusionData, BidManualAction } from '@/api/bid'
import { bidResultsKey, scopeStatus } from './results'
import { bidderCoverageGap } from './bidCoverage'
import { fileReadState } from './materialState'

const props = defineProps<{ project: BidProject; conclusion?: BidConclusionData; selected: string }>()
const emit = defineEmits<{ tender: []; tenderReader: []; files: [id: string]; bidderReader: [id: string]; allBiddersReader: []; bidder: [id: string]; clear: [] }>()
const onlyIssues = ref(false)
const badges = computed(() => Object.fromEntries((props.conclusion?.bidders ?? []).map(b => [b.id, b])))
const hasIssues = (id: string) => Boolean((badges.value[id]?.severe ?? 0) + (badges.value[id]?.hint ?? 0)) || bidderCoverageGap(props.project, props.conclusion, id)
const tender = computed(() => props.project.files.filter(f => !f.bidder_id))
const submitted = computed(() => props.project.files.filter(f => !!f.bidder_id))
const viewed = computed(() => props.project.bidders.find(b => b.id === props.selected))
const scopedFiles = computed(() => viewed.value ? submitted.value.filter(f => f.bidder_id === viewed.value!.id) : submitted.value)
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
  return { file: f, state, gap: state.key !== 'done' || !!issues.length, reason, page }
}
const scopedRows = computed(() => scopedFiles.value.map(rowFor))
const scopedGaps = computed(() => scopedRows.value.filter(row => row.gap))
const companyFilesLabel = computed(() => viewed.value ? `企业文件 · ${viewed.value.short || viewed.value.name}` : '企业文件')
const readSummary = computed(() => {
  const parsed = scopedRows.value.filter(r => r.state.key === 'done'), limited = parsed.filter(r => r.gap).length
  const counts = new Map<string, number>()
  for (const { state } of scopedGaps.value) if (state.key !== 'done') counts.set(state.label, (counts.get(state.label) ?? 0) + 1)
  const parts = [
    ...(!viewed.value && props.project.bidders.length ? [`${props.project.bidders.length} 家`] : []),
    `已解析 ${parsed.length} 份${limited ? `（${limited} 份有缺口）` : ''}`,
    ...[...counts].map(([label, n]) => `${label} ${n} 份`),
  ]
  return parts.join(' · ')
})
const counts = computed(() => props.conclusion?.project_summary.counts)
const scopeState = computed(() => props.conclusion?.project_summary.state)
const coverageLabel = computed(() => {
  if (props.conclusion?.collusion?.coverage === 'partial') return '部分覆盖'
  if (props.conclusion && props.conclusion.collusion?.coverage !== 'complete') return '范围待核实'
  return scopeState.value ? scopeStatus[scopeState.value] ?? '待核对' : '以本次记录为准'
})
const scopeFullText = computed(() => {
  const base = props.conclusion?.collusion?.coverage === 'partial' ? '跨家比对仅覆盖部分材料'
    : props.conclusion && props.conclusion.collusion?.coverage !== 'complete' ? '跨家比对范围待核实'
    : scopeState.value ? scopeStatus[scopeState.value] ?? '检查状态待核对' : '以本次检查记录为准'
  return (counts.value ? '已纳入 ' + counts.value.files + ' 份 · ' : '') + base
})
const scopeShortText = computed(() => (counts.value ? '已纳入 ' + counts.value.files + ' 份 · ' : '') + coverageLabel.value)
const coverageWarn = computed(() => !!props.conclusion && props.conclusion.collusion?.coverage !== 'complete')
const visible = computed(() => props.project.bidders.filter(b => !onlyIssues.value || hasIssues(b.id)))
function openCompanyFiles() {
  if (viewed.value) emit('bidderReader', viewed.value.id)
  else if (submitted.value.length) emit('allBiddersReader')
}
function toggleIssues() {
  onlyIssues.value = !onlyIssues.value
  if (onlyIssues.value && props.selected && !hasIssues(props.selected)) emit('clear')
}
</script>

<template>
  <section class="desk" aria-labelledby="material-desk-title">
    <div class="desk-split">
      <!-- 左栏：材料原件区（浅灰底） -->
      <div class="pane-materials">
        <div class="pane-head">
          <div class="desk-brand">
            <span class="brand-ic" aria-hidden="true"><Layers :size="14" :stroke-width="2" /></span>
            <h2 id="material-desk-title">材料桌</h2>
          </div>

          <button
            v-if="scopedGaps.length"
            type="button"
            class="scope-pill clickable"
            :class="{ warn: coverageWarn }"
            :aria-expanded="showGaps"
            aria-controls="material-read-gaps"
            :title="scopeFullText"
            @click="showGaps = !showGaps"
          >
            <i v-if="coverageWarn" class="dot warn" aria-hidden="true" />
            <span class="scope-text">{{ scopeShortText }}</span>
            <ChevronRight :size="12" class="scope-end" :class="{ down: showGaps }" />
          </button>
          <div v-else class="scope-pill" :class="{ warn: coverageWarn }" :title="scopeFullText">
            <i v-if="coverageWarn" class="dot warn" aria-hidden="true" />
            <span class="scope-text">{{ scopeShortText }}</span>
          </div>
        </div>

        <div class="source-btns">
          <button type="button" class="src-btn" @click="emit('tenderReader')">
            <BookOpen :size="14" class="src-ic" />
            <span class="src-name">招标文件</span>
            <span class="src-meta num" :title="tender[0]?.name">{{ tender.length }} 份<template v-if="!tender.length"> · 无</template></span>
            <ChevronRight :size="13" class="src-end" />
          </button>

          <button type="button" class="src-btn" :class="{ scoped: !!viewed }" :disabled="!scopedFiles.length" @click="openCompanyFiles">
            <Files :size="14" class="src-ic" />
            <span class="src-name" :title="companyFilesLabel">{{ companyFilesLabel }}</span>
            <span class="src-meta num" :title="readSummary">{{ readSummary }}</span>
            <ChevronRight :size="13" class="src-end" />
          </button>
        </div>
      </div>

      <!-- 右栏：全项目 + 企业胶囊自由多排区 + 异常筛选 -->
      <div class="pane-bidders" role="group" aria-label="投标人筛选">
        <div class="view-ctrl">
          <button type="button" class="pill-card all-card" :aria-pressed="!selected" @click="emit('clear')">
            <b>全项目</b>
            <span class="pill-meta num">{{ project.bidders.length }} 家</span>
          </button>
        </div>

        <div class="bidder-cards">
          <button
            v-for="b in visible"
            :key="b.id"
            type="button"
            class="pill-card bidder-card"
            :aria-pressed="selected === b.id"
            :title="b.name"
            :aria-label="b.code.replace(/[（）()]/g, '') + ' ' + (b.short || b.name)"
            :aria-describedby="hasIssues(b.id) ? 'bidder-counts-' + b.id : undefined"
            @click="emit('bidder', b.id)"
          >
            <span class="code">{{ b.code.replace(/[（）()]/g, '') }}</span>
            <b class="bname">{{ b.short || b.name }}</b>
            <span v-if="hasIssues(b.id)" :id="'bidder-counts-' + b.id" class="pill-counts">
              <span v-if="badges[b.id]?.severe" class="severity"><i class="dot danger" aria-hidden="true" />严重 {{ badges[b.id]!.severe }}</span>
              <span v-if="badges[b.id]?.hint" class="caution"><i class="dot warn" aria-hidden="true" />提示 {{ badges[b.id]!.hint }}</span>
              <span v-if="bidderCoverageGap(project, conclusion, b.id)" class="gap-tag">缺口</span>
            </span>
          </button>
          <span v-if="onlyIssues && !visible.length" class="empty-filter">已列清单中没有标为严重或提示的投标人。</span>
        </div>

        <label class="only-toggle" :class="{ on: onlyIssues }">
          <input type="checkbox" :checked="onlyIssues" @change="toggleIssues">
          <span>只看有异常</span>
        </label>
      </div>
    </div>

    <ul v-if="scopedGaps.length" v-show="showGaps" id="material-read-gaps" class="gaps" aria-label="需核对读取状态的投标文件">
      <li v-for="{ file: f, state, page, reason } in scopedGaps" :key="f.id">
        <div>
          <b>{{ f.name }}</b><span>{{ ctx.shorts.value[f.bidder_id!] || '投标人未记录' }} · {{ state.label }}</span>
          <p>{{ reason }}</p>
        </div>
        <button v-if="page" type="button" class="file-link" :aria-label="`${f.name}：${page.label}`" @click="ctx.openPage(f.id, page.n, page.loc)">{{ page.label }}</button>
        <span v-else>{{ f.original_deleted ? '原件已按保留期清理。' : '无可预览原件页' }}</span>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.desk {
  display: flex;
  flex-direction: column;
  margin-top: 0;
  min-width: 0;
  box-sizing: border-box;
  border: 1px solid var(--si-hair);
  border-radius: var(--si-radius-card);
  background: var(--si-surface-1);
  box-shadow: var(--si-shadow-1);
  overflow: hidden;
}

/* 方案 B：左右分栏式（宽屏左右分腔，窄窗自动上下叠） */
.desk-split {
  display: grid;
  grid-template-columns: minmax(340px, max-content) minmax(0, 1fr);
  min-width: 0;
}

.pane-materials {
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 6px;
  padding: 7px 12px;
  background: var(--si-card-2);
  border-inline-end: 1px solid var(--si-hair);
  min-width: 0;
}

.pane-bidders {
  display: flex;
  align-items: center;
  gap: 10px 12px;
  padding: 7px 12px;
  background: var(--si-surface-1);
  min-width: 0;
}

.view-ctrl {
  flex: none;
  display: flex;
  align-items: center;
  padding-inline-end: 10px;
  border-inline-end: 1px solid var(--si-hair);
}

.pane-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-height: 22px;
}

.desk-brand { display: inline-flex; align-items: center; gap: 6px; flex: none; }
.brand-ic {
  display: grid;
  place-items: center;
  width: 20px;
  height: 20px;
  border-radius: var(--si-radius-sm);
  background: var(--si-m-bid-soft);
  color: var(--si-m-bid);
  flex: none;
}
h2 { margin: 0; font: var(--si-font-label); font-weight: 600; color: var(--si-ink-1); white-space: nowrap; }

.scope-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 22px;
  max-width: 100%;
  padding: 1px 8px;
  border: 1px solid var(--si-hair);
  border-radius: var(--si-radius-control);
  background: var(--si-surface-2);
  color: var(--si-ink-2);
  font: var(--si-font-badge);
}
.scope-pill.warn { border-color: var(--si-warn-line); background: var(--si-warn-soft); color: var(--si-warn-ink); }
.scope-pill.clickable { cursor: pointer; }
.scope-pill.clickable:hover { border-color: var(--si-hair-strong); }
.scope-pill.warn.clickable:hover { border-color: var(--si-warn); }
.scope-text { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.scope-end { flex: none; transition: transform var(--si-d1) var(--si-ease-out); }
.scope-end.down { transform: rotate(90deg); }

.source-btns { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; min-width: 0; }
.src-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 30px;
  max-width: 100%;
  padding: 3px 9px;
  border: 1px solid var(--si-hair);
  border-radius: var(--si-radius-control);
  background: var(--si-surface-1);
  color: var(--si-ink-1);
  cursor: pointer;
  box-shadow: var(--si-shadow-1);
  transition: border-color var(--si-d1) var(--si-ease-out), background-color var(--si-d1) var(--si-ease-out);
}
.src-btn:hover:not(:disabled) { border-color: var(--si-brand-line); background: var(--si-blue-tint); }
.src-btn.scoped { border-color: var(--si-brand-line); }
.src-btn:disabled { opacity: .6; cursor: default; }
.src-ic { color: var(--si-ink-3); flex: none; }
.src-btn:hover:not(:disabled) .src-ic, .src-btn.scoped .src-ic { color: var(--si-blue-ink); }
.src-name { font: var(--si-font-label-sm); font-weight: 500; color: var(--si-ink-1); max-width: 160px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.src-meta { font: var(--si-font-caption); color: var(--si-ink-3); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.src-end { color: var(--si-ink-4); flex: none; }

.only-toggle {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border: 1px solid var(--si-hair);
  border-radius: var(--si-radius-control);
  background: var(--si-card-2);
  color: var(--si-ink-2);
  font: var(--si-font-badge);
  white-space: nowrap;
  cursor: pointer;
  user-select: none;
}
.only-toggle:hover { border-color: var(--si-hair-strong); background: var(--si-surface-1); }
.only-toggle.on { border-color: var(--si-brand-line); background: var(--si-blue-tint); color: var(--si-blue-ink); font-weight: 600; }
.only-toggle input { margin: 0; accent-color: var(--si-brand); cursor: pointer; }

.bidder-cards { flex: 1; min-width: 0; display: flex; align-items: center; align-content: center; flex-wrap: wrap; gap: 6px; }

.pill-card {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 28px;
  padding: 3px 10px;
  border: 1px solid var(--si-hair);
  border-radius: var(--si-radius-control);
  background: var(--si-card-2);
  color: var(--si-ink-1);
  cursor: pointer;
  white-space: nowrap;
  transition: border-color var(--si-d1) var(--si-ease-out), background-color var(--si-d1) var(--si-ease-out);
}
.pill-card:hover { background: var(--si-surface-1); border-color: var(--si-hair-strong); }
.pill-card[aria-pressed="true"] {
  border-color: var(--si-brand);
  background: var(--si-blue-tint);
  box-shadow: var(--si-shadow-1);
}
.all-card { flex: none; }
.bidder-card { max-width: 100%; }

.pill-card b { font: var(--si-font-label-sm); font-weight: 600; color: var(--si-ink-1); }
.pill-card[aria-pressed="true"] b { color: var(--si-blue-ink); }
.pill-meta { font: var(--si-font-badge); color: var(--si-ink-3); }
.pill-card[aria-pressed="true"] .pill-meta { color: var(--si-blue-ink); }
.code {
  display: inline-grid;
  place-items: center;
  min-width: 17px;
  height: 17px;
  padding: 0 4px;
  border-radius: var(--si-radius-sm);
  background: var(--si-surface-2);
  font: var(--si-font-code-sm);
  font-weight: 600;
  color: var(--si-ink-2);
  flex: none;
}
.pill-card[aria-pressed="true"] .code { background: var(--si-surface-1); color: var(--si-blue-ink); }

.pill-counts {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding-inline-start: 6px;
  border-inline-start: 1px solid var(--si-hair);
  font: var(--si-font-badge);
}
.pill-card[aria-pressed="true"] .pill-counts { border-inline-start-color: var(--si-brand-line); }
.pill-counts > span { display: inline-flex; align-items: center; gap: 3px; }
.severity { color: var(--si-danger-ink); font-weight: 600; }
.caution { color: var(--si-warn-ink); font-weight: 500; }
.gap-tag { color: var(--si-warn-ink); }
.empty-filter { font: var(--si-font-caption); color: var(--si-ink-3); }

.dot { display: inline-block; width: 6px; height: 6px; border-radius: 50%; flex: none; }
.dot.warn { background: var(--si-warn); }
.dot.danger { background: var(--si-danger); }

.gaps { max-height: 24vh; overflow: auto; margin: 0; padding: 2px 14px 6px; list-style: none; border-top: 1px solid var(--si-hair-faint); background: var(--si-surface-1); }
.gaps li { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 4px 12px; padding: 7px 2px; border-bottom: 1px solid var(--si-hair-faint); }
.gaps li:last-child { border-bottom: 0; }
.gaps li > div { min-width: 0; overflow-wrap: anywhere; }
.gaps b { font: var(--si-font-label); color: var(--si-ink-1); margin-inline-end: 8px; }
.gaps span, .gaps p { font: var(--si-font-caption); color: var(--si-ink-3); }
.gaps p { margin: 0; }
.file-link { padding: 4px; border: 0; background: none; color: var(--si-blue-ink); font: var(--si-font-meta); cursor: pointer; }
.file-link:hover { text-decoration: underline; }

button:focus-visible { outline: 2px solid var(--si-focus); outline-offset: -2px; }

@media (max-width: 1120px) {
  .desk-split { grid-template-columns: minmax(0, 1fr); }
  .pane-materials { border-inline-end: 0; border-bottom: 1px solid var(--si-hair); }
}
@media (max-width: 680px) {
  .pane-bidders { flex-wrap: wrap; align-items: flex-start; }
  .view-ctrl { flex-direction: row; align-items: center; padding-inline-end: 0; border-inline-end: 0; }
}
</style>
