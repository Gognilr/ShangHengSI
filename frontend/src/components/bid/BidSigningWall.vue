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
const slots = computed(() => buildSignSlots(ctx.data.value?.requirements ?? [], all.value))
const displayed = computed(() => slots.value.filter(s => (!hideConditional.value || !s.conditional)
  && (!pendingOnly.value || s.signing.some(p => p.mark == null) || (s.tender && !s.conditional && bidders.value.some(b => !s.signing.some(p => p.bidder_id === b.id))))))
const flat = computed(() => bidders.value.flatMap(b => all.value.filter(p => p.bidder_id === b.id
  && displayed.value.some(r => r.signing.some(s => key(s) === key(p))) && (!pendingOnly.value || p.mark == null))))
const active = computed(() => flat.value.find(s => key(s) === activeKey.value))
const activeSlot = computed(() => slots.value.find(r => r.signing.some(p => key(p) === activeKey.value)))
const activeBidder = computed(() => props.project.bidders.find(b => b.id === active.value?.bidder_id))
const cellKey = (slot: string, id: string) => JSON.stringify([slot, id])

const activeCellInfo = computed(() => {
  if (!active.value || !activeSlot.value) return null
  return fullCell(activeSlot.value, active.value.bidder_id)
})

const canBatchActive = computed(() => {
  if (!active.value || !activeSlot.value) return false
  return activeSlot.value.signing.some(p => p.bidder_id === active.value!.bidder_id && p.mark === null && canPreview(p))
})

function fullCell(slot: typeof displayed.value[number], bid: string) {
  const id = cellKey(slot.id, bid)
  const pages = slot.signing.filter(s => s.bidder_id === bid && (!pendingOnly.value || s.mark == null))
  const ordered = noRedFirst.value ? [...pages].sort((a, b) => Number(!!red.value[key(a)]) - Number(!!red.value[key(b)])) : pages
  const n = Math.min(positions.value[id] ?? 0, Math.max(0, ordered.length - 1))
  return { id, pages: ordered, n, page: ordered[n] }
}

