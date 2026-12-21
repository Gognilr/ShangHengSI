<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessageBox } from 'element-plus'
import { bidApi, type BidProject, type BidSigning, type BidSignMark } from '@/api/bid'
import { bidResultsKey } from './results'
import { workdeskKey } from './workdeskKeys'
import { buildSignSlots, pageRedHint, signPageKey as key, type SealHint } from './signingSlots'

const props = defineProps<{ project: BidProject; bidder: string; nextPending?: number; active?: boolean }>()
const ctx = inject(bidResultsKey)!
const root = ref<HTMLElement>()
const cropped = ref(false)
const hideConditional = ref(false)
const noRedFirst = ref(false)
const pendingOnly = ref(false)
const activeKey = ref('')
const busy = ref(false)
const status = ref('')
const positions = ref<Record<string, number>>({})
const red = ref<Record<string, SealHint | null>>({})
const undo = ref<{ task: string; keys: string[] } | null>(null)
const imgFailed = ref(false)
let live = true

const all = computed(() => ctx.data.value?.signing ?? [])
const bidders = computed(() => props.project.bidders.filter(b => !props.bidder || b.id === props.bidder))
const bidderSet = computed(() => new Set(bidders.value.map(b => b.id)))
const scopedSigning = computed(() => all.value.filter(p => bidderSet.value.has(p.bidder_id)))
const slots = computed(() => buildSignSlots(ctx.data.value?.requirements ?? [], all.value))
const hasConditional = computed(() => slots.value.some(s => s.conditional))
const displayed = computed(() => slots.value.filter(s => (!hideConditional.value || !s.conditional)
  && (!pendingOnly.value || s.signing.some(p => bidderSet.value.has(p.bidder_id) && p.mark == null) || (s.tender && !s.conditional && bidders.value.some(b => !s.signing.some(p => p.bidder_id === b.id))))))
const flat = computed(() => bidders.value.flatMap(b => all.value.filter(p => p.bidder_id === b.id
  && displayed.value.some(r => r.signing.some(s => key(s) === key(p))) && (!pendingOnly.value || p.mark == null))))
const active = computed(() => flat.value.find(s => key(s) === activeKey.value))
const activeSlot = computed(() => slots.value.find(r => r.signing.some(p => key(p) === activeKey.value)))
const activeBidder = computed(() => props.project.bidders.find(b => b.id === active.value?.bidder_id))
const cellKey = (slot: string, id: string) => JSON.stringify([slot, id])

const stats = computed(() => {
  let todo = 0, missing = 0, unclear = 0, stamped = 0
  for (const s of scopedSigning.value) {
    if (s.mark === 'missing') missing++
    else if (s.mark === 'unclear') unclear++
    else if (s.mark === 'stamped') stamped++
    else todo++
  }
  return { todo, missing, unclear, stamped, total: scopedSigning.value.length }
})

const activeCellInfo = computed(() => {
  if (!active.value || !activeSlot.value) return null
  return fullCell(activeSlot.value, active.value.bidder_id)
})

const activeStateText = computed(() => {
  const m = active.value?.mark
  if (m === 'stamped') return '已标为已盖章'
  if (m === 'missing') return '已标为缺章'
  if (m === 'unclear') return '已标为看不清'
  return '待人工标注'
})

const canBatchActive = computed(() => {
  if (!active.value || !activeSlot.value) return false
  return activeSlot.value.signing.some(p => p.bidder_id === active.value!.bidder_id && p.mark === null && canPreview(p))
})

function priorityIndex(pages: BidSigning[]) {
  const byMark = (m: BidSignMark | null) => pages.findIndex(p => p.mark === m)
  for (const target of ['missing', 'unclear', null] as const) {
    const idx = byMark(target)
    if (idx >= 0) return idx
  }
  return 0
}

function fullCell(slot: typeof displayed.value[number], bid: string) {
  const id = cellKey(slot.id, bid)
  const pages = slot.signing.filter(s => s.bidder_id === bid && (!pendingOnly.value || s.mark == null))
  const ordered = noRedFirst.value ? [...pages].sort((a, b) => Number(!!red.value[key(a)]) - Number(!!red.value[key(b)])) : pages
  const saved = positions.value[id]
  const n = saved == null
    ? priorityIndex(ordered)
    : Math.min(saved, Math.max(0, ordered.length - 1))
  return { id, pages: ordered, n, page: ordered[n] }
}

