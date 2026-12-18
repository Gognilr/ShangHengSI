<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ChevronRight, ClipboardList, GitCompareArrows, FileSearch, Info, ReceiptText, Stamp, Maximize2 } from '@lucide/vue'
import type { BidFinding, BidMarkInput, BidProject, BidReviewState, BidScopeCheck, BidScopePlace } from '@/api/bid'
import BidEvidence from './BidEvidence.vue'
import BidClauseSources from './BidClauseSources.vue'
import BidModelCheck from './BidModelCheck.vue'
import BidPageShot from './BidPageShot.vue'
import BidReviewRow from './BidReviewRow.vue'
import BidPricingMatrix from './BidPricingMatrix.vue'
import BidSigningWall from './BidSigningWall.vue'
import BidSigningMark from './BidSigningMark.vue'
import { buildSignSlots, requiredPending } from './signingSlots'
import { workdeskKey } from './workdeskKeys'
import { bidResultsKey, checkStatus, findingSource, placeText, scopePlace } from './results'
import { manualQueue, pairQueue, type ReviewRow } from './reviewWorkspace'

const props = defineProps<{ project: BidProject; bidder: string; modelKey: string; searchActive?: boolean }>()
const emit = defineEmits<{ changed: []; clear: []; refresh: []; retry: []; 'exit-search': []; tender: []; files: [id: string] }>()
const ctx = inject(bidResultsKey)!
const c = computed(() => ctx.data.value?.conclusion)
const summary = computed(() => props.bidder ? c.value?.bidder_summaries[props.bidder] : c.value?.project_summary)
const cross = computed(() => c.value?.collusion)
const scope = computed(() => props.bidder ? ctx.shorts.value[props.bidder] || '本家' : '全项目')
const mine = computed(() => (c.value?.findings ?? []).filter(f => !props.bidder || f.bidder_ids.includes(props.bidder) || (f.category === '项目日期' && !f.bidder_ids.length)))
const manual = computed(() => manualQueue(mine.value, summary.value?.manual_actions ?? []))
const crossRows = computed(() => pairQueue(mine.value))
const lane = ref<'manual'|'cross'|'pricing'|'signing'>('manual'), selected = ref(''), showScans = ref(false), showDismissed = ref(false), busy = ref('')
const root = ref<HTMLElement>(), wide = ref(false)
const pricingCount = computed(() => (dataBidders.value).filter(b => {
  const p = ctx.data.value?.pricing?.bidders[b.id]
  return p?.manual_total ? !!p.file_total : !!p?.total || (p?.totals_found.length ?? 0) > 0
}).length)
const dataBidders = computed(() => props.project.bidders.filter(b => !props.bidder || b.id === props.bidder))
const signPages = computed(() => (ctx.data.value?.signing ?? []).filter(s => !props.bidder || s.bidder_id === props.bidder))
const signSlots=computed(()=>buildSignSlots(ctx.data.value?.requirements??[],ctx.data.value?.signing??[]))
const signGlobal=computed(()=>requiredPending(signSlots.value,props.project.bidders.map(b=>b.id)))
const unmarked = computed(() => signPages.value.filter(s => s.mark == null).length)
const signMatch = computed(() => {
  const a = action.value
  if (a?.type !== 'signing' || !a.file_id || !a.bidder_id) return undefined
  const found = signPages.value.filter(s => s.file_id === a.file_id && s.bidder_id === a.bidder_id && s.page === (a.page ?? null) && (!a.loc || s.loc === a.loc))
  return found.length === 1 ? found[0] : undefined
})
const excluded = computed<ReviewRow[]>(() => {
  const list: ReviewRow[] = mine.value.filter(f => (f.dismissed || f.review_state === 'dismissed') && (lane.value === 'cross') === (f.kind === 'clue')).map(f => ({key:f.id, finding:f}))
  if (lane.value === 'manual') {
    const known = new Set(list.map(r => r.key))
    for (const a of summary.value?.manual_actions ?? []) {
      if (a.review_state !== 'dismissed' || !a.key || known.has(a.key)) continue
      list.push({key:a.key, action:a}); known.add(a.key)
    }
  }
  return list
})
// Risk is supplied by the backend, never inferred from an issue title, amount or OCR confidence.
const gapTypes = new Set(['unread_file','pending_scan','empty_scan','low_scan_confidence','scan_limit'])
const priorityGapKeys = computed(() => new Set(manual.value.main.filter(r => r.action && gapTypes.has(r.action.type) && r.action.type === 'low_scan_confidence').map(r => r.key)))
const buckets = computed(() => {
  const critical:ReviewRow[]=[], pending:ReviewRow[]=[], gaps:ReviewRow[]=[]
  for (const row of [...manual.value.main, ...manual.value.scans]) {
    const f=row.finding, a=row.action
    if (f?.review_state === 'dismissed') continue
    if (a && gapTypes.has(a.type) && !priorityGapKeys.value.has(row.key)) gaps.push(row)
    else if (f?.level === 'severe') critical.push(row)
    else pending.push(row)
  }
  return {critical,pending,gaps}
})
const uncovered = computed(() => (summary.value?.checks ?? []).filter(r => ['insufficient','coverage_unknown'].includes(r.state)))
const rows = computed<ReviewRow[]>(() => [
  ...(lane.value === 'manual' ? [...buckets.value.critical,...buckets.value.pending, ...(showScans.value ? buckets.value.gaps : [])] :
    [...crossRows.value.pairs.flatMap(p => p.rows), ...crossRows.value.references]),
  ...(showDismissed.value ? excluded.value : []),
])
watch([lane, () => props.project.id, () => props.bidder], () => { selected.value = ''; showScans.value = false; showDismissed.value = false }, {flush:'sync'})
watch(rows, list => { if (!list.some(r => r.key === selected.value)) selected.value = list[0]?.key || '' }, {immediate:true})
const current = computed(() => rows.value.find(r => r.key === selected.value))
const action = computed(() => current.value?.action)
const progress = computed(() => c.value?.project_summary.review_progress)
const reviewInfo = computed(() => current.value?.finding ?? current.value?.action)
const editor = ref(''), noteOpen = ref(false)
const stateOf = (r?: ReviewRow): BidReviewState => r?.finding?.review_state ?? r?.action?.review_state ?? (r?.finding?.dismissed ? 'dismissed' : 'pending')
const state = computed(() => stateOf(current.value))
const unread = computed(() => (lane.value === 'manual'
  ? [...buckets.value.critical,...buckets.value.pending,...buckets.value.gaps]
  : [...crossRows.value.pairs.flatMap(p=>p.rows),...crossRows.value.references]).filter(row=>stateOf(row)==='pending').length)