function cellLabel(s: BidSigning) {
  const p = s.page ? ` P${s.page}` : ''
  if (s.mark === 'stamped') return `已标${p}`
  if (s.mark === 'missing') return `缺章${p}`
  if (s.mark === 'unclear') return `看不清${p}`
  return `待标${p}`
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

watch(flat, list => { if (!active.value) void select(list[0]) }, { immediate: true })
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

const markOpts: { value: BidSignMark; label: string; keyHint: string }[] = [
  { value: 'stamped', label: '已盖章', keyHint: '1' },
  { value: 'missing', label: '缺章', keyHint: '2' },
  { value: 'unclear', label: '看不清', keyHint: '3' },
]
</script>

<template>
  <section ref="root" class="wall si-card" aria-label="签章与证照快审">
    <header class="sign-head">
      <div class="head-eyebrow">签章快审 / {{ bidder ? (ctx.shorts.value[bidder] || '本家') : '全项目' }}</div>
      <h3 v-if="active">
        {{ activeBidder ? `${activeBidder.code.replace(/[（）()]/g, '')} ${activeBidder.short || activeBidder.name}` : '' }}
        · {{ active.title }}<template v-if="active.page"> 第 {{ active.page }} 页</template>
      </h3>
      <h3 v-else>签章快审</h3>
      <p>待人工标注 · 红色仅辅助定位，不代表已盖章</p>
    </header>

    <p v-if="status" class="status-bar" role="status">
      {{ status }}
      <button v-if="undo?.keys.length" type="button" class="link" :disabled="busy" @click="undoBatch">撤销批量盖章</button>
    </p>

    <div v-if="displayed.length" class="sign-split">
      <!-- 左侧：极简格式页索引矩阵 -->
      <aside class="sign-left" aria-label="格式页索引矩阵">
        <div class="idx-scroll">
          <table class="idx-table">
            <thead>
              <tr>
                <th scope="col">格式页索引</th>
                <th v-for="b in bidders" :key="b.id" scope="col" :title="b.name">
                  {{ b.code.replace(/[（）()]/g, '') }} {{ b.short || b.name }}
                </th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in displayed" :key="row.id">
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
                      :class="[c.page.mark || 'todo', { picked: activeKey === key(c.page) }]"
                      :aria-pressed="activeKey === key(c.page)"
                      @click="select(c.page)"
                    >{{ cellLabel(c.page) }}<template v-if="c.pages.length > 1"> ({{ c.pages.length }})</template></button>
                    <span v-else class="cell-empty" :class="{ required: row.tender && !row.conditional && !row.signing.some(p => p.bidder_id === b.id) }">
                      {{ row.conditional ? '按需提供' : row.signing.some(p => p.bidder_id === b.id) ? '已标注' : '未定位' }}
                    </span>
                  </template>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div class="left-tools">
          <div class="filter-links">
            <button type="button" class="toggle-link" :aria-pressed="pendingOnly" @click="pendingOnly = !pendingOnly">仅看待标</button>
            <button type="button" class="toggle-link" :aria-pressed="hideConditional" @click="hideConditional = !hideConditional">隐藏条件性模板页</button>
            <label class="red-opt"><input v-model="noRedFirst" type="checkbox">无红章提示排前</label>
          </div>
          <details class="batch-fold">
            <summary><span>当前公司与槽位的批量标注</span><span class="sub">仅对已核红章提示页</span></summary>
            <div class="batch-inner">
              <button
                v-if="active && canBatchActive"
                type="button"
                class="batch-btn"
                :disabled="busy"
                @click="markAll(active.bidder_id)"
              >将「{{ activeSlot?.title }}」有红色提示的待标页批量标为已盖章</button>
              <p v-else class="quiet">当前槽位没有可批量标注的待标页。</p>
            </div>
          </details>
        </div>
      </aside>

      <!-- 右侧：当前页大图预览舞台 -->
      <div class="sign-right" aria-label="当前签章页预览">
        <template v-if="active">
          <div class="stage-box">
            <p v-if="!canPreview(active)" class="stage-empty">该格式无可预览页图，请直接核对原始文件。</p>
            <p v-else-if="imgFailed" class="stage-empty">本页暂时无法显示页图，请核对原件。</p>
            <div v-else class="paper-stage" :class="{ cropped }" @click="cropped = !cropped">
              <img
                :key="key(active)"
                :src="url(active, 1100)"
                :alt="`${active.file} 第 ${active.page} 页`"
                :style="cropped && red[key(active)] ? { 'transform-origin': red[key(active)]!.x + '% ' + red[key(active)]!.y + '%', transform: 'scale(1.85)' } : undefined"
                @load="e => readImage(e.target as HTMLImageElement, active!)"
                @error="e => imageFailed(e, active!)"
              >
            </div>
          </div>
          <div class="stage-bar">
            <div class="stage-left">
              <button v-if="canPreview(active)" type="button" class="link" @click="show(active)">
                打开原件<template v-if="active.page"> · 第 {{ active.page }} 页</template> ↗
              </button>
              <span class="file-sub" :title="active.file">{{ active.file }}</span>
              <span v-if="activeCellInfo && activeCellInfo.pages.length > 1" class="stepper">
                <button type="button" :disabled="activeCellInfo.n === 0" @click="step(activeCellInfo, -1)">‹ 上一页</button>
                <span class="num">{{ activeCellInfo.n + 1 }} / {{ activeCellInfo.pages.length }}</span>
                <button type="button" :disabled="activeCellInfo.n + 1 >= activeCellInfo.pages.length" @click="step(activeCellInfo, 1)">下一页 ›</button>
              </span>
            </div>
            <button v-if="canPreview(active)" type="button" class="zoom-link" :aria-pressed="cropped" @click="cropped = !cropped">
              {{ cropped ? '还原全页' : '放大落款' }} <kbd>L</kbd>
            </button>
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
.sign-head { flex: none; padding: 14px 22px 12px; border-bottom: 1px solid var(--si-hair-faint); }
.head-eyebrow { font: var(--si-font-caption); color: var(--si-ink-3); }
.sign-head h3 { margin: 2px 0 3px; font: var(--si-font-h2); color: var(--si-ink-1); }
.sign-head p { margin: 0; font: var(--si-font-meta); color: var(--si-ink-3); }
.status-bar { flex: none; margin: 0; padding: 7px 22px; background: var(--si-blue-tint); color: var(--si-blue-ink); font: var(--si-font-meta); display: flex; align-items: center; gap: 10px; }

.sign-split { flex: 1; min-height: 0; display: grid; grid-template-columns: minmax(320px, 38%) minmax(0, 1fr); }
.sign-left { min-width: 0; min-height: 0; display: flex; flex-direction: column; border-right: 1px solid var(--si-hair); padding: 12px 16px; gap: 12px; }
.idx-scroll { flex: 1; min-height: 0; overflow: auto; }
.idx-table { width: 100%; border-collapse: collapse; font: var(--si-font-meta); }
.idx-table thead th { position: sticky; top: 0; z-index: 1; padding: 7px 6px; text-align: left; background: var(--si-surface-1); border-bottom: 1px solid var(--si-hair); font: var(--si-font-caption); font-weight: 600; color: var(--si-ink-3); white-space: nowrap; }
.idx-table tbody th, .idx-table tbody td { padding: 9px 6px; border-bottom: 1px solid var(--si-hair-faint); text-align: left; vertical-align: middle; }
.idx-table tbody th { font-weight: 500; color: var(--si-ink-1); }
.idx-table tbody th small { display: block; font: var(--si-font-badge); color: var(--si-ink-4); font-weight: 400; }

.cell-btn { display: inline-flex; align-items: center; padding: 3px 8px; border: 0; border-radius: var(--si-radius-sm); background: transparent; color: var(--si-ink-1); font: var(--si-font-caption); font-variant-numeric: tabular-nums; cursor: pointer; white-space: nowrap; }
.cell-btn:hover { background: var(--si-hover-bg); }
.cell-btn.todo { font-weight: 500; color: var(--si-ink-1); }
.cell-btn.stamped { color: var(--si-ink-3); }
.cell-btn.missing { background: var(--si-danger-soft); color: var(--si-danger-ink); font-weight: 600; }
.cell-btn.unclear { background: var(--si-warn-soft); color: var(--si-warn-ink); font-weight: 600; }
.cell-btn.picked { background: var(--si-blue-tint); color: var(--si-blue-ink); font-weight: 600; box-shadow: inset 2px 0 0 var(--si-brand); }
.cell-empty { font: var(--si-font-caption); color: var(--si-ink-4); white-space: nowrap; }
.cell-empty.required { color: var(--si-warn-ink); font-weight: 500; }

.left-tools { flex: none; display: flex; flex-direction: column; gap: 8px; padding-top: 8px; border-top: 1px solid var(--si-hair-faint); }
.filter-links { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 12px; font: var(--si-font-meta); }
.toggle-link { border: 0; padding: 2px 0; background: none; color: var(--si-ink-2); font: inherit; cursor: pointer; }
.toggle-link[aria-pressed="true"] { color: var(--si-blue-ink); font-weight: 600; text-decoration: underline; }
.red-opt { display: inline-flex; align-items: center; gap: 4px; color: var(--si-ink-3); font: var(--si-font-caption); cursor: pointer; }
.batch-fold { border-top: 1px solid var(--si-hair-faint); padding-top: 8px; }
.batch-fold summary { display: flex; align-items: center; justify-content: space-between; gap: 8px; cursor: pointer; font: var(--si-font-meta); color: var(--si-blue-ink); list-style: none; }
.batch-fold summary::before { content: "›"; margin-inline-end: 5px; font-weight: 600; }
.batch-fold[open] summary::before { content: "⌄"; }
.batch-fold summary > span:first-child { margin-inline-end: auto; }
.batch-fold .sub { font: var(--si-font-caption); color: var(--si-ink-4); }
.batch-inner { padding-top: 8px; }
.batch-btn { padding: 5px 10px; border: 1px solid var(--si-brand-line); border-radius: var(--si-radius-sm); background: var(--si-blue-tint); color: var(--si-blue-ink); font: var(--si-font-caption); font-weight: 600; cursor: pointer; }
.quiet { margin: 0; font: var(--si-font-caption); color: var(--si-ink-3); }

.sign-right { min-width: 0; min-height: 0; display: flex; flex-direction: column; padding: 14px 22px 12px; gap: 10px; }
.stage-box { flex: 1; min-height: 260px; background: var(--si-sunken); border-radius: var(--si-radius-control); display: flex; align-items: center; justify-content: center; overflow: hidden; padding: 14px; }
.paper-stage { width: 100%; height: 100%; display: flex; align-items: center; justify-content: center; overflow: hidden; cursor: zoom-in; }
.paper-stage.cropped { cursor: zoom-out; }
.paper-stage img { max-width: 100%; max-height: 100%; object-fit: contain; background: var(--si-paper); border-radius: var(--si-radius-sm); box-shadow: var(--si-paper-shadow); transition: transform var(--si-d2) var(--si-ease-out); }
.stage-empty { margin: 0; font: var(--si-font-meta); color: var(--si-ink-3); }

.stage-bar { flex: none; display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px 14px; font: var(--si-font-meta); }
.stage-left { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 12px; min-width: 0; }
.file-sub { color: var(--si-ink-4); font: var(--si-font-caption); max-width: 260px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.stepper { display: inline-flex; align-items: center; gap: 6px; font: var(--si-font-caption); color: var(--si-ink-2); }
.stepper button { padding: 2px 7px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-sm); background: var(--si-surface-1); color: var(--si-ink-2); cursor: pointer; font: inherit; }
.stepper button:disabled { color: var(--si-ink-4); cursor: default; }
.link, .zoom-link { border: 0; padding: 0; background: none; color: var(--si-blue-ink); font: var(--si-font-meta); font-weight: 500; cursor: pointer; }
.zoom-link { color: var(--si-ink-2); }
.zoom-link[aria-pressed="true"] { color: var(--si-blue-ink); font-weight: 600; }
.link:hover, .zoom-link:hover { text-decoration: underline; }

.sign-foot { flex: none; display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 22px; border-top: 1px solid var(--si-hair); background: var(--si-surface-1); }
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
  .sign-left { border-right: 0; border-bottom: 1px solid var(--si-hair); max-height: 280px; }
}
</style>