function cellLabel(s: BidSigning) {
  const p = s.page ? `P${s.page}` : ''
  if (s.mark === 'stamped') return p ? `✓ ${p}` : '✓ 已标'
  if (s.mark === 'missing') return p ? `缺章 ${p}` : '缺章'
  if (s.mark === 'unclear') return p ? `看不清 ${p}` : '看不清'
  return p ? `待标 ${p}` : '待标'
}

function pageChipState(s: BidSigning) {
  if (s.mark === 'stamped') return '已标'
  if (s.mark === 'missing') return '缺章'
  if (s.mark === 'unclear') return '看不清'
  return '待标'
}

function canPreview(s: BidSigning) { return s.renderable && Boolean(s.page) && !!ctx.renderable.value[s.file_id] }
function url(s: BidSigning, width = 960) { return bidApi.pageUrl(ctx.projectId, s.file_id, s.page!, width) }
function show(s: BidSigning) { if (canPreview(s)) ctx.openPage(s.file_id, s.page!, s.loc) }

function readImage(img: HTMLImageElement, s: BidSigning) {
  try { red.value[key(s)] = pageRedHint(img) } catch { red.value[key(s)] = null }
}
function imageFailed(_event: Event, s: BidSigning) {
  red.value[key(s)] = null
  imgFailed.value = true
}
async function scan(s: BidSigning) {
  if (Object.hasOwn(red.value, key(s))) return red.value[key(s)]
  const task = ctx.projectId
  return new Promise<SealHint | null>(resolve => {
    const img = new Image()
    img.onload = () => { if (live && task === ctx.projectId) readImage(img, s); resolve(red.value[key(s)] ?? null) }
    img.onerror = () => resolve(null)
    img.src = url(s, 520)
  })
}

async function select(s?: BidSigning, focus = false) {
  if (!s) return
  activeKey.value = key(s)
  imgFailed.value = false
  const row = slots.value.find(r => r.signing.some(p => key(p) === key(s)))
  if (row) {
    const c = fullCell(row, s.bidder_id)
    const n = c.pages.findIndex(p => key(p) === key(s))
    if (n >= 0) positions.value[c.id] = n
  }
  if (focus) {
    await nextTick()
    root.value?.querySelector<HTMLElement>('.cell-btn.picked')?.scrollIntoView({ block: 'nearest' })
  }
}

function jumpNextPending() {
  const idx = active.value ? flat.value.findIndex(p => key(p) === key(active.value!)) : -1
  const ordered = idx >= 0 ? [...flat.value.slice(idx + 1), ...flat.value.slice(0, idx + 1)] : flat.value
  const next = ordered.find(p => p.mark == null)
  if (next) void select(next, true)
}

watch(flat, list => {
  if (!active.value) {
    const firstTodo = list.find(p => p.mark == null) ?? list[0]
    void select(firstTodo)
  }
}, { immediate: true })
watch(() => props.nextPending, async value => {
  if (!value) return
  jumpNextPending()
}, { immediate: true })
watch(() => props.project.id, () => { undo.value = null; red.value = {}; positions.value = {}; status.value = ''; imgFailed.value = false })

function step(cell: ReturnType<typeof fullCell>, delta: number) {
  const p = cell.pages[cell.n + delta]
  if (p) void select(p)
}

async function mark(s: BidSigning, next: BidSignMark) {
  if (busy.value) return
  const desired = s.mark === next ? null : next
  busy.value = true
  try {
    const saved = await ctx.markSigning([s], desired)
    if (saved && undo.value) undo.value = { ...undo.value, keys: undo.value.keys.filter(k => k !== key(s)) }
    if (saved && desired) {
      const nextTodo = flat.value.slice(flat.value.findIndex(p => key(p) === key(s)) + 1).find(p => p.mark == null)
      if (nextTodo) void select(nextTodo, true)
    }
  } finally { busy.value = false }
}