let readTimer: ReturnType<typeof setTimeout> | undefined
function cancelRead() { clearTimeout(readTimer); readTimer = undefined }
watch([lane,selected,() => props.bidder,() => props.project.id,() => props.searchActive], cancelRead, {flush:'sync'})
function canMark(row: ReviewRow) { return !!progress.value && (!!row.finding || !!row.action?.key) }
function confirmRead(row = current.value) {
  cancelRead()
  if (!row || !canMark(row) || stateOf(row) !== 'pending' || busy.value || props.searchActive) return
  busy.value = row.key
  void ctx.mark({key:row.key,status:'confirmed'}).finally(() => { busy.value = '' })
}
function select(row: ReviewRow) {
  selected.value = row.key
  cancelRead()
  if (!canMark(row) || stateOf(row)!=='pending') return
  readTimer = setTimeout(() => {
    if (selected.value === row.key && document.visibilityState === 'visible' && document.hasFocus()) confirmRead(row)
  },1200)
}
function toggleRead(row: ReviewRow) {
  cancelRead()
  if (!canMark(row) || busy.value || !['pending','confirmed'].includes(stateOf(row))) return
  if (stateOf(row)==='pending') { confirmRead(row); return }
  busy.value = row.key
  void ctx.mark({key:row.key,status:'pending'}).finally(() => { busy.value = '' })
}
function readInteraction(event: MouseEvent) {
  const b = event.target instanceof Element ? event.target.closest('button') : null
  if (b && /原件|上一处|下一处|放大/.test(b.getAttribute('aria-label') || b.textContent || '')) confirmRead()
}
function nextPending() {
  const currentLane=lane.value
  const unhandled=(row: ReviewRow)=>stateOf(row)==='pending' && row.key!==selected.value
  const groups = {
    manual:[...buckets.value.critical,...buckets.value.pending,...buckets.value.gaps],
    cross:[...crossRows.value.pairs.flatMap(p=>p.rows),...crossRows.value.references]
  }
  const both = currentLane === 'cross' ? (['cross','manual'] as const) : (['manual','cross'] as const)
  for(const next of both) {
    const group=groups[next]
    const at=group.findIndex(row=>row.key===selected.value)
    const row=[...group.slice(at+1),...group.slice(0,at+1)].find(unhandled)
    if(!row) continue
    lane.value=next
    void nextTick(() => {
      if(next==='manual' && buckets.value.gaps.some(item=>item.key===row.key)) showScans.value=true
      select(row)
      void nextTick(() => root.value?.querySelector('.queue [aria-pressed="true"]')?.scrollIntoView({block:'nearest'}))
    })
    return
  }
  if (currentLane !== 'signing' && (unmarked.value || signGlobal.value.pending)) lane.value='signing'
  if (lane.value==='signing') signingNext.value++
}
const signingNext = ref(0)
watch([() => current.value?.key, () => props.project.id], () => {
  editor.value = reviewInfo.value?.note ?? ''; noteOpen.value = Boolean(editor.value)
}, { immediate:true })
function markCurrent(status?: BidReviewState) {
  cancelRead()
  if (!current.value || busy.value) return
  if (!progress.value) {
    if (status === 'dismissed' && current.value.finding) void toggle(current.value.finding)
    return
  }
  if (!canMark(current.value)) return
  const next = status === state.value ? 'pending' : status
  const body: BidMarkInput = {key:current.value.key}
  if (next) body.status = next
  else body.note = editor.value
  busy.value = body.key
  void ctx.mark(body).finally(() => { busy.value = '' })
}
const rule = computed(() => ctx.data.value?.requirements.find(r => String(r.id) === String(action.value?.requirement_id)))
const result = computed(() => ctx.data.value?.ocr_result ?? props.project.check.ocr_result)
const manualCount = computed(() => manual.value.main.length + manual.value.scans.length)
const totalBidders = computed(() => cross.value?.total_bidders ?? props.project.bidders.length)
const compared = computed(() => cross.value?.compared_bidders)
const crossScope = computed(() => {
  const v = cross.value
  if (!v || !['partial', 'complete'].includes(v.coverage ?? '')) return '覆盖范围待核实'
  if (v.state === 'running') return '跨家比对进行中'
  if (v.state === 'skipped') return compared.value == null ? '尚未进行跨家比对' : `可读 ${compared.value} 家 · 尚未进行跨家比对`
  return (v.coverage === 'partial' ? '仅覆盖部分材料' : '已比对本次纳入材料') + (compared.value == null ? '' : ` · ${compared.value} / ${totalBidders.value} 家`)
})
const crossBadge = computed(() => {
  const v = cross.value, n = crossRows.value.pairs.length
  const measured = v?.coverage === 'complete' && (v.state === 'found' || v.state === 'none')
  if (measured || n) return `${measured ? '' : '已列 '}${n} 对`
  if (v?.state === 'skipped') return '尚未比对'
  if (v?.state === 'running') return '比对中'
  return v?.coverage === 'partial' ? '仅部分覆盖' : '范围待核实'
})
const noCross = computed(() => cross.value?.coverage === 'complete' && cross.value.state === 'none' ? '本次已比对的材料中未列出跨家线索。' :
  props.bidder && cross.value?.state === 'found' ? '当前投标人的清单未列出直接线索，可切回全项目查看。' : '当前没有可展示的直接线索，不能据此排除未覆盖材料。')
