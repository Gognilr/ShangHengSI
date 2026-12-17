<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, ref } from 'vue'
import { BookOpen, ChevronDown, CircleAlert, FileSearch, TriangleAlert } from '@lucide/vue'
import LawConditions from '@/components/LawConditions.vue'
import type { ConditionCheck, LawCheck, LawSnapshot, LawVerification } from '@/api/runs'
import type { LawLocation } from '@/api/laws'
import { useAuthStore } from '@/stores/auth'
import { LAW_STATUS } from '@/utils/labels'
import { formatDate, formatDateTimeMinute } from '@/utils/time'

const LawLibrary = defineAsyncComponent(() => import('@/views/LawLibrary.vue'))
const props = defineProps<{ evidence: LawVerification; sent: LawSnapshot[]; notice: string;
  conditions: ConditionCheck[]; contract?: string | null }>()
const auth = useAuthStore()
const canRead = computed(() => auth.can('content.laws'))
const expanded = ref(false)
const jump = ref<LawLocation>()
let previousFocus: HTMLElement | null = null

const fields: Record<string, string> = {
  title: '标题', problem: '问题', impact: '影响', basis: '依据栏', suggestion: '修改建议',
  suggested_text: '建议条文', law_refs: '法条来源',
}
const origins = { sent_ref: '审查时已发送', local_lookup: '本地核对', unbound: '未绑定编号' }
const articleLabels: Record<string, string> = {
  level_uncertain: '仅核对到条，款项待确认',
  missing: '暂未找到该条',
  catalog_only: '该版本仅有目录',
  unnumbered: '正文无明确条号',
  ambiguous: '条号对应多段，待确认',
}
const versionLabels: Record<string, string> = {
  not_recorded: '法规库暂未收录',
  ambiguous: '版本待确认',
}
const flagsLabels: Record<string, string> = {
  unknown_ref: '引用编号未绑定',
  source_conflict: '标注来源与文字不一致',
  version_conflict: '标注版本与库中版本不一致',
  version_ambiguous: '版本待确认',
  source_uncertain: '来源待辨别',
  incomplete: '条号或引用范围待确认',
  uncertain_quote: '引文无法可靠比对',
  status_unknown: '效力状态待确认',
  date_unknown: '版本日期不完整',
  date_conflict: '版本日期与状态冲突',
  split_uncertain: '正文分段待确认',
  candidate_only: '仅附带候选，意见未明确引用',
  snapshot_incomplete: '审查时依据不完整',
  library_changed: '库中版本已变化',
}
const quotesLabels: Record<string, string> = {
  different: '引文不一致',
  equal: '引文字句相符',
  uncertain: '引文无法可靠比对',
  absent: '条号存在，未比对引文',
}
const statesLabels: Record<string, string> = {
  amended: '审查时该版已修改',
  repealed: '审查时该版已废止',
  not_yet: '审查时该版未施行',
}

function labels(item: LawCheck) {
  const values = []
  if (item.quote_match === 'different') values.push(quotesLabels.different)
  if (item.article_match !== 'found' && item.article_match !== 'unchecked') values.push(articleLabels[item.article_match])
  if (item.version_match !== 'unique') values.push(versionLabels[item.version_match])
  for (const flag of item.flags) {
    if (flag === 'applicability_unchecked') continue
    values.push(flag === 'non_current' ? statesLabels[item.status_at_check ?? ''] : flagsLabels[flag])
  }
  if (item.article_match === 'found' || item.quote_match === 'uncertain') values.push(quotesLabels[item.quote_match])
  return [...new Set(values.filter(Boolean))]
}

