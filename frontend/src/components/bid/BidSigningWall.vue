<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessageBox } from 'element-plus'
import { bidApi, type BidProject, type BidSigning, type BidSignMark } from '@/api/bid'
import BidSigningMark from './BidSigningMark.vue'
import { bidResultsKey } from './results'
import { workdeskKey } from './workdeskKeys'

const props = defineProps<{ project: BidProject; bidder: string }>()
const ctx = inject(bidResultsKey)!
const pendingOnly = ref(false), cropped = ref(false), advance = ref(true), activeKey = ref(''), busy = ref(false), root = ref<HTMLElement>()
const status = ref('')
const all = computed(() => ctx.data.value?.signing ?? [])
const key = (s: BidSigning) => JSON.stringify([s.file_id, s.page, s.loc])
const order = computed(() => props.project.bidders.filter(b => !props.bidder || props.bidder === b.id))
const groups = computed(() => order.value.map(b => {
  const list = all.value.filter(s => s.bidder_id === b.id)
  return { b, list, pending: list.filter(s => s.mark == null), show: list.filter(s => !pendingOnly.value || s.mark == null) }
}).filter(g => g.show.length))
const flat = computed(() => groups.value.flatMap(g => g.show))
const active = computed(() => flat.value.find(s => key(s) === activeKey.value))
watch(flat, list => { if (!active.value) activeKey.value = list[0] ? key(list[0]) : '' }, { immediate: true })
function canPreview(s: BidSigning) { return s.renderable && Boolean(s.page) && !!ctx.renderable.value[s.file_id] }
function show(s: BidSigning) { if (canPreview(s)) ctx.openPage(s.file_id, s.page!, s.loc) }
async function select(s?: BidSigning, reveal = false) {
  if (!s) return
  activeKey.value = key(s)
  if (reveal) {
    await nextTick()
    const card = root.value?.querySelector<HTMLElement>('.picked')
    card?.scrollIntoView({ block: 'nearest' })
    card?.focus({ preventScroll:true })
  }
}
async function mark(s: BidSigning, next: BidSignMark) {
  if (busy.value) return
  const desired = s.mark === next ? null : next
  const index = flat.value.indexOf(s)
  busy.value = true
  try {
    await ctx.markSigning([s], desired)
    const saved = all.value.find(n => key(n) === key(s))?.mark === next
    if (saved && desired && advance.value) {
      const todo = flat.value.filter(n => n.mark == null)
      const later = flat.value.slice(s.mark != null && pendingOnly.value ? index : index+1).find(n => n.mark == null)
      await select(later ?? todo[0], true)
    }
  } finally { busy.value = false }
}
async function markAll(id: string, name: string) {
  if (busy.value) return
  const pending = () => all.value.filter(s => s.bidder_id === id && s.mark == null)
  const before = pending()
  if (!before.length || before.length > 500) return
  const task = ctx.projectId, expected = before.map(key).join('\n')
  busy.value = true
  status.value = ''
  try {
    await ElMessageBox.confirm(
      `你已逐页核对「${name}」当前 ${before.length} 张待标页，确认每一张均有盖章？此操作只记录人工核对，不替代开标判断。`,
      '确认本家签章标注',
      { confirmButtonText: '已逐页核对并标注', cancelButtonText: '取消', closeOnClickModal: false, type: 'warning' },
    )
    const current = pending()
    if (ctx.projectId !== task || current.map(key).join('\n') !== expected) {
      status.value = '待标页已有变化，请重新逐页核对。'
      return
    }
    await ctx.markSigning(current, 'stamped')
  } catch { /* 未确认，不提交。 */ }
  finally { busy.value = false }
}
function keys(e: KeyboardEvent) {
  if (!workdeskKey(e) || !root.value?.getClientRects().length || busy.value) return
  const k = e.key.toLowerCase()
  const index = flat.value.findIndex(s => key(s) === activeKey.value)
  const delta = ['arrowleft','k'].includes(k) ? -1 : ['arrowright','j'].includes(k) ? 1 : 0
  if (delta) {
    if (!flat.value.length) return
    e.preventDefault()
    const next = index + delta
    void select(flat.value[Math.max(0,Math.min(flat.value.length - 1,next))],true)
    return
  }
  if (k === 'l') { if (!e.repeat) cropped.value = !cropped.value; return }
  if (!active.value || e.repeat) return
  const marks: Record<string, BidSignMark> = {1:'stamped',2:'missing',3:'unclear'}
  if (k in marks) { e.preventDefault(); void mark(active.value, marks[k]!); return }
  if (k === ' ' && !(e.target instanceof Element && e.target.closest('button,a'))) {
    if (canPreview(active.value)) { e.preventDefault(); show(active.value) }
  }
}
onMounted(() => window.addEventListener('keydown', keys))
onBeforeUnmount(() => window.removeEventListener('keydown', keys))
</script>