function label(r:ReviewRow) { return r.finding?.title || r.action?.text || '待核对事项' }
function who(ids: string[]) { return ids.map(id => ctx.shorts.value[id] || '未记录名称').join(' 与 ') }
function pagePart(p?: BidScopePlace | null) { return !p ? '' : p.page ? `P${p.page}` : p.image ? `图${p.image}` : '' }
const actionCat: Record<string, string> = {
  clause: '条款', quote: '报价', signing: '签章',
  unread_file: '未读文件', pending_scan: '扫描中', empty_scan: '空白页', low_scan_confidence: '低置信扫描', scan_limit: '扫描上限',
}
function rowParts(r: ReviewRow) {
  const f = r.finding, a = r.action
  if (f) {
    const list = f.places ?? []
    const p = (props.bidder && list.find(x => x.bidder_id === props.bidder)) || list.find(x => x.bidder_id !== 'tender') || list[0]
    return {
      bidder: who(f.bidder_ids),
      category: f.kind === 'clue' ? '材料比对' : f.category,
      page: pagePart(p),
    }
  }
  if (a) {
    return {
      bidder: a.bidder_id ? (ctx.shorts.value[a.bidder_id] || '本家') : '项目材料',
      category: actionCat[a.type] ?? '人工核对',
      page: pagePart(a),
    }
  }
  return { bidder: '', category: '', page: '' }
}
function meta(r:ReviewRow) {
  const f = r.finding, a = r.action
  return f ? [f.kind === 'clue' ? '材料比对' : f.category, who(f.bidder_ids), placeText(f,ctx.fileNames.value,props.bidder || undefined)].filter(Boolean).join(' · ') :
    a ? [a.bidder_id ? ctx.shorts.value[a.bidder_id] : '项目材料', scopePlace(a,ctx.fileNames.value)].filter(Boolean).join(' · ') : ''
}
function nextAction(type:string) {
  if (type === 'clause') return '对照招标条款，逐项查找本家投标文件的响应原文。'
  if (type === 'quote') return '检查报价表中的报价口径、单位和税率，不用现场口头价格替代书面依据。'
  if (type === 'signing') return '打开这家的文件与签章页，逐页查看后再标注。'
  return '查看所列材料的原件；遇到识读缺口时，不以识别文字代替原件。'
}
const notes = computed(() => ctx.data.value?.coverage ?? [])
function checkCounts(r:BidScopeCheck) {
  const files = r.file_count ?? r.input_file_count
  return [r.bidder_count == null ? '' : `${r.bidder_count} 家`, files == null ? '' : `${files} 份文件`, r.checked_response_count == null ? '' : `${r.checked_response_count} 条响应`, r.certificate_file_count == null ? '' : `${r.certificate_file_count} 份证书文件`, r.signing_file_count == null ? '' : `${r.signing_file_count} 份签章文件`, r.manual_count ? `${r.manual_count} 项人工核对` : '', r.excluded_count ? `已排除 ${r.excluded_count} 条` : ''].filter(Boolean).join(' · ')
}
async function toggle(f:BidFinding) { if (busy.value) return; busy.value = f.id; try { await ctx.dismiss(f.id,!f.dismissed) } finally { busy.value = '' } }
function keyboard(event: KeyboardEvent) {
  if (props.searchActive || !root.value?.isConnected || !workdeskKey(event)) return
  const key = event.key.toLowerCase()
  if (key === 'n' && !event.repeat) { event.preventDefault(); nextPending(); return }
  if (lane.value !== 'manual' && lane.value !== 'cross') return
  if (key === 'u' && current.value && state.value==='confirmed' && !event.repeat) { event.preventDefault(); toggleRead(current.value); return }
  if (key === 'z' && !event.repeat) { event.preventDefault(); wide.value = !wide.value }
  if (key === 'd' && current.value && !event.repeat && !busy.value) { event.preventDefault(); markCurrent('dismissed') }
  if ((key === 'c' || key === 'q') && current.value && progress.value && !event.repeat && !busy.value) { event.preventDefault(); markCurrent(key === 'c' ? 'confirmed' : 'clarify') }
  if (key !== 'j' && key !== 'k') return
  const i = rows.value.findIndex(row => row.key === selected.value)
  const row = rows.value[Math.max(0, Math.min(rows.value.length - 1, i + (key === 'j' ? 1 : -1)))]
  if (!row) return
  event.preventDefault()
  select(row)
  void nextTick(() => root.value?.querySelector('.queue [aria-pressed="true"]')?.scrollIntoView({block:'nearest'}))
}
onMounted(() => { window.addEventListener('keydown', keyboard); window.addEventListener('blur',cancelRead) })
onBeforeUnmount(() => { cancelRead(); window.removeEventListener('blur',cancelRead); window.removeEventListener('keydown', keyboard) })
</script>
<template>
  <section ref="root" class="workspace" aria-labelledby="workspace-title">
    <div class="desk-tabs"><header class="wh"><h2 class="sr-only" id="workspace-title">核查工作台</h2>
      <p class="scope"><span v-if="progress" class="progress" role="status">已过目 {{ progress.done }} / {{ progress.total }}<template v-if="progress.clarify"> · 拟澄清 {{ progress.clarify }}</template></span><button v-if="progress" class="next-pill" type="button" aria-keyshortcuts="N" @click="nextPending">待清零 {{ Math.max(0,progress.total-progress.done)+signGlobal.pending }}<kbd>N</kbd></button><button v-if="bidder" class="link" type="button" @click="emit('clear')">返回全项目</button></p></header>
      <div v-if="c" class="lanes" role="group" aria-label="核查视图">
        <button type="button" :aria-pressed="!searchActive && lane === 'manual'" @click="lane = 'manual'; if (searchActive) emit('exit-search')"><ClipboardList :size="20" /><span><b>人工核对</b><small>条款、日期、报价与原件</small></span><strong>{{ manualCount }} 项</strong></button>
        <button type="button" :aria-pressed="!searchActive && lane === 'cross'" @click="lane = 'cross'; if (searchActive) emit('exit-search')"><GitCompareArrows :size="20" /><span><b>跨家线索</b><small>对照两家材料中的相同或异常之处</small></span><strong>{{ crossBadge }}</strong></button>
        <button type="button" :aria-pressed="!searchActive && lane === 'pricing'" @click="lane = 'pricing'; if (searchActive) emit('exit-search')"><ReceiptText :size="19" /><span><b>报价与关键项</b><small>文件报价与关键条款</small></span><strong>{{ pricingCount ? '已识别 ' + pricingCount + ' 家' : '未识别' }}</strong></button>
        <button type="button" :aria-pressed="!searchActive && lane === 'signing'" @click="lane = 'signing'; if (searchActive) emit('exit-search')"><Stamp :size="19" /><span><b>签章快审</b><small>人工核对投标格式页</small></span><strong>{{ signPages.length && !unmarked ? '✓ ' : '' }}待标 {{ unmarked }} / 共 {{ signPages.length }} 页</strong></button>
      </div><header class="desk-search"><slot name="search" /></header></div>
    <div class="workpane">
      <div v-show="searchActive" id="bid-original-search-results" />
      <div v-show="!searchActive" :inert="searchActive || undefined" class="workpane-content">
    <div v-if="!c" class="notice" role="status">尚未取得本次结果。<button type="button" class="link" @click="emit('retry')">重新读取</button></div>
    <template v-else>
      <p v-if="result?.note" class="notice"><Info :size="15" />{{ result.note }} <button v-if="result.state === 'failed'" type="button" class="link" @click="emit('refresh')">重试更新</button></p>
      <BidPricingMatrix v-if="lane === 'pricing'" :project="project" :bidder="bidder" />
      <BidSigningWall v-else-if="lane === 'signing'" :project="project" :bidder="bidder" :next-pending="signingNext" :active="!searchActive" />
      <div v-else class="columns" :class="{ wide }">
        <section v-if="!wide" class="queue si-card" :aria-label="lane === 'manual' ? '人工核对清单' : '跨家线索清单'">
          <header class="section-h">
            <div class="qh-left">
              <h3>{{ lane === 'manual' ? '待核对事项' : '跨家关联线索' }}</h3>
              <span v-if="progress" class="unread-badge" :class="{ zero: !unread }">{{ unread ? `未核 ${unread}` : '已全部过目' }}</span>
            </div>
            <button v-if="unread" type="button" class="qh-next" aria-keyshortcuts="N" @click="nextPending">下一条<kbd>N</kbd></button>
          </header>
          <div class="queue-scroll"><template v-if="lane === 'manual'">
            <template v-for="group in [{title:'红线线索',note:'严重项',tone:'danger',items:buckets.critical},{title:'需人工核实',note:'按序核查',tone:'warn',items:buckets.pending}]" :key="group.title">
              <section v-if="group.items.length" class="bucket">
                <h4><i class="dot" :class="group.tone" aria-hidden="true" /><span>{{ group.title }}</span><b class="cnt">{{ group.items.length }}</b><small>{{ group.note }}</small></h4>
                <BidReviewRow v-for="r in group.items" :key="r.key" :label="label(r)" :level="r.finding?.level" :bidder="rowParts(r).bidder" :category="rowParts(r).category" :page="rowParts(r).page" :selected="selected === r.key" :state="stateOf(r)" :markable="canMark(r)" :important-scan="priorityGapKeys.has(r.key)" @select="select(r)" @read="toggleRead(r)" />
              </section>
              <p v-else class="group-none">{{ group.title }} 0 项</p>
            </template>

          </template>
          <template v-else>
            <section v-for="p in crossRows.pairs" :key="p.key" class="pair-group">
              <h4>{{ who(p.ids) }}<span>{{ ['优先核对','待核对','仅供参考'][p.rank] }}</span></h4>
              <BidReviewRow v-for="r in p.rows" :key="r.key" :label="label(r)" :selected="selected === r.key" :state="stateOf(r)" :markable="canMark(r)" :important-scan="priorityGapKeys.has(r.key)" @select="select(r)" @read="toggleRead(r)">{{ r.finding?.evidence?.length ?? 0 }} 条证据记录</BidReviewRow>
            </section>
            <section v-if="crossRows.references.length" class="pair-group"><h4>项目参考<span>不归入两家关系</span></h4>
              <BidReviewRow v-for="r in crossRows.references" :key="r.key" :label="label(r)" :selected="selected === r.key" :state="stateOf(r)" :markable="canMark(r)" :important-scan="priorityGapKeys.has(r.key)" @select="select(r)" @read="toggleRead(r)">{{ who(r.finding!.bidder_ids) }}</BidReviewRow>
            </section>
            <p v-if="!crossRows.pairs.length" class="empty" role="status">{{ noCross }}</p>
            <p v-if="cross?.coverage && cross.coverage !== 'complete'" class="explain">未比对或未读到的材料不在结论内。</p>
          </template>
          </div><div class="queue-foot"><div v-if="lane === 'manual'">            <button type="button" class="fold bucket-toggle" :aria-expanded="showScans" @click="showScans = !showScans"><ChevronRight :size="15" :class="{rotate:showScans}"/>覆盖盲区 <b>{{ buckets.gaps.length }} 项</b><small v-if="uncovered.length">{{ uncovered.length }} 个检查范围受限</small></button>
            <div class="bucket" v-if="showScans">
              <p v-if="!buckets.gaps.length && !uncovered.length" class="group-empty">{{ summary ? '未列出具体缺口，不代表全覆盖。' : '未取得本次覆盖记录。' }}</p>
              <p v-for="check in (showScans ? uncovered : [])" :key="check.key" class="group-empty">{{ check.title }} · {{ check.basis }}</p>
              <BidReviewRow v-for="r in buckets.gaps" :key="r.key" :label="label(r)" :bidder="rowParts(r).bidder" :category="rowParts(r).category" :page="rowParts(r).page" :selected="selected === r.key" :state="stateOf(r)" :markable="canMark(r)" :important-scan="priorityGapKeys.has(r.key)" @select="select(r)" @read="toggleRead(r)" />
            </div>
