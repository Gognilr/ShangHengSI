<script setup lang="ts">
import { computed, inject, ref, watch } from 'vue'
import { ChevronRight, ListChecks } from '@lucide/vue'
import type { BidFinding, BidProject, BidScopeCheck } from '@/api/bid'
import BidEvidence from './BidEvidence.vue'
import BidModelCheck from './BidModelCheck.vue'
import ClueArcs, { type ArcEdge } from './charts/ClueArcs.vue'
import { bidResultsKey, bidTypeLabel, checkStatus, findingSource, placeText, scopePlace, scopeStatus } from './results'
import './charts/charts.css'

// 初审结果（澄明 8.5）：主从两栏。左栏问题清单——先列严重，再列“提示 n 条”（默认折叠），每行一句话、下面一行出处，
// 唯一的操作是“不是问题”（可撤销）；右栏是选中事项的证据。bidder 为只看这一家（点投标人卡片切换）。
const props = defineProps<{ project: BidProject; bidder: string; modelKey: string }>()
const emit = defineEmits<{ changed: []; clear: []; refresh: []; bidder: [id: string]; files: [id: string] }>()
const ctx = inject(bidResultsKey)!
const c = computed(() => ctx.data.value?.conclusion)
const mine = computed(() => (c.value?.findings ?? []).filter(e => !props.bidder || e.bidder_ids.includes(props.bidder)))
const severe = computed(() => mine.value.filter(e => !e.dismissed && e.level === 'severe'))
const hint = computed(() => mine.value.filter(e => !e.dismissed && e.level === 'hint'))
const dismissed = computed(() => mine.value.filter(e => e.dismissed))
const summary = computed(() => props.bidder ? c.value?.bidder_summaries[props.bidder] : c.value?.project_summary)
const showHint = ref(false), showDismissed = ref(false), busy = ref('')
const selected = ref('')
const all = computed(() => [...severe.value, ...hint.value, ...dismissed.value])
const current = computed(() => all.value.find(e => e.id === selected.value))
// 默认选第一条严重问题；没有时选第一条提示。切换投标人或结论变化后，选中项不在清单里就重新选。
watch([severe, hint, dismissed], () => {
  if (!severe.value.length && hint.value.length && !selected.value) showHint.value = true
  if (current.value && (!current.value.dismissed || showDismissed.value)) return
  selected.value = summary.value?.first_finding_id ?? ''
  if (hint.value.some(e => e.id === selected.value)) showHint.value = true
}, { immediate: true })
watch(() => props.bidder, () => {
  selected.value = summary.value?.first_finding_id ?? ''
  showHint.value = !!selected.value && !severe.value.length
  showDismissed.value = false
})