async function markAll(id: string) {
  if (busy.value) return
  const task = ctx.projectId
  const slot = activeSlot.value
  if (!slot || active.value?.bidder_id !== id) return
  const initial = slot.signing.filter(s => s.bidder_id === id && s.mark == null && canPreview(s))
  if (!initial.length) return
  busy.value = true; status.value = '正在核对可预览页的红色提示…'
  try {
    for (let i = 0; i < initial.length; i += 4) {
      await Promise.all(initial.slice(i, i + 4).map(scan))
      if (!live || ctx.projectId !== task) return
    }
    const candidates = initial.filter(s => !!red.value[key(s)])
    if (!candidates.length) { status.value = '无带可靠红色提示的待标页：未写入任何标注。'; return }
    await ElMessageBox.confirm(
      '槽位「' + slot.title + '」仅纳入 ' + candidates.length + ' 页可预览、有红色提示的待标页。红色提示不代表公章；请确认已在原件逐页核对。空槽、无法预览及无提示的页会跳过。',
      '确认本家签章标注', { confirmButtonText: '已逐页核对并标注', cancelButtonText: '取消', closeOnClickModal: false, type: 'warning' })
    if (!live || ctx.projectId !== task) return
    const newest = (await bidApi.check(task)).signing
    if (!live || ctx.projectId !== task) return
    const ids = new Set(candidates.map(key)), fresh = newest.filter(s => ids.has(key(s)) && s.bidder_id === id && s.mark == null && canPreview(s))
    const actual = all.value.filter(s => fresh.some(p => key(p) === key(s)) && s.mark == null)
    if (actual.length !== ids.size) { status.value = '待标页已有变化，请重新核对。'; return }
    if (await ctx.markSigning(actual, 'stamped', true)) {
      undo.value = { task, keys: actual.map(key) }
      status.value = '已标注 ' + actual.length + ' 页；其余保留原状态。'
    } else status.value = '没有确认批量标注已保存，请重新查看。'
  } catch { status.value = '未完成批量标注，请检查当前状态。' }
  finally { busy.value = false }
}

async function undoBatch() {
  const record = undo.value
  if (!record || busy.value || !record.keys.length || record.task !== ctx.projectId) return
  busy.value = true
  try {
    const current = (await bidApi.check(record.task)).signing
    if (!live || record.task !== ctx.projectId) return
    const ids = new Set(record.keys)
    const unchanged = current.filter(s => ids.has(key(s)) && s.mark === 'stamped')
    const actual = all.value.filter(s => unchanged.some(p => key(p) === key(s)) && s.mark === 'stamped')
    const ok = !actual.length || await ctx.markSigning(actual, null, true)
    if (ok) { undo.value = null; status.value = '已撤销本次 ' + actual.length + ' 页，未覆盖后续标注。' }
    else status.value = '撤销未确认保存，请重试。'
  } catch { status.value = '撤销失败，请重试。' }
  finally { busy.value = false }
}

function keys(e: KeyboardEvent) {
  if (props.active === false || !workdeskKey(e) || !root.value?.getClientRects().length || busy.value) return
  const k = e.key.toLowerCase()
  const delta = ['arrowleft', 'k'].includes(k) ? -1 : ['arrowright', 'j'].includes(k) ? 1 : 0
  if (delta && flat.value.length) {
    e.preventDefault()
    const i = flat.value.findIndex(s => key(s) === activeKey.value)
    void select(flat.value[Math.max(0, Math.min(i + delta, flat.value.length - 1))], true)
    return
  }
  if (k === 'l' && !e.repeat) { e.preventDefault(); cropped.value = !cropped.value; return }
  if (!active.value || e.repeat) return
  const map: Record<string, BidSignMark> = { 1: 'stamped', 2: 'missing', 3: 'unclear' }
  if (k in map) { e.preventDefault(); void mark(active.value, map[k]!); return }
  if (k === ' ' && !(e.target instanceof Element && root.value.contains(e.target) && e.target.closest('button,a')) && canPreview(active.value)) {
    e.preventDefault(); show(active.value)
  }
}
onMounted(() => window.addEventListener('keydown', keys))
onBeforeUnmount(() => { live = false; window.removeEventListener('keydown', keys) })

const zoomStyle = computed(() => {
  if (!cropped.value || !active.value) return undefined
  const hint = red.value[key(active.value)]
  const ox = hint ? Math.min(88, Math.max(12, hint.x)) : 50
  const oy = hint ? Math.min(92, Math.max(12, hint.y)) : 84
  return {
    'transform-origin': `${ox}% ${oy}%`,
    transform: 'scale(2.1)',
  }
})

const markOpts: { value: BidSignMark; label: string; keyHint: string }[] = [
  { value: 'stamped', label: '已盖章', keyHint: '1' },
  { value: 'missing', label: '缺章', keyHint: '2' },
  { value: 'unclear', label: '看不清', keyHint: '3' },
]
</script>