function snapshot(item: LawCheck) {
  if (item.origin === 'sent_ref' && item.snapshot_index != null) return props.sent[item.snapshot_index]
  if (canRead.value && item.origin === 'local_lookup' && item.local_index != null)
    return props.evidence.local_refs[item.local_index]
}
function destination(item: LawCheck, row?: LawSnapshot): LawLocation | undefined {
  if (!canRead.value || !row || !row.fingerprint || !row.law_id || !row.article_id || !row.seq ||
      row.fingerprint !== item.fingerprint || row.law_id !== item.law_id ||
      row.article_id !== item.article_id || row.seq !== item.seq) return
  return { lawId: row.law_id, seq: row.seq, expected: { articleId: row.article_id, fingerprint: row.fingerprint } }
}
const conditionByIndex = computed(() => new Map(props.conditions.map(check => [check.evidence_index, check])))
const entries = computed(() => props.evidence.items.map((item, index) => {
  const row = snapshot(item)
  const attention = item.article_match !== 'found' || item.version_match !== 'unique' ||
    item.quote_match === 'uncertain' || item.flags.some(flag => flag !== 'applicability_unchecked')
  const rank = item.quote_match === 'different' ? 0 : attention ? 1 : 2
  const name = item.title ? '《' + item.title + '》' + (item.requested_no || item.article_no || '') + (item.level || '') : ''
  const title = name || item.label || item.ref || item.requested_no || '来源待确认'
  const [main = '待核对', ...other] = labels(item)
  const versions = item.available_statuses?.map(status => LAW_STATUS[status] ?? '状态不明').join('、')
  const candidate = item.flags.includes('candidate_only')
  const explicit = item.field !== 'law_refs' && !item.flags.includes('source_uncertain')
  const relation = candidate ? '已发参考候选' : explicit ? '意见引用' : '引用来源'
  // 只呈现已发且明确属于本条的服务端结果，不在浏览器从候选/补查正文推断。
  const condition = explicit && !candidate && !item.detached && item.origin === 'sent_ref' &&
    item.quote_match === 'equal' && rank === 2 && row ? conditionByIndex.value.get(index) : undefined
  return { item, index, rank, title, main, other, row, versions, candidate, relation, condition, location: destination(item, row) }
}).sort((a, b) => Number(a.candidate) - Number(b.candidate) || a.rank - b.rank))
const groups = computed(() => [false, true].map(detached => {
  const rows = entries.value.filter(e => !!e.item.detached === detached)
  const candidates = rows.filter(e => e.candidate).length
  const differences = rows.filter(e => e.rank === 0).length
  const pending = rows.filter(e => e.rank === 1).length
  return { detached, rows, candidates, differences, pending }
}).filter(group => group.rows.length))
function locate(event: MouseEvent, location: LawLocation) {
  previousFocus = event.currentTarget as HTMLElement
  jump.value = location
}
async function closeReader() {
  jump.value = undefined
  await nextTick()
  previousFocus?.focus({ preventScroll: true })
  previousFocus = null
}
</script>