const result = computed(() => ctx.data.value?.ocr_result ?? props.project.check.ocr_result)
const scope = computed(() => props.bidder ? `本家 · ${ctx.names.value[props.bidder] ?? ''}` : '全项目')
const unread = computed(() => summary.value?.manual_actions.filter(a => ['unread_file', 'pending_scan', 'empty_scan', 'scan_limit'].includes(a.type)) ?? [])
const hasResults = computed(() => !!(severe.value.length || hint.value.length || dismissed.value.length))
function who(e: BidFinding) { return e.bidder_ids.map(id => ctx.shorts.value[id] ?? '已移除').join('、') }
function meta(e: BidFinding) {
  return [e.kind === 'clue' ? '跨家线索' : e.category, !props.bidder || e.bidder_ids.length > 1 ? who(e) : '', placeText(e, ctx.fileNames.value, props.bidder || undefined), findingSource[e.source]].filter(Boolean).join(' · ')
}
function checkCounts(row: BidScopeCheck) {
  const files = row.file_count ?? row.input_file_count
  return [
    row.bidder_count == null ? '' : `${row.bidder_count} 家`,
    files == null ? '' : `${files} 份${row.scope === 'project' ? '比对文件' : '已读投标文件'}`,
    row.checked_response_count == null ? '' : `${row.checked_response_count} 条响应`,
    row.certificate_file_count == null ? '' : `${row.certificate_file_count} 份证书文件`,
    row.signing_file_count == null ? '' : `${row.signing_file_count} 份签章文件`,
    row.finding_ids.length ? `${row.finding_ids.length} 条事项` : row.excluded_count ? `已排除 ${row.excluded_count} 条` : '',
    row.manual_count ? `${row.manual_count} 项人工核对` : '',
  ].filter(Boolean).join(' · ')
}
async function toggle(e: BidFinding, value: boolean) {
  busy.value = e.id
  try { await ctx.dismiss(e.id, value) } finally { busy.value = '' }
}
// 串标关系图（3 家及以上、有串标线索时显示）：一对投标人一条弧，归并这一对之间所有未排除的线索
const graph = computed(() => {
  const data = ctx.data.value, conc = c.value
  if (!data || !conc || props.project.bidders.length < 3) return null
  const items = Object.fromEntries(data.items.map(i => [i.id, i]))
  const pairs = new Map<string, { a: string; b: string; severe: boolean; strong: boolean; entry: string; entrySevere: boolean; items: Set<string> }>()
  const rank = Object.fromEntries(props.project.bidders.map((b, i) => [b.id, i]))
  const add = (ids: string[], itemId: string, e: BidFinding) => {
    const list = ids.filter(id => id in rank).sort((p, q) => rank[p]! - rank[q]!)
    for (let i = 0; i < list.length; i++) for (let j = i + 1; j < list.length; j++) {
      const k = list[i] + '|' + list[j]
      const p = pairs.get(k) ?? { a: list[i]!, b: list[j]!, severe: false, strong: false, entry: e.id, entrySevere: false, items: new Set<string>() }
      const sev = e.level === 'severe'
      if (sev && !p.entrySevere) { p.entry = e.id; p.entrySevere = true }
      p.severe ||= sev
      p.strong ||= ['strong', 'medium'].includes(items[itemId]?.level ?? '')
      p.items.add(itemId)
      pairs.set(k, p)
    }
  }
  for (const e of [...severe.value, ...hint.value]) {
    if (e.kind !== 'clue') continue
    const kase = e.case_id ? conc.cases.find(k => k.id === e.case_id) : undefined
    if (kase) {
      for (const ev of kase.evidence) add(ev.bidder_ids.length >= 2 ? ev.bidder_ids : items[ev.item_id]?.bidder_ids ?? [], ev.item_id, e)
    } else if (e.item_id) add(e.bidder_ids, e.item_id, e)
  }
  if (!pairs.size) return null
  const edges: ArcEdge[] = [...pairs.values()].map(p => {
    const kinds = new Map<string, number>()
    for (const id of p.items) { const t = bidTypeLabel[items[id]?.type ?? ''] ?? '其他'; kinds.set(t, (kinds.get(t) ?? 0) + 1) }
    return { a: p.a, b: p.b, tone: p.severe ? 'severe' : p.strong ? 'medium' : 'weak', count: p.items.size, entry: p.entry,
      kinds: [...kinds].map(([t, n]) => n > 1 ? `${t} ${n} 处` : t) }
  })
  const nodes = props.project.bidders.map(b => ({ id: b.id, code: ctx.codes.value[b.id] ?? '', short: ctx.shorts.value[b.id] ?? b.name, name: b.name }))
  return { nodes, edges }
})
function openEntry(id: string) {
  selected.value = id
  if (hint.value.some(e => e.id === id)) showHint.value = true
}
const notes = computed(() => [...(ctx.data.value?.coverage ?? []), '没有列出的事项，不等于投标文件没有问题。', '系统只指出问题并定位原件，不作否决或串通投标的认定。'])
</script>