<template>
  <section ref="root" class="wall si-card" aria-label="签章与证照快审">
    <p v-if="status" class="status-bar" role="status">
      {{ status }}
      <button v-if="undo?.keys.length" type="button" class="link" :disabled="busy" @click="undoBatch">撤销批量盖章</button>
    </p>

    <div v-if="displayed.length" class="sign-split">
      <!-- 左侧：浅灰工作区 + 顶部进度筛选 + 卡片矩阵 + 当前槽位页明细 -->
      <aside class="sign-left" aria-label="格式页索引与进度">
        <header class="left-head">
          <div class="left-title-row">
            <h3>格式页索引</h3>
            <span class="scope-pill">{{ bidder ? (ctx.shorts.value[bidder] || '本家') : '全项目' }}</span>
          </div>
          <div class="stat-strip" role="status" aria-label="签章核对统计">
            <span class="stat-item" :class="{ focus: stats.todo > 0 }">
              <i v-if="stats.todo > 0" class="dot brand" aria-hidden="true" />待标 <b class="num">{{ stats.todo }}</b>
            </span>
            <span v-if="stats.missing > 0" class="stat-item danger">
              <i class="dot danger" aria-hidden="true" />缺章 <b class="num">{{ stats.missing }}</b>
            </span>
            <span v-if="stats.unclear > 0" class="stat-item warn">
              <i class="dot warn" aria-hidden="true" />看不清 <b class="num">{{ stats.unclear }}</b>
            </span>
            <span class="stat-item done">已标 <b class="num">{{ stats.stamped }}</b> / {{ stats.total }}</span>
          </div>
          <div class="left-filter-bar">
            <div class="seg" role="group" aria-label="显示范围">
              <button type="button" :aria-pressed="!pendingOnly" @click="pendingOnly = false">全部</button>
              <button type="button" :aria-pressed="pendingOnly" @click="pendingOnly = true">仅看待标</button>
            </div>
            <label class="red-opt"><input v-model="noRedFirst" type="checkbox">无红章排前</label>
            <button v-if="hasConditional" type="button" class="toggle-link" :aria-pressed="hideConditional" @click="hideConditional = !hideConditional">隐藏条件性</button>
          </div>
        </header>

        <div class="left-body">
          <div class="matrix-card">
            <div class="idx-scroll">
              <table class="idx-table">
                <thead>
                  <tr>
                    <th scope="col">格式页</th>
                    <th v-for="b in bidders" :key="b.id" scope="col" :title="b.name">
                      {{ b.code.replace(/[（）()]/g, '') }} {{ b.short || b.name }}
                    </th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="row in displayed" :key="row.id" :class="{ 'row-active': activeSlot?.id === row.id }">
                    <th scope="row">
                      <span>{{ row.title }}</span>
                      <small v-if="row.conditional">条件性</small>
                    </th>
                    <td v-for="b in bidders" :key="b.id">
                      <template v-for="c in [fullCell(row, b.id)]" :key="c.id">
                        <button
                          v-if="c.page"
                          type="button"
                          class="cell-btn"
                          :class="[c.page.mark || 'todo', { picked: activeKey === key(c.page) || (activeSlot?.id === row.id && active?.bidder_id === b.id) }]"
                          :aria-pressed="activeKey === key(c.page)"
                          @click="select(c.page)"
                        >
                          <i v-if="c.page.mark === 'missing'" class="dot danger" aria-hidden="true" />
                          <i v-else-if="c.page.mark === 'unclear'" class="dot warn" aria-hidden="true" />
                          <span>{{ cellLabel(c.page) }}</span>
                          <span v-if="c.pages.length > 1" class="cell-cnt num">({{ c.pages.length }})</span>
                        </button>
                        <span v-else class="cell-empty" :class="{ required: row.tender && !row.conditional && !row.signing.some(p => p.bidder_id === b.id) }">
                          {{ row.conditional ? '按需' : row.signing.some(p => p.bidder_id === b.id) ? '已标注' : '未定位' }}
                        </span>
                      </template>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          <section v-if="active && activeSlot && activeCellInfo" class="slot-card" aria-label="当前槽位页码明细">
            <header class="slot-card-head">
              <div class="slot-card-title">
                <b>{{ activeBidder ? `${activeBidder.code.replace(/[（）()]/g, '')} ${activeBidder.short || activeBidder.name}` : '' }} · {{ activeSlot.title }}</b>
                <span class="num">共 {{ activeCellInfo.pages.length }} 页</span>
              </div>
              <button
                v-if="canBatchActive"
                type="button"
                class="batch-btn"
                :disabled="busy"
                @click="markAll(active.bidder_id)"
              >批量标红章页</button>
            </header>
            <div class="page-chips" role="list">
              <button
                v-for="p in activeCellInfo.pages"
                :key="key(p)"
                type="button"
                role="listitem"
                class="page-chip"
                :class="[p.mark || 'todo', { on: activeKey === key(p) }]"
                :aria-current="activeKey === key(p) ? 'true' : undefined"
                @click="select(p)"
              >
                <i v-if="p.mark === 'missing'" class="dot danger" aria-hidden="true" />
                <i v-else-if="p.mark === 'unclear'" class="dot warn" aria-hidden="true" />
                <span class="num">{{ p.page ? `P${p.page}` : '未分页' }}</span>
                <small>{{ pageChipState(p) }}</small>
              </button>
            </div>
          </section>
        </div>
      </aside>

      <!-- 右侧：当前页大图预览舞台 -->
      <div class="sign-right" aria-label="当前签章页预览">
        <template v-if="active">
          <header class="stage-head">
            <div class="stage-title">
              <div class="stage-title-main">
                <h3>
                  {{ activeBidder ? `${activeBidder.code.replace(/[（）()]/g, '')} ${activeBidder.short || activeBidder.name}` : '' }}
                  · {{ active.title }}<template v-if="active.page"> 第 {{ active.page }} 页</template>
                </h3>
                <span class="state-tag" :class="active.mark || 'todo'">{{ activeStateText }}</span>
              </div>
              <p>红色仅辅助定位，不代表已盖章</p>
            </div>
            <div class="stage-head-acts">
              <button v-if="canPreview(active)" type="button" class="stage-act" :aria-pressed="cropped" @click="cropped = !cropped">
                {{ cropped ? '还原全页' : '放大落款' }} <kbd>L</kbd>
              </button>
              <button v-if="canPreview(active)" type="button" class="stage-act primary" @click="show(active)">
                打开原件<template v-if="active.page"> · P{{ active.page }}</template> ↗
              </button>
            </div>
          </header>

          <div class="stage-box">
            <p v-if="!canPreview(active)" class="stage-empty">该格式无可预览页图，请直接核对原始文件。</p>
            <p v-else-if="imgFailed" class="stage-empty">本页暂时无法显示页图，请核对原件。</p>
            <div v-else class="paper-stage" :class="{ cropped }" @click="cropped = !cropped">
              <img
                :key="key(active)"
                :src="url(active, 1100)"
                :alt="`${active.file} 第 ${active.page} 页`"
                :style="zoomStyle"
                @load="e => readImage(e.target as HTMLImageElement, active!)"
                @error="e => imageFailed(e, active!)"
              >
            </div>
          </div>

          <div class="stage-bar">
            <span class="file-sub" :title="active.file">{{ active.file }}</span>
            <span v-if="activeCellInfo && activeCellInfo.pages.length > 1" class="stepper">
              <button type="button" :disabled="activeCellInfo.n === 0" @click="step(activeCellInfo, -1)">‹ 上一页</button>
              <span class="num">{{ activeCellInfo.n + 1 }} / {{ activeCellInfo.pages.length }}</span>
              <button type="button" :disabled="activeCellInfo.n + 1 >= activeCellInfo.pages.length" @click="step(activeCellInfo, 1)">下一页 ›</button>
            </span>
          </div>
        </template>
        <div v-else class="stage-box">
          <p class="stage-empty">请在左侧选择一个格式页查看原件并标注。</p>
        </div>
      </div>
    </div>

    <p v-else class="empty-wall">当前范围未记录可用签章槽位，请结合原件核对。</p>

    <!-- 底部统一操作栏 -->
    <footer v-if="active" class="sign-foot" aria-label="签章标注操作">
      <div class="mark-group" role="radiogroup" :aria-label="`${active.title} 的签章标注`">
        <button
          v-for="m in markOpts"
          :key="m.value"
          type="button"
          role="radio"
          :aria-checked="active.mark === m.value"
          :class="['mark-btn', m.value, { on: active.mark === m.value }]"
          :disabled="busy"
          @click="mark(active, m.value)"
        >{{ m.label }}<kbd>{{ m.keyHint }}</kbd></button>
      </div>
      <button type="button" class="next-btn" aria-keyshortcuts="N" @click="jumpNextPending">
        下一页待标<kbd>N</kbd>
      </button>
    </footer>
  </section>