</div>
          <button v-if="excluded.length || lane === 'manual'" type="button" class="fold bucket-toggle" :aria-expanded="showDismissed" @click="showDismissed = !showDismissed"><ChevronRight :size="15" :class="{ rotate: showDismissed }" />已排除 {{ excluded.length }} 项</button>
          <template v-if="showDismissed"><p v-if="!excluded.length" class="group-empty">没有已排除的记录。</p><BidReviewRow v-for="r in excluded" :key="r.key" :label="label(r)" :bidder="rowParts(r).bidder" :category="rowParts(r).category" :page="rowParts(r).page" :selected="selected === r.key" :state="stateOf(r)" :markable="canMark(r)" :important-scan="priorityGapKeys.has(r.key)" @select="select(r)" @read="toggleRead(r)" /></template>
</div>
        </section>
        <div class="detail si-card">
          <div class="detail-tools"><b>{{ current?.finding?.requirement_id||rule ? '证据 · 条款与双原文' : '证据 · 核对材料' }}</b><button class="link" type="button" :aria-pressed="wide" @click="wide = !wide"><Maximize2 :size="14" />{{ wide ? '恢复清单（Z）' : '宽屏看原件（Z）' }}</button></div>
          <div class="detail-scroll" @click="readInteraction"><template v-if="current?.finding"><BidEvidence :key="current.key" :entry="current.finding" @tender="emit('tender')" @files="emit('files',$event)" />
            <div v-if="!progress" class="decision"><span>{{ findingSource[current.finding.source] }} · 仅处理本项</span><button class="link" type="button" :disabled="busy === current.finding.id" @click="toggle(current.finding)">{{ current.finding.dismissed ? '撤销排除' : '不是问题' }}</button></div>
          </template>
          <section v-else-if="action" class="action si-card" aria-label="人工核对依据"><header class="section-h"><h3>核对依据</h3><span>原件与记录</span></header>
            <h4>{{ action.text }}</h4><p v-if="action.reason">{{ action.reason }}</p><p class="location">{{ meta(current!) }}</p><p v-if="rule">{{ '第 ' + rule.seq + ' 条：' + rule.text }}</p>
            <BidClauseSources v-if="action.type === 'clause' && action.requirement_id && action.bidder_id" :requirement-id="action.requirement_id" :bidder-id="action.bidder_id" @tender="emit('tender')" @files="emit('files',$event)" />
            <template v-else-if="action.file_id && action.page && ctx.renderable.value[action.file_id]"><BidPageShot :project-id="ctx.projectId" :file-id="action.file_id" :page="action.page" :loc="action.loc" :alt="scopePlace(action,ctx.fileNames.value)" @zoom="ctx.openPage(action.file_id!,action.page!,action.loc)" /></template>
            <p v-else-if="!action.file_id || !action.page">未记录可预览的原件页，请核对原始材料。</p>
            <BidSigningMark v-if="signMatch" class="inline-mark" :entry="signMatch" />
            <aside><b>下一步</b><p>{{ nextAction(action.type) }}</p>
              <button v-if="action.bidder_id" type="button" class="link" @click="emit('files',action.bidder_id)">查看本家材料</button>
              <button v-else type="button" class="link" @click="emit('tender')">查看招标材料</button></aside>
          </section>
          <section v-else class="empty-detail si-card" aria-label="原文证据"><FileSearch :size="26" /><h3>原文证据</h3><p>{{ lane === 'manual' && manual.scans.length ? '展开低置信扫描页，选择一处核对原件。' : '选中一条记录后，在这里对照来源和原件。' }}</p></section>
          </div><div v-if="progress && current" class="review-actions" aria-label="经办人核对标注">
            <div class="review-buttons">
              <span class="verdict-k">我的判断</span>
              <button type="button" :aria-pressed="state === 'confirmed'" :disabled="!!busy" aria-keyshortcuts="C" @click="markCurrent('confirmed')">{{ state === 'confirmed' ? '✓ 已核对' : '已核对' }}<kbd>C</kbd></button>
              <button type="button" :aria-pressed="state === 'clarify'" :disabled="!!busy" aria-keyshortcuts="Q" @click="markCurrent('clarify')">{{ state === 'clarify' ? '⚑ 已列入拟澄清' : '列入拟澄清' }}<kbd>Q</kbd></button>
              <button type="button" :aria-pressed="state === 'dismissed'" :disabled="!!busy" aria-keyshortcuts="D" @click="markCurrent('dismissed')">{{ state === 'dismissed' ? '× 已排除' : '不是问题' }}<kbd>D</kbd></button>
              <button class="link" type="button" :aria-expanded="noteOpen" @click="if (!noteOpen) confirmRead(); noteOpen = !noteOpen">{{ noteOpen ? '收起备注' : reviewInfo?.note ? '编辑备注' : '添加备注' }}</button>
              <button type="button" class="next" aria-keyshortcuts="N" @click="nextPending">下一条<kbd>N</kbd></button>
            </div>
            <form v-if="noteOpen" class="review-note" @submit.prevent="markCurrent()">
              <label for="bid-review-note">核对备注</label>
              <input id="bid-review-note" v-model="editor" maxlength="200" placeholder="记录本项核对事由（200 字以内）" />
              <button type="submit" :disabled="!!busy || editor.trim() === (reviewInfo?.note ?? '')">保存备注</button>
            </form>
          </div>
        </div>
      </div>
        </template>
      </div>
    </div>
    <footer><span>系统只提供材料核查线索，不作否决、串通认定或中标推荐。</span><div v-if="c" class="foot-tools">
      <details v-if="summary" class="coverage si-card"><summary>检查范围与限制 <span>{{ scope }}</span></summary>
        <div class="coverage-panel"><p v-if="summary.scans">纳入的扫描页：{{ summary.scans.done }} / {{ summary.scans.total }}</p>
        <ul><li v-for="r in summary.checks" :key="r.key"><b>{{ r.title }}</b> · {{ r.key === 'comparison' ? crossScope : checkStatus[r.state] || '未知' }}<p>{{ r.basis }}</p><small>{{ checkCounts(r) }}</small>
          <p v-if="r.baseline_removed?.sentences || r.baseline_removed?.images">已排除招标范本的相同句 {{ r.baseline_removed.sentences ?? 0 }} 句、图片 {{ r.baseline_removed.images ?? 0 }} 张。</p></li></ul>
        <p v-for="n in notes" :key="n">{{ n }}</p></div></details>
      <details v-if="project.policy === 'ai'" class="coverage si-card model-details"><summary>模型补查与状态</summary><div class="coverage-panel"><BidModelCheck :project-id="project.id" :state-key="modelKey" :lookup="c.lookup ?? 0" @changed="emit('changed')" /></div></details>
    </div></footer>
  </section>