<template>
  <div class="results">
    <section class="overview si-card" aria-labelledby="bid-summary">
      <h2 id="bid-summary">本次摘要</h2>
      <p class="scope">{{ scope }}<button v-if="bidder" type="button" class="clear" @click="emit('clear')">看全部</button><a class="clear" href="#opening-desk-title">去开标桌选投标人</a></p>
      <template v-if="summary">
        <p class="bid-lede" role="status">
          <strong>{{ scopeStatus[summary.state] }}<template v-if="summary.state === 'complete' && unread.length"> · 部分材料未覆盖</template></strong>。
          <template v-if="summary.counts">本次纳入 {{ summary.counts.bidders }} 家、{{ summary.counts.files }} 份文件。</template>
          <template v-else>实际纳入的家数与文件数未知。</template>
          <template v-if="summary.finding_count">共有 {{ summary.finding_count }} 条待核实事项。</template>
          <template v-else-if="summary.counts">已检查材料未发现待提示事项。<template v-if="summary.excluded_count"> 已排除 {{ summary.excluded_count }} 条。</template></template>
          <template v-if="summary.manual_actions.length"> 还有 {{ summary.manual_actions.length }} 项需人工核对。</template>
        </p>
        <p>下一步 · {{ summary.next_action ?? (result?.state === 'failed' ? '重试更新' : '查看检查范围') }}</p>
        <p v-if="unread.length" class="scope">未完整识读 · {{ scopePlace(unread[0]!, ctx.fileNames.value) }}<template v-if="unread.length > 1"> 等 {{ unread.length }} 处</template> <a class="clear" href="#bid-manual">查看人工核对</a></p>
        <p v-if="result?.note" class="pre-note">{{ result.note }}
          <button v-if="result.state === 'failed'" type="button" class="clear" @click="emit('refresh')">重试更新</button>
        </p>
      </template>
      <p v-else role="status">正在读取已提交的结果…</p>
    </section>
    <section v-if="summary" class="overview si-card" aria-labelledby="bid-coverage">
      <h2 id="bid-coverage">检查范围</h2>
      <p v-if="summary.scans" class="scope">纳入本次检查的扫描页 {{ summary.scans.done }} / {{ summary.scans.total }}</p>
      <ul class="coverage">
        <li v-for="row in summary.checks" :key="row.key">
          <strong>{{ row.title }}</strong> · {{ row.scope === 'project' ? '全项目' : scope }} ·
          <span v-if="row.state === 'clear'" aria-label="已检查，未发现事项">✓</span><span v-else>{{ checkStatus[row.state] }}</span>
          <p>{{ row.basis }}</p>
          <p v-if="checkCounts(row)" class="scope num">{{ checkCounts(row) }}</p>
          <p v-if="row.baseline_removed?.sentences || row.baseline_removed?.images" class="scope">已剔除与招标文件相同的句子 {{ row.baseline_removed.sentences ?? 0 }} 句、图片 {{ row.baseline_removed.images ?? 0 }} 张。</p>
        </li>
      </ul>
    </section>
    <div v-if="c" class="md" :class="{ 'no-evidence': !hasResults }">
      <section class="md-list si-card" aria-label="待核实事项">
        <div class="md-h">
          <h2>待核实事项</h2>
        </div>
        <template v-if="c">
          <div v-if="severe.length" class="mi-g">严重 <span class="num">{{ severe.length }}</span></div>
          <TransitionGroup tag="div" name="si-list" class="rows">
            <div v-for="e in severe" :key="e.id" class="iss" :class="{ on: selected === e.id }" role="button" tabindex="0" :aria-pressed="selected === e.id" @click="selected = e.id" @keydown.enter="selected = e.id">
              <span class="sev hi" aria-hidden="true" />
              <div class="grow"><b>{{ e.title }}</b><span>{{ meta(e) }}</span></div>
              <el-button size="small" text class="nb" :disabled="busy === e.id" @click.stop="toggle(e, true)">不是问题</el-button>
            </div>
          </TransitionGroup>
          <p v-if="!severe.length" class="none">{{ summary?.counts ? '已检查材料未列出严重问题。' : '当前结果未列出严重问题，覆盖范围未知。' }}</p>

          <template v-if="hint.length">
            <button type="button" class="mi-g fold" :aria-expanded="showHint" @click="showHint = !showHint"><ChevronRight :size="14" :stroke-width="1.75" :class="{ turned: showHint }" />提示 <span class="num">{{ hint.length }}</span> 条</button>
            <div v-if="showHint" class="rows">
              <div v-for="e in hint" :key="e.id" class="iss" :class="{ on: selected === e.id }" role="button" tabindex="0" :aria-pressed="selected === e.id" @click="selected = e.id" @keydown.enter="selected = e.id">
                <span class="sev neu" aria-hidden="true" />
                <div class="grow"><b class="h">{{ e.title }}</b><span>{{ meta(e) }}</span></div>
                <el-button size="small" text class="nb" :disabled="busy === e.id" @click.stop="toggle(e, true)">不是问题</el-button>
              </div>
            </div>
          </template>
          <template v-if="dismissed.length">
            <button type="button" class="mi-g fold" :aria-expanded="showDismissed" @click="showDismissed = !showDismissed"><ChevronRight :size="14" :stroke-width="1.75" :class="{ turned: showDismissed }" />标了“不是问题” <span class="num">{{ dismissed.length }}</span> 条</button>
            <div v-if="showDismissed" class="rows">
              <div v-for="e in dismissed" :key="e.id" class="iss off" :class="{ on: selected === e.id }" role="button" tabindex="0" @click="selected = e.id" @keydown.enter="selected = e.id">
                <span class="sev neu" aria-hidden="true" />
                <div class="grow"><b class="h">{{ e.title }}</b><span>{{ meta(e) }}</span></div>
                <el-button size="small" text class="nb shown" :disabled="busy === e.id" @click.stop="toggle(e, false)">撤销</el-button>
              </div>
            </div>
          </template>
          <BidModelCheck v-if="project.policy === 'ai'" :project-id="project.id" :state-key="modelKey" :lookup="c.lookup ?? 0" @changed="emit('changed')" />
        </template>
        <p v-else class="none" role="status">正在读取结果…</p>
      </section>

      <BidEvidence v-if="current && ctx.data.value" :key="current.id" :entry="current" />
      <section v-else-if="hasResults" class="ev-empty si-card">
        <span class="ring"><ListChecks :size="22" :stroke-width="1.75" /></span>
        <b>请选择一项查看原件证据</b>
      </section>
    </div>
    <details v-if="graph && current?.kind === 'clue'" class="overview si-card" :key="current.id" open>
      <summary>串标关系 · 随线索查看</summary>
      <ClueArcs :nodes="graph.nodes" :edges="graph.edges" :groups="[]" :focus="bidder" :active="selected" @open="openEntry" @bidder="emit('bidder', $event)" />
    </details>
    <section v-if="summary" class="overview si-card" aria-labelledby="bid-manual">
      <h2 id="bid-manual">人工核对</h2>
      <p v-if="!summary.manual_actions.length">本次结果没有列出人工待办。</p>
      <ul v-else class="actions">
        <li v-for="(a, i) in summary.manual_actions" :key="i">
          <strong>{{ a.text }}</strong>
          <span v-if="a.bidder_id"> · {{ ctx.names.value[a.bidder_id] }}</span>
          <span v-if="a.file"> · {{ scopePlace(a, ctx.fileNames.value) }}</span>
          <span v-if="a.reason"> · {{ a.reason }}</span>
          <button v-if="a.file_id && a.page && ctx.renderable.value[a.file_id]" type="button" class="clear" @click="ctx.openPage(a.file_id, a.page, a.loc)">原件页</button>
          <button v-else-if="a.bidder_id" type="button" class="clear" @click="emit('files', a.bidder_id)">查看本家材料</button>
        </li>
      </ul>
    </section>
    <ul class="foot"><li v-for="n in notes" :key="n">{{ n }}</li></ul>
  </div>