<template>
  <section ref="root" class="wall" aria-label="签章与证照快审">
    <header class="tools">
      <h3>签章与证照快审</h3>
      <div class="action">
        <el-button size="small" :aria-pressed="pendingOnly" @click="pendingOnly = !pendingOnly">{{ pendingOnly ? '显示全部页' : '仅看待标' }}</el-button>
        <el-button size="small" :aria-pressed="cropped" @click="cropped = !cropped">{{ cropped ? '看整页' : '只看落款区（L）' }}</el-button>
        <label><input v-model="advance" type="checkbox">标完跳到下一张待标页</label>
      </div>
    </header>
    <p class="hint">标注只依据人工核对原件。← / → 切页，1 已盖章，2 缺章，3 看不清，空格看原件大图。</p>
    <p v-if="status" class="hint" role="status">{{ status }}</p>
    <section v-for="{ b, list, pending, show: visible } in groups" :key="b.id" class="group">
      <header class="group-head">
        <h4 :title="b.name">{{ b.code }} {{ b.short || b.name }} <small>待标 {{ pending.length }} / 共 {{ list.length }} 页</small></h4>
        <el-button v-if="pending.length && pending.length <= 500" size="small" :disabled="busy" @click="markAll(b.id, b.name)">本家待标全部标已盖章</el-button>
        <span v-else-if="pending.length > 500" class="hint">超过 500 页，请逐页标注。</span>
      </header>
      <div class="tiles">
        <article tabindex="-1" v-for="s in visible" :key="key(s)" :class="{ picked: activeKey === key(s), cropped, missing: s.mark === 'missing' }" @focusin="select(s)">
          <button v-if="canPreview(s)" type="button" class="preview" :aria-label="`看大图：${s.file} 第 ${s.page} 页`" @click="select(s); show(s)">
            <img :src="bidApi.pageUrl(ctx.projectId, s.file_id, s.page!, 520)" :alt="`${s.file} 第 ${s.page} 页`" loading="lazy" @error="(event: Event) => { (event.target as HTMLImageElement).hidden = true }">
            <span class="preview-fallback">无法显示页图时请查阅原件</span>
          </button>
          <button v-else type="button" class="preview no-preview" :aria-pressed="activeKey === key(s)" @click="select(s)">
            <b>需查阅原件</b><span>此格式或记录无可预览页图。</span>
          </button>
          <div class="caption"><b>{{ s.title }}</b><small>{{ s.file }}<template v-if="s.page"> · 第 {{ s.page }} 页</template></small>
            <BidSigningMark :entry="s" :disabled="busy" managed @request="mark(s,$event)" />
          </div>
        </article>
      </div>
    </section>
    <p v-if="!groups.length" class="hint">{{ pendingOnly ? '当前范围没有待标页。' : '当前范围没有已定位的签章页，请结合原件核对。' }}</p>
  </section>
</template>

<style scoped>
.wall { min-width: 0; border: 1px solid var(--si-hair); border-radius: var(--si-radius-card); padding: 12px; background: var(--si-surface-1); }
.tools,.group-head,.action { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px 10px; }
.tools h3,.group h4 { margin: 0; font: var(--si-font-h3); }
.hint,.caption small,.group small,.preview-fallback,.no-preview span,.action label { color: var(--si-ink-3); font: var(--si-font-meta); }
.action :deep(.el-button) { margin: 0; }
.group { margin-top: 10px; padding-top: 10px; border-top: 1px solid var(--si-hair); }
.tiles { display: grid; grid-template-columns: repeat(auto-fill,minmax(min(100%,176px),1fr)); gap: 8px; margin-top: 8px; }
.tiles article { min-width: 0; border: 1px solid var(--si-hair); border-radius: var(--si-radius-control); overflow: hidden; }
.tiles article.picked { border-color: var(--si-brand); box-shadow: 0 0 0 1px var(--si-brand); }
.tiles article.missing { border-color: var(--si-danger); }
.preview { position: relative; width: 100%; height: 140px; padding: 0; border: 0; border-bottom: 1px solid var(--si-hair-faint); background: var(--si-surface-2); overflow: hidden; color: var(--si-ink-2); cursor: zoom-in; }
.preview img { position: relative; display: block; width: 100%; height: 100%; object-fit: contain; object-position: center 88%; background: var(--si-surface-2); z-index: 1; }
.preview img[hidden] { display: none; }
.preview-fallback { position: absolute; inset: auto 0 10px; }
.cropped .preview img { transform: scale(1.85); transform-origin: 50% 88%; }
.preview.no-preview { height:auto; min-height:80px; padding:8px; display:grid; place-content:center; cursor:pointer; }
.caption { display: grid; gap: 4px; padding: 8px; overflow-wrap: anywhere; }
.caption b { font: var(--si-font-label); }
</style>