</template>

<style scoped>
.wall { min-width: 0; display: flex; flex-direction: column; overflow: hidden; background: var(--si-surface-1); }
.status-bar { flex: none; margin: 0; padding: 7px 18px; background: var(--si-blue-tint); color: var(--si-blue-ink); font: var(--si-font-meta); display: flex; align-items: center; gap: 10px; border-bottom: 1px solid var(--si-brand-line); }

.sign-split { flex: 1; min-height: 0; display: grid; grid-template-columns: minmax(340px, 42%) minmax(0, 1fr); }

/* 左侧微灰工作腔 */
.sign-left { min-width: 0; min-height: 0; display: flex; flex-direction: column; background: var(--si-card-2); border-right: 1px solid var(--si-hair); }
.left-head { flex: none; padding: 12px 14px 10px; display: flex; flex-direction: column; gap: 8px; border-bottom: 1px solid var(--si-hair-faint); }
.left-title-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.left-title-row h3 { margin: 0; font: var(--si-font-h3); color: var(--si-ink-1); }
.scope-pill { padding: 1px 8px; border-radius: var(--si-radius-sm); background: var(--si-surface-2); color: var(--si-ink-3); font: var(--si-font-badge); }

.stat-strip { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 12px; font: var(--si-font-caption); color: var(--si-ink-3); }
.stat-item { display: inline-flex; align-items: center; gap: 4px; }
.stat-item b { font-weight: 600; color: var(--si-ink-2); }
.stat-item.focus { color: var(--si-ink-1); }
.stat-item.focus b { color: var(--si-blue-ink); }
.stat-item.danger, .stat-item.danger b { color: var(--si-danger-ink); }
.stat-item.warn, .stat-item.warn b { color: var(--si-warn-ink); }
.stat-item.done { margin-inline-start: auto; }
.dot { display: inline-block; width: 6px; height: 6px; border-radius: 50%; flex: none; }
.dot.brand { background: var(--si-brand); }
.dot.danger { background: var(--si-danger); }
.dot.warn { background: var(--si-warn); }