</template>
<style scoped>
.workspace { min-width:0; display:grid; gap:7px; }
.workpane { min-width:0; }
.workpane-content { min-width:0; display:grid; gap:10px; }
.wh,.section-h,.row,.lanes button,.fold,.decision,.notice { display:flex; align-items:center; }
.wh,.section-h,.decision { justify-content:space-between; gap:10px; }
.wh h2,.section-h h3,.empty-detail h3 { margin:0; font:var(--si-font-h2); color:var(--si-ink-1); }
.eyebrow { margin:0 0 2px; font:var(--si-font-caption); color:var(--si-blue-ink); }
.scope,.section-h span,.decision,.empty,footer,small { color:var(--si-ink-3); font:var(--si-font-caption); }
.scope { margin:0; } .scope .link { margin-left:8px; }
.lanes { min-width:0; display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); border-bottom:1px solid var(--si-hair); }
.lanes button { gap:5px; min-width:0; min-height:37px; border:0; border-bottom:2px solid transparent; padding:4px 6px; background:none; color:var(--si-ink-2); cursor:pointer; text-align:start; }
.lanes button:hover { background:var(--si-hover-bg); }
.lanes button[aria-pressed="true"] { border-bottom-color:var(--si-brand); color:var(--si-blue-ink); background:var(--si-blue-tint); border-radius:var(--si-radius-sm) var(--si-radius-sm) 0 0; }
.lanes button > span { flex:0 1 auto; min-width:0; overflow-wrap:anywhere; }
.row > span { display:grid; gap:2px; min-width:0; flex:1; }
.lanes small { position:absolute; width:1px; height:1px; padding:0; overflow:hidden; clip-path:inset(50%); white-space:nowrap; }
.lanes svg { flex:none; inline-size:15px; block-size:15px; }
.lanes b { font:var(--si-font-label); }
.lanes button[aria-pressed="true"] b { font-weight:600; }
.lanes strong { padding:1px 6px; border-radius:var(--si-radius-badge); background:var(--si-surface-2); color:var(--si-ink-3); font:var(--si-font-badge); font-variant-numeric:tabular-nums; }
.lanes button[aria-pressed="true"] strong { background:var(--si-surface-1); color:var(--si-blue-ink); }
.columns { display:grid; grid-template-columns:minmax(260px,.88fr) minmax(0,1.45fr); align-items:start; gap:14px; }
.columns.wide { grid-template-columns:minmax(0,1fr); }
.detail-tools { display:flex; justify-content:flex-end; margin:0 0 5px; }
.detail-tools .link { display:inline-flex; align-items:center; gap:4px; font:var(--si-font-meta); }
.inline-mark { margin-top:8px; }
.queue,.detail,.action { min-width:0; }
.queue,.empty-detail,.action,.coverage { box-shadow:none; }
.queue { padding:0; overflow:hidden; }
.section-h { padding:14px 16px; min-height:20px; flex-wrap:wrap; border-bottom:1px solid var(--si-hair); }
.section-h h3 { font:var(--si-font-h3); }
.row,.fold { background:none; width:100%; gap:10px; padding:11px 16px; text-align:start; border:0; cursor:pointer; color:var(--si-ink-2); }
.row { border-bottom:1px solid var(--si-hair-faint); }
.row > span { overflow-wrap:anywhere; }
.row > svg { flex-shrink:0; color:var(--si-ink-3); }
.row b,.action h4,.pair-group h4 { color:var(--si-ink-1); font: var(--si-font-label); }
.row i { width:6px; height:6px; flex:none; border-radius:50%; background:var(--si-warn); }
.row i.severe { background:var(--si-danger); }
.row:hover,.fold:hover { background:var(--si-hover-bg); }
.row[aria-pressed="true"] { background:var(--si-select-bg); }
button:focus-visible,summary:focus-visible { outline:2px solid var(--si-focus); outline-offset:-2px; }
.fold { font:var(--si-font-meta); } .fold b { font-weight:500; } .fold small { margin-left:auto; }
.rotate { transform:rotate(90deg); }
.empty,.explain { margin:14px 16px; }
.pair-group h4 { padding:12px 16px 4px; margin:0; display:flex; align-items:baseline; flex-wrap:wrap; gap:8px; }
.pair-group h4 span { font:var(--si-font-caption); color:var(--si-ink-3); }
.explain,.notice { font:var(--si-font-meta); color:var(--si-warn-ink); } .notice { gap:8px; margin:0; }
.detail { align-self:start; } .decision { padding:8px 2px; }
.link { padding:0; background:none; border:0; font:inherit; color:var(--si-blue-ink); cursor:pointer; }
.empty-detail { text-align:center; padding:32px 12px; color:var(--si-ink-3); } .empty-detail p { margin:6px 0; }
.action { padding:0 16px 16px; } .action .section-h { padding-inline:0; } .action h4 { margin:14px 0 4px; }
.action p,.coverage p { margin:4px 0; overflow-wrap:anywhere; } .location { font:var(--si-font-meta); color:var(--si-ink-3); }
aside { margin-top:16px; padding-top:10px; border-top:1px solid var(--si-hair); } aside b { font:var(--si-font-label-sm); }
.coverage { padding:10px 16px; } summary { cursor:pointer; font:var(--si-font-label); } summary span { margin-left:6px; font:var(--si-font-caption); color:var(--si-ink-3); }
.coverage ul { margin:8px 0; padding:0; list-style:none; display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; }
.coverage li { padding-top:8px; border-top:1px solid var(--si-hair); }
footer {display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:4px 8px;padding:4px 0 0;}
.foot-tools {display:flex;align-items:center;gap:8px;}
.foot-tools .coverage {position:relative;max-width:100%;padding:0;border:0;background:none;}
.coverage[open] .coverage-panel {position:absolute;bottom:calc(100% + 6px);right:0;width:min(70vw,540px);max-height:44vh;overflow:auto;z-index:15;padding:10px 14px;border:1px solid var(--si-hair);border-radius:var(--si-radius-control);background:var(--si-surface-1);box-shadow:var(--si-shadow-pop);}