</template>

<style scoped>
.results { display: flex; flex-direction: column; gap: 16px; min-width: 0; }
.overview { padding: 14px 18px; min-width: 0; overflow-wrap: anywhere; }
.overview h2, .md-h h2 { margin: 0; font: var(--si-font-h2); }
.overview p { margin: 4px 0; }
.bid-lede { font: var(--si-font-body); color: var(--si-ink-1); }
.coverage, .actions { margin: 8px 0 0; padding: 0; list-style: none; }
.coverage { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 18px; }
.coverage li, .actions li { padding: 6px 0; border-top: 1px solid var(--si-hair); }
.overview summary { cursor: pointer; font: var(--si-font-label-sm); }
.md { display: grid; grid-template-columns: 440px minmax(0, 1fr); gap: 16px; align-items: stretch; }
.md.no-evidence { grid-template-columns: minmax(0, 1fr); }
.md-list { padding: 8px 8px 12px; }
.md-h { display: flex; flex-direction: column; gap: 2px; padding: 10px 12px 6px; }
.scope { font: var(--si-font-caption); color: var(--si-ink-3); }
.clear { margin-left: 8px; padding: 0; border: 0; background: none; font: inherit; color: var(--si-blue-ink); cursor: pointer; }
.pre-note { font: var(--si-font-caption); color: var(--si-info-ink); }
.mi-g { display: flex; align-items: center; gap: 6px; padding: 12px 12px 6px; font: var(--si-font-label-sm); color: var(--si-ink-3); }
.mi-g.fold { width: 100%; border: 0; background: none; cursor: pointer; text-align: left; }
.mi-g.fold:hover { color: var(--si-ink-1); }
.mi-g svg { transition: transform var(--si-d2) var(--si-ease-out); }
.mi-g .turned { transform: rotate(90deg); }
.rows { position: relative; display: flex; flex-direction: column; gap: 2px; }
.iss { display: flex; align-items: flex-start; gap: 12px; padding: 12px; border-radius: var(--si-radius-md); cursor: pointer; transition: background-color var(--si-d2) var(--si-ease-out); }
.iss:hover { background: var(--si-hover-bg); }
.iss.on { background: var(--si-select-bg); }
.iss:focus-visible { outline: 2px solid var(--si-focus); outline-offset: -2px; }
.iss .grow { flex: 1; min-width: 0; }
.iss b { display: block; font: var(--si-font-body); font-weight: 600; color: var(--si-ink-1); overflow-wrap: anywhere; }
.iss b.h { font-weight: 500; color: var(--si-ink-2); }
.iss:has(.sev.hi) b { color: var(--si-danger-ink); }
.iss:not(.off):has(.sev.neu) b { color: var(--si-warn-ink); font-weight: 600; }
.iss.off b { color: var(--si-ink-4); text-decoration: line-through; }
.iss .grow > span { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-top: 2px; font: var(--si-font-caption); color: var(--si-ink-3); overflow-wrap: anywhere; }
.sev { flex: none; width: 6px; height: 6px; margin-top: 8px; border-radius: 50%; }
.sev.hi { background: var(--si-danger); }
.sev.neu { background: var(--si-warn); }
/* 只在选中或键盘聚焦的行出现，其余行不预留这一列，标题用满整行 */
.nb { flex: none; display: none; }
.iss.on .nb, .iss:focus-within .nb, .nb.shown { display: inline-flex; }
.none { margin: 4px 12px 8px; font: var(--si-font-meta); color: var(--si-ink-4); }
.ev-empty { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px; padding: 48px 24px; text-align: center; }
.ring { display: grid; place-items: center; width: 52px; height: 52px; margin-bottom: 6px; border-radius: 50%; background: var(--si-blue-tint); color: var(--si-brand-2); }
.ev-empty b { font: var(--si-font-h3); color: var(--si-ink-1); }
.ev-empty p { margin: 0; max-width: 420px; }
.foot { margin: 0; padding: 12px 2px 0; border-top: 1px solid var(--si-hair); list-style: none; display: flex; flex-direction: column; gap: 4px; font: var(--si-font-caption); color: var(--si-ink-4); }
@media (max-width: 1320px) { .md { grid-template-columns: 400px minmax(0, 1fr); } }
@media (max-width: 1100px) { .md { grid-template-columns: minmax(0, 1fr); } }
@media (max-width: 640px) { .coverage { grid-template-columns: minmax(0, 1fr); } }
</style>