.left-filter-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 10px; }
.seg { display: inline-flex; padding: 2px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-sm); background: var(--si-surface-2); gap: 2px; }
.seg button { padding: 2px 9px; border: 0; border-radius: var(--si-radius-sm); background: transparent; color: var(--si-ink-2); font: var(--si-font-caption); cursor: pointer; }
.seg button[aria-pressed="true"] { background: var(--si-surface-1); color: var(--si-blue-ink); font-weight: 600; box-shadow: var(--si-shadow-1); }
.red-opt { display: inline-flex; align-items: center; gap: 4px; color: var(--si-ink-3); font: var(--si-font-caption); cursor: pointer; }
.toggle-link { border: 0; padding: 2px 4px; background: none; color: var(--si-ink-3); font: var(--si-font-caption); cursor: pointer; margin-inline-start: auto; }
.toggle-link[aria-pressed="true"] { color: var(--si-blue-ink); font-weight: 600; }

.left-body { flex: 1; min-height: 0; overflow: auto; padding: 12px 14px; display: flex; flex-direction: column; gap: 12px; }
.matrix-card { background: var(--si-surface-1); border: 1px solid var(--si-hair); border-radius: var(--si-radius-control); overflow: hidden; box-shadow: var(--si-shadow-1); }
.idx-scroll { overflow-x: auto; }
.idx-table { width: 100%; border-collapse: collapse; font: var(--si-font-meta); }
.idx-table thead th { padding: 8px 8px; text-align: left; background: var(--si-surface-2); border-bottom: 1px solid var(--si-hair); font: var(--si-font-caption); font-weight: 600; color: var(--si-ink-2); white-space: nowrap; }
.idx-table tbody tr.row-active { background: var(--si-card-2); }
.idx-table tbody th, .idx-table tbody td { padding: 8px 8px; border-bottom: 1px solid var(--si-hair-faint); text-align: left; vertical-align: middle; }
.idx-table tbody tr:last-child th, .idx-table tbody tr:last-child td { border-bottom: 0; }
.idx-table tbody th { font-weight: 500; color: var(--si-ink-1); }
.idx-table tbody th small { display: block; font: var(--si-font-badge); color: var(--si-ink-4); font-weight: 400; }