.progress { display:inline-block; margin-inline-end:8px; color:var(--si-blue-ink); }
.review-state { font:var(--si-font-caption); color:var(--si-ink-3); margin-inline-start:3px; white-space:nowrap; }
.review-state.confirmed { color:var(--si-blue-ink); } .review-state.clarify { color:var(--si-warn-ink); }
.review-actions { display:grid; gap:6px; padding:6px 0; }
.review-buttons,.review-note { display:flex; align-items:center; flex-wrap:wrap; gap:5px; }
.review-buttons button:not(.link),.review-note button,.review-note input { background:var(--si-surface-1); border:1px solid var(--si-hair); border-radius:var(--si-radius-control); padding:5px 7px; color:var(--si-ink-2); font:var(--si-font-meta); }
.review-buttons button { cursor:pointer; } .review-buttons button[aria-pressed="true"] { background:var(--si-select-bg); border-color:var(--si-brand); color:var(--si-blue-ink); }
.review-note label { color:var(--si-ink-3); font:var(--si-font-meta); }
.review-note input { flex:1; min-width:min(100%,180px); }
.review-note button:disabled { color:var(--si-ink-3); }
@media(max-width:900px) { .lanes { grid-template-columns:repeat(2,minmax(0,1fr)); } }
@media(max-width:1050px) { .columns { grid-template-columns:minmax(215px,.8fr) minmax(0,1.25fr); } }
@media(max-width:790px) { .columns,.coverage ul { grid-template-columns:minmax(0,1fr); } .lanes button { flex-wrap:wrap; padding:8px; } }
.sr-only { position:absolute; width:1px;height:1px; overflow:hidden; clip-path:inset(50%); }
.workspace { grid-template-areas:"views status" "body body" "foot foot";grid-template-columns:minmax(0,1fr) auto; gap:0 10px; }
.wh { grid-area:status;white-space:nowrap; } .lanes { grid-area:views; } .workpane { grid-area:body; margin-top:10px; } footer{grid-area:foot;}
.bucket h4,.bucket-toggle { display:flex;align-items:center;gap:6px; background:none;padding:10px 12px 6px; margin:0; font:var(--si-font-label-sm); color:var(--si-ink-2); }
.bucket-toggle { padding:10px 14px; color:var(--si-ink-2); background:var(--si-surface-1); }
.bucket h4 .cnt { padding:0 6px; border-radius:var(--si-radius-badge); background:var(--si-surface-1); border:1px solid var(--si-hair); font:var(--si-font-badge); color:var(--si-ink-2); font-variant-numeric:tabular-nums; }
.bucket h4 small { margin-left:auto; font:var(--si-font-badge); color:var(--si-ink-4); }
.group-empty { color:var(--si-ink-3);font:var(--si-font-caption);margin:7px 14px; }
.group-none { margin:0; padding:8px 14px 2px; color:var(--si-ink-4); font:var(--si-font-badge); }
.dot { flex:none; display:inline-block; width:7px; height:7px; border-radius:50%; background:var(--si-ink-4); }
.dot.danger { background:var(--si-danger); } .dot.warn { background:var(--si-warn); }
@media(max-width:760px){.workspace{grid-template-columns:minmax(0,1fr);grid-template-areas:"views" "status" "body" "foot";}.wh{justify-content:flex-end;}}