<template>
  <section class="law-evidence" aria-label="法规引用" @click.stop>
    <button class="summary" type="button" :aria-expanded="expanded" @click="expanded = !expanded">
      <BookOpen :size="16" :stroke-width="1.75" aria-hidden="true" />
      <span class="counts">
        <span v-for="group in groups" :key="Number(group.detached)" class="count">
          <strong v-if="group.detached">合并前意见</strong>
          <strong v-else-if="notice" class="pending">{{ notice }}</strong>
          <strong v-else>{{ evidence.sources.includes('law') ? '法规引用' : '依据来源' }} {{ group.rows.length - group.candidates }}</strong>
          <span v-if="group.candidates" class="muted">候选 {{ group.candidates }}</span>
          <span v-if="group.differences" class="difference">{{ group.differences }} 处不一致</span>
          <span v-if="group.pending" class="pending">{{ group.pending }} 处待核</span>
          <span v-if="!group.differences && !group.pending" class="muted">查看核对结果</span>
        </span>
      </span>
      <ChevronDown :size="16" :stroke-width="1.75" class="chevron" aria-hidden="true" />
    </button>
    <div v-if="expanded" class="checks">
      <section v-for="group in groups" :key="Number(group.detached)" :aria-label="group.detached ? '合并前意见' : '当前意见'">
        <p v-if="group.detached" class="merged pending">来自合并前的另一条意见，当前文字无法对应</p>
        <section v-for="entry in group.rows" :key="entry.index" class="entry">
          <div class="status" :class="{ difference: entry.rank === 0, pending: entry.rank === 1 }">
            <component :is="entry.rank === 0 ? CircleAlert : entry.rank === 1 ? TriangleAlert : FileSearch"
              :size="16" :stroke-width="1.75" aria-hidden="true" />
            <strong>{{ entry.main }}</strong>
          </div>
          <div class="item-title"><span class="muted">{{ entry.relation }} · </span>{{ entry.title }}</div>
          <p v-if="entry.other.length" class="pending">{{ entry.other.join(' · ') }}</p>
          <p class="muted">{{ fields[entry.item.field] }} · {{ origins[entry.item.origin] }} · {{ formatDateTimeMinute(entry.item.checked_at ?? evidence.checked_at) }}</p>
          <p v-if="entry.item.status_at_check" class="muted">
            审查时{{ LAW_STATUS[entry.item.status_at_check] ?? '状态不明' }} · 公布 {{ formatDate(entry.item.published_on) }} · 施行 {{ formatDate(entry.item.effective_on) }}
            <template v-if="entry.item.repealed_on"> · 废止 {{ formatDate(entry.item.repealed_on) }}</template>
          </p>
          <p v-if="entry.versions" class="muted">库内记录：{{ entry.versions }}</p>
          <p v-if="!group.detached && !entry.candidate && entry.item.opinion_quote" class="sample"><span>意见引文</span>{{ entry.item.opinion_quote }}</p>
          <details v-if="entry.row" :open="entry.rank === 0">
            <summary>审查时原文<template v-if="entry.row.seq"> · 第 {{ entry.row.seq }} 段</template></summary>
            <p class="original">{{ entry.row.text }}</p>
          </details>
          <button v-if="entry.location" type="button" class="locate" @click="locate($event, entry.location)">
            <FileSearch :size="16" :stroke-width="1.75" aria-hidden="true" />定位同版条文
          </button>
          <LawConditions v-if="entry.condition && entry.row" :result="entry.condition" :contract="contract" :law="entry.row.text" />
        </section>
      </section>
      <p v-if="!canRead" class="muted foot">没有查阅法规原文的权限。</p>
      <p class="muted foot">仅核对出处与字句，适用性须人工判断。</p>
    </div>
    <LawLibrary v-if="jump" :jump="jump" @close="closeReader" />
  </section>
</template>

<style scoped>
.law-evidence { min-width: 0; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); color: var(--si-ink-2); font: var(--si-font-body); overflow-wrap: anywhere; }
button { margin: 0; padding: 0; background: none; border: 0; color: var(--si-brand); cursor: pointer; font: var(--si-font-label-sm); }
.summary, .status, .locate { scroll-margin-block: 104px 64px; display: flex; align-items: center; gap: 4px 8px; }
.summary { width: 100%; min-height: 36px; padding: 8px 12px; text-align: left; flex-wrap: wrap; border-radius: inherit; background: var(--si-surface-2); }
.counts { display: grid; flex: 1; min-width: 0; gap: 4px; }
.count { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 8px; }
.merged { padding: 8px 12px; border-top: 1px solid var(--si-hair); background: var(--si-warn-soft); font: var(--si-font-body); }
.summary:hover { background: var(--si-hover-bg); }
.chevron { margin-left: auto; }
.summary[aria-expanded=true] .chevron { transform: rotate(180deg); }
.entry { display: grid; grid-template-columns: minmax(0, 1fr); gap: 4px; padding: 12px; border-top: 1px solid var(--si-hair); }
.status { color: var(--si-ink-1); }
.status svg { flex: none; }
.difference { color: var(--si-danger-ink); }
.pending { color: var(--si-warn-ink); }
.item-title { font-weight: 500; color: var(--si-ink-1); }
p { margin: 0; }
.muted, p.pending { font: var(--si-font-meta); }
.muted, .sample span { color: var(--si-ink-3); }
.sample, .original { white-space: pre-wrap; }
.sample span { margin-right: 8px; font: var(--si-font-label-sm); }
.original { margin-top: 4px; padding: 8px 12px; background: var(--si-surface-2); border-radius: 8px; }
summary { cursor: pointer; font: var(--si-font-label-sm); color: var(--si-ink-2); line-height: 2; }
.locate { justify-self: start; min-height: 30px; }
.locate:hover, summary:hover { text-decoration: underline; }
button:focus-visible, summary:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; }
.foot { padding: 0 12px 12px; }
</style>