.cell-btn { display: inline-flex; align-items: center; gap: 4px; padding: 3px 8px; border: 1px solid transparent; border-radius: var(--si-radius-sm); background: transparent; color: var(--si-ink-1); font: var(--si-font-caption); font-variant-numeric: tabular-nums; cursor: pointer; white-space: nowrap; }
.cell-btn:hover { background: var(--si-hover-bg); }
.cell-btn.todo { border-color: var(--si-hair-strong); background: var(--si-surface-1); color: var(--si-ink-1); font-weight: 600; }
.cell-btn.stamped { color: var(--si-ink-3); font-weight: 400; }
.cell-btn.missing { color: var(--si-danger-ink); font-weight: 600; }
.cell-btn.unclear { color: var(--si-warn-ink); font-weight: 600; }
.cell-btn.picked { border-color: var(--si-brand-line); background: var(--si-blue-tint); color: var(--si-blue-ink); font-weight: 600; box-shadow: inset 2px 0 0 var(--si-brand); }
.cell-cnt { color: var(--si-ink-3); font-weight: 400; }
.cell-btn.picked .cell-cnt { color: var(--si-blue-ink); }
.cell-empty { font: var(--si-font-caption); color: var(--si-ink-4); white-space: nowrap; }
.cell-empty.required { color: var(--si-warn-ink); font-weight: 500; }

/* 当前槽位页明细卡片 */
.slot-card { background: var(--si-surface-1); border: 1px solid var(--si-hair); border-radius: var(--si-radius-control); padding: 10px 12px; display: flex; flex-direction: column; gap: 8px; box-shadow: var(--si-shadow-1); }
.slot-card-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
.slot-card-title { display: flex; align-items: baseline; gap: 8px; min-width: 0; }
.slot-card-title b { font: var(--si-font-label-sm); color: var(--si-ink-1); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.slot-card-title span { font: var(--si-font-badge); color: var(--si-ink-3); flex: none; }
.batch-btn { padding: 3px 8px; border: 1px solid var(--si-brand-line); border-radius: var(--si-radius-sm); background: var(--si-blue-tint); color: var(--si-blue-ink); font: var(--si-font-badge); font-weight: 600; cursor: pointer; }
.batch-btn:hover:not(:disabled) { border-color: var(--si-brand); }
.batch-btn:disabled { opacity: .6; cursor: default; }

.page-chips { display: flex; flex-wrap: wrap; gap: 6px; }
.page-chip { display: inline-flex; align-items: center; gap: 5px; padding: 4px 9px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-sm); background: var(--si-surface-1); color: var(--si-ink-2); font: var(--si-font-caption); cursor: pointer; }
.page-chip:hover { background: var(--si-hover-bg); }
.page-chip small { font: var(--si-font-badge); color: var(--si-ink-3); }
.page-chip.todo { border-color: var(--si-hair-strong); color: var(--si-ink-1); font-weight: 600; }
.page-chip.todo small { color: var(--si-ink-2); }
.page-chip.stamped { background: var(--si-card-2); color: var(--si-ink-3); }
.page-chip.missing { border-color: var(--si-danger-line); color: var(--si-danger-ink); font-weight: 600; }
.page-chip.missing small { color: var(--si-danger-ink); }
.page-chip.unclear { border-color: var(--si-warn-line); color: var(--si-warn-ink); font-weight: 600; }
.page-chip.unclear small { color: var(--si-warn-ink); }
.page-chip.on { border-color: var(--si-brand); background: var(--si-blue-tint); color: var(--si-blue-ink); font-weight: 600; }
.page-chip.on small { color: var(--si-blue-ink); }

/* 右侧预览舞台 */
.sign-right { min-width: 0; min-height: 0; display: flex; flex-direction: column; padding: 12px 18px; gap: 10px; background: var(--si-surface-1); }
.stage-head { flex: none; display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.stage-title { min-width: 0; }
.stage-title-main { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 10px; }
.stage-title h3 { margin: 0; font: var(--si-font-h3); color: var(--si-ink-1); }
.stage-title p { margin: 2px 0 0; font: var(--si-font-caption); color: var(--si-ink-3); }
.state-tag { padding: 1px 7px; border-radius: var(--si-radius-sm); font: var(--si-font-badge); font-weight: 600; }
.state-tag.todo { background: var(--si-surface-2); color: var(--si-ink-2); }
.state-tag.stamped { background: var(--si-blue-tint); color: var(--si-blue-ink); }
.state-tag.missing { background: var(--si-danger-soft); color: var(--si-danger-ink); }
.state-tag.unclear { background: var(--si-warn-soft); color: var(--si-warn-ink); }
.stage-head-acts { display: flex; align-items: center; gap: 6px; flex: none; }
.stage-act { display: inline-flex; align-items: center; padding: 4px 9px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-sm); background: var(--si-surface-1); color: var(--si-ink-2); font: var(--si-font-caption); cursor: pointer; }
.stage-act:hover { background: var(--si-surface-2); color: var(--si-ink-1); }
.stage-act[aria-pressed="true"], .stage-act.primary { border-color: var(--si-brand-line); background: var(--si-blue-tint); color: var(--si-blue-ink); font-weight: 600; }