.desk-tabs { grid-area:1 / 1 / 2 / -1; display:flex; align-items:center; gap:8px; min-width:0; border-bottom:1px solid var(--si-hair); }
.desk-tabs .lanes { order:0; flex:1; border:0; display:flex; gap:4px; overflow-x:auto; scrollbar-width:none; }
.desk-tabs .lanes button { flex:none; white-space:nowrap; padding:6px 10px; }
.desk-search { order:1; min-width:0; flex:0 1 240px; }
.desk-tabs .wh { order:2; }
.next-pill { display:inline-flex; align-items:center; gap:4px; margin-inline-start:6px; padding:2px 8px; border:1px solid var(--si-brand-line); border-radius:var(--si-radius-badge); background:var(--si-blue-tint); color:var(--si-blue-ink); font:var(--si-font-badge); cursor:pointer; }
.next-pill:hover { background:var(--si-select-bg); }
.queue { background:var(--si-surface-2); border-color:var(--si-hair); }
.queue-scroll { padding:4px 0 8px; min-width:0; }
.detail-scroll { min-width:0; background:var(--si-bg-canvas); }
.queue-foot { border-top:1px solid var(--si-hair); background:var(--si-surface-1); }
.queue-foot .bucket { padding-top:4px; background:var(--si-surface-2); }
kbd { margin-inline-start:6px; padding:0 4px; border:1px solid var(--si-hair); border-radius:4px; font:var(--si-font-badge); color:var(--si-ink-3); background:var(--si-surface-1); }
.queue .section-h { padding:11px 14px; background:var(--si-surface-1); border-bottom:1px solid var(--si-hair); }
.qh-left { display:flex; align-items:center; gap:8px; }
.unread-badge { padding:2px 8px; border-radius:var(--si-radius-badge); background:var(--si-warn-soft); color:var(--si-warn-ink); font:var(--si-font-badge); font-variant-numeric:tabular-nums; }
.unread-badge.zero { background:var(--si-ok-soft); color:var(--si-ok-ink); }
.qh-next { display:inline-flex; align-items:center; padding:3px 9px; border:1px solid var(--si-brand-line); border-radius:var(--si-radius-control); background:var(--si-surface-1); color:var(--si-blue-ink); font:var(--si-font-badge); cursor:pointer; }
.qh-next:hover { background:var(--si-blue-tint); }
.detail-tools { justify-content:space-between; margin:0; padding:10px 18px; background:var(--si-surface-1); border-bottom:1px solid var(--si-hair); }
.detail-tools > b { font:var(--si-font-label-sm); color:var(--si-ink-2); }
.detail { padding:0; border-color:var(--si-hair); }
.detail-scroll :deep(.ev.si-card) { border:0; box-shadow:none; background:transparent; }
.detail-scroll :deep(.ev-h:not(:has(button))) { display:none; }
.detail-scroll :deep(.ev-h > b) { display:none; }
.review-actions { padding:12px 18px; border-top:1px solid var(--si-hair); background:var(--si-surface-1); box-shadow:0 -4px 14px -8px rgba(15, 23, 42, .08); }
.review-buttons { justify-content:flex-start; gap:8px; }
.review-buttons .verdict-k { font:var(--si-font-badge); color:var(--si-ink-4); margin-inline-end:4px; }
.review-buttons button:not(.link):not(.next) { display:inline-flex; align-items:center; min-height:34px; padding:6px 12px; font:var(--si-font-label-sm); transition:background-color .14s ease, border-color .14s ease; }
.review-buttons button:not(.link):not(.next):hover { background:var(--si-surface-2); }
.review-buttons button[aria-pressed="true"] { background:var(--si-blue-tint); border-color:var(--si-brand); color:var(--si-blue-ink); font-weight:600; }
.review-buttons .next { margin-inline-start:auto; display:inline-flex; align-items:center; min-height:34px; padding:6px 14px; border:1px solid var(--si-brand); border-radius:var(--si-radius-control); background:var(--si-brand); color:var(--si-white); font:var(--si-font-label-sm); font-weight:600; cursor:pointer; box-shadow:var(--si-btn-shadow); }
.review-buttons .next:hover { background:var(--si-blue-press); }
.review-buttons .next kbd { background:rgba(255,255,255,.18); border-color:rgba(255,255,255,.35); color:var(--si-white); }
@media(min-width:1024px) {
  .workspace { grid-template-rows:auto minmax(0,1fr) auto; }
  .workpane,.workpane-content,.columns,#bid-original-search-results { min-height:0; }
  .workpane-content { height:100%; display:flex; flex-direction:column; gap:6px; }
  .columns { flex:1 1 0; grid-template-columns:minmax(260px, min(32%,340px)) minmax(0,1fr); align-items:stretch; gap:12px; }
  .columns.wide { grid-template-columns:minmax(0,1fr); }
  .queue,.detail { display:flex; flex-direction:column; align-self:stretch; min-height:0; overflow:hidden; }
  .queue-scroll,.detail-scroll { flex:1 1 0; min-height:0; overflow:auto; }
  .queue-foot { max-height:40%; overflow:auto; }
  .review-actions { flex:none; }
  .workpane-content > :deep(.matrix),.workpane-content > :deep(.wall) { flex:1 1 0; min-height:0; overflow:auto; }
  #bid-original-search-results { height:100%; overflow:auto; }
  footer { padding:6px 0; }
}
@media (max-width:1190px) { .desk-search {flex-basis:172px;} .desk-tabs .lanes button {padding-inline:4px;} .desk-tabs .lanes strong {font-size:.7em;} }
@media (max-width:900px) { .desk-tabs{flex-wrap:wrap;} .desk-tabs .wh{order:1;} .desk-search {order:2;flex-basis:min(100%,240px);} }
</style>