.stage-box { flex: 1; min-height: 260px; background: var(--si-sunken); border-radius: var(--si-radius-control); display: flex; align-items: center; justify-content: center; overflow: hidden; padding: 14px; }
.paper-stage { width: 100%; height: 100%; display: flex; align-items: center; justify-content: center; overflow: hidden; cursor: zoom-in; }
.paper-stage.cropped { cursor: zoom-out; }
.paper-stage img { max-width: 100%; max-height: 100%; object-fit: contain; background: var(--si-paper); border-radius: var(--si-radius-sm); box-shadow: var(--si-paper-shadow); transition: transform var(--si-d2) var(--si-ease-out); }
.stage-empty { margin: 0; font: var(--si-font-meta); color: var(--si-ink-3); }

.stage-bar { flex: none; display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px 14px; font: var(--si-font-meta); }
.file-sub { color: var(--si-ink-3); font: var(--si-font-caption); max-width: 360px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.stepper { display: inline-flex; align-items: center; gap: 6px; font: var(--si-font-caption); color: var(--si-ink-2); }
.stepper button { padding: 2px 7px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-sm); background: var(--si-surface-1); color: var(--si-ink-2); cursor: pointer; font: inherit; }
.stepper button:disabled { color: var(--si-ink-4); cursor: default; }
.link { border: 0; padding: 0; background: none; color: var(--si-blue-ink); font: var(--si-font-meta); font-weight: 500; cursor: pointer; }
.link:hover { text-decoration: underline; }

.sign-foot { flex: none; display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 18px; border-top: 1px solid var(--si-hair); background: var(--si-surface-1); }
.mark-group { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.mark-btn { display: inline-flex; align-items: center; min-height: 34px; padding: 0 14px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-control); background: var(--si-surface-1); color: var(--si-ink-2); font: var(--si-font-label-sm); cursor: pointer; }
.mark-btn:hover:not(:disabled) { background: var(--si-surface-2); }
.mark-btn.stamped.on { background: var(--si-blue-tint); border-color: var(--si-brand); color: var(--si-blue-ink); font-weight: 600; }
.mark-btn.missing.on { background: var(--si-danger-soft); border-color: var(--si-danger); color: var(--si-danger-ink); font-weight: 600; }
.mark-btn.unclear.on { background: var(--si-warn-soft); border-color: var(--si-warn); color: var(--si-warn-ink); font-weight: 600; }
.next-btn { display: inline-flex; align-items: center; min-height: 34px; padding: 0 16px; border: 1px solid var(--si-brand); border-radius: var(--si-radius-control); background: var(--si-brand); color: var(--si-white); font: var(--si-font-label-sm); font-weight: 600; cursor: pointer; box-shadow: var(--si-btn-shadow); }
.next-btn:hover { background: var(--si-blue-press); }
kbd { margin-inline-start: 6px; padding: 0 4px; border: 1px solid var(--si-hair); border-radius: 4px; font: var(--si-font-badge); color: var(--si-ink-3); background: var(--si-surface-1); }
.next-btn kbd { background: color-mix(in srgb, var(--si-white) 18%, transparent); border-color: color-mix(in srgb, var(--si-white) 35%, transparent); color: var(--si-white); }
.empty-wall { margin: 24px; font: var(--si-font-meta); color: var(--si-ink-3); }
button:focus-visible { outline: 2px solid var(--si-focus); outline-offset: -2px; }

@media (max-width: 960px) {
  .sign-split { grid-template-columns: minmax(0, 1fr); }
  .sign-left { border-right: 0; border-bottom: 1px solid var(--si-hair); max-height: 320px; }
}
</style>
