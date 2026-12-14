<script setup lang="ts">
import { computed, nextTick, reactive, ref, shallowRef, watch } from 'vue'
import { ArrowDown, ArrowUp, ChevronLeft, ChevronRight, Download, Grid2x2, Minus, Plus, Printer,
  RotateCw, ScanSearch, SlidersHorizontal, Trash2, Undo2 } from '@lucide/vue'
import type { InvoiceRow } from '@/api/invoice'
import SiNotice from '@/components/ui/SiNotice.vue'
import InvoicePrintPreview from './InvoicePrintPreview.vue'
import type { InvoiceFace } from './faces'
import { faceKey } from './selection'
import { defaultVoucherLayout, formatPaperSize, fullSheetLayout, groupInvoicePages, groupSettings,
  invoicePreviewPages, label, outputs, paperOptions, suggestedPaper,
  type Output, type Paper, type PaperGroup, type PreviewPage, type PreviewPaper, type Ticket } from './paperGroups'
import type { InvoicePrint } from './useInvoicePrint'

const props = defineProps<{
  engine: InvoicePrint
  selected: readonly InvoiceFace[]
  names: ReadonlyMap<string, string>
  sources: ReadonlyMap<string, File>
  rows: readonly InvoiceRow[]
  visible: boolean
}>()
const locked = defineModel<boolean>('locked', { required: true })
const emit = defineEmits<{ select: [face: InvoiceFace, selected: boolean]; remove: [face: InvoiceFace] }>()
const busy = ref('')
const error = ref('')
const notice = ref('')
const frozen = shallowRef<PaperGroup>()
const disabled = computed(() => !!busy.value || !!frozen.value)
watch(disabled, value => { locked.value = value }, { flush: 'sync' })

// 仅编辑本次打印队列的副本，不改原件和清单。批次清空时随组件释放。
const tickets = ref<Ticket[]>([])
watch(props.engine.faces, faces => { tickets.value = faces.map(f => ({ ...f, copies: 1 })) }, { immediate: true })
const overrides = reactive(new Map<string, Paper>())
const paperOf = (face: Ticket) => overrides.get(faceKey(face)) ?? suggestedPaper(face) ?? 'pending'
const tabs: PreviewPaper[] = [...paperOptions, 'pending']
const tab = ref<PreviewPaper | 'all'>('all')
const counts = computed(() => {
  const result = { a4: 0, landscape: 0, voucher: 0, pending: 0, all: tickets.value.length }
  for (const f of tickets.value) result[paperOf(f)]++
  return result
})
watch(counts, value => { if (!value[tab.value] && !frozen.value) tab.value = 'all' })
const scope = computed(() => tickets.value.filter(f => tab.value === 'all' || tab.value === paperOf(f)))
const selected = computed(() => new Set(props.selected.map(faceKey)))
const checked = computed(() => scope.value.filter(f => selected.value.has(faceKey(f))))
const config = reactive({ a4: groupSettings('a4'), voucher: groupSettings('voucher'), landscape: groupSettings('landscape') })
const settings = computed(() => tab.value === 'all' || tab.value === 'pending' ? undefined : config[tab.value])
const layout = computed(() => settings.value?.layout)
const groups = computed(() => groupInvoicePages(checked.value, paperOf, config))
const group = computed(() => frozen.value ?? groups.value.find(g => g.paper === tab.value))
const pages = computed(() => invoicePreviewPages(scope.value, frozen.value ? [frozen.value] : groups.value, paperOf))
const index = ref(0)
const active = ref('')
const page = computed(() => pages.value[index.value])
const grid = ref(false)
const zoom = ref(100)
const more = ref(false)
const stage = ref<HTMLElement>()
const list = ref<HTMLElement>()
const batchCopies = ref(1)
const duplicates = ref(new Set<string>())
const removePrompt = ref<Ticket[]>([])
const edges = { top: '上', right: '右', bottom: '下', left: '左' } as const
const presets = [[1,1], [2,1], [1,2], [2,2], [3,2], [3,3]]
const caption = (f: Ticket) => `${props.names.get(f.sourceId) ?? '票面'} · 第 ${f.page} 页`
function pageLabel(p: PreviewPage) {
  if (!p.sheet) return label(p.paper) + (p.paper === 'pending' ? ' · 原页' : ' · 未排版')
  const { paperWidthMm, paperHeightMm } = p.sheet.layout
  const output = config[p.paper as Paper].output
  return (output === 'custom' ? '自定义' : outputs[output].label) + ' · ' + formatPaperSize(paperWidthMm, paperHeightMm)
}

function go(i: number, key?: string) {
  index.value = Math.max(0, Math.min(i, pages.value.length - 1))
  const faces = page.value?.faces ?? []
  active.value = key && faces.some(f => faceKey(f) === key) ? key : faces.length ? faceKey(faces[0]) : ''
}
watch(pages, () => go(index.value, active.value))
watch(tab, () => {
  go(0)
  more.value = false
  duplicates.value.clear()
  error.value = notice.value = ''
  if (stage.value) stage.value.scrollTop = 0
})
function locate(f: Ticket) {
  go(pages.value.findIndex(p => p.faces.some(item => faceKey(item) === faceKey(f))), faceKey(f))
  if (grid.value) stage.value?.querySelectorAll('article')[index.value]?.scrollIntoView({ block: 'nearest' })
}
function assign(faces: Ticket[], output: string) {
  for (const f of faces) {
    if (output === 'auto') overrides.delete(faceKey(f))
    else overrides.set(faceKey(f), output as Paper)
  }
  duplicates.value.clear()
  notice.value = ''
}
function move(f: Ticket, direction: number) {
  const other = scope.value.filter(t => paperOf(t) === paperOf(f))
  const peer = other[other.indexOf(f) + direction]
  if (!peer) return
  duplicates.value.clear()
  notice.value = ''
  const i = tickets.value.indexOf(f), j = tickets.value.indexOf(peer)
  tickets.value[i] = peer
  tickets.value[j] = f
  locate(f)
}
function remove() {
  const items = new Set(removePrompt.value.map(faceKey))
  tickets.value = tickets.value.filter(f => !items.has(faceKey(f)))
  removePrompt.value.forEach(f => emit('remove', f))
  removePrompt.value = []
  duplicates.value.clear()
  notice.value = ''
}
function outputPaper(output: Output) {
  const s = settings.value!
  s.output = output
  if (output === 'custom') return
  const { width, height } = outputs[output]
  const base = output === 'voucher' ? defaultVoucherLayout() : fullSheetLayout(width, height)
  Object.assign(s.layout, { paperWidthMm: width, paperHeightMm: height, margins: base.margins })
}
function preset(rows: number, columns: number) {
  if (!layout.value) return
  Object.assign(layout.value, { rows, columns, fit: rows * columns === 1 ? 'shrink' : 'contain' })
  go(0)
}
const slot = computed(() => page.value?.sheet && tickets.value.find(f => faceKey(f) === active.value))
function adjust(key: string, dx: number, dy: number) {
  const f = slot.value
  if (!f || disabled.value || faceKey(f) !== key || (!dx && !dy)) return
  f.offsetXMm = +((f.offsetXMm ?? 0) + dx).toFixed(1)
  f.offsetYMm = +((f.offsetYMm ?? 0) + dy).toFixed(1)
}
function scale(step: number) {
  const f = slot.value
  if (f) f.scale = Math.min(3, Math.max(.1, +((f.scale ?? 1) + step).toFixed(2)))
}

// 同一逻辑票的多页和多份只计一次。没有可靠来源关联时不把批次金额当作本组金额。
const rowsByFace = computed(() => {
  const map = new Map<string, Set<InvoiceRow>>()
  for (const f of tickets.value) {
    const rows = props.rows.filter(row => row.sources?.some(r =>
      r.source_id === f.sourceId && (r.page === null || r.page === f.page)))
    if (rows.length) map.set(faceKey(f), new Set(rows))
  }
  return map
})
const amount = computed(() => {
  const known = new Set<InvoiceRow>()
  let missing = 0
  for (const f of checked.value) {
    const rows = rowsByFace.value.get(faceKey(f))
    if (!rows?.size) missing++
    else {
      for (const row of rows) {
        if (row.total && /^-?\d+\.\d{2}$/.test(row.total)) known.add(row)
        else missing++
      }
    }
  }
  const cents = [...known].reduce((sum, row) => sum + BigInt(row.total!.replace('.', '')), 0n)
  const abs = cents < 0n ? -cents : cents
  const text = `${cents < 0n ? '−' : ''}¥${(abs / 100n).toLocaleString('zh-CN')}.${String(abs % 100n).padStart(2, '0')}`
  return { text: known.size ? text : '未取得金额', count: known.size, missing }
})

// 只比较本批原件，不上传。相同字节必须是同一页；同号多页不互判为重复。
async function checkDuplicates() {
  busy.value = '正在本机查重'
  error.value = notice.value = ''
  duplicates.value.clear()
  const seen = new Map<string, string>()
  const hashes = new Map<string, string>()
  const extras = new Set<string>()
  try {
    for (const f of scope.value) {
      if (!hashes.has(f.sourceId)) {
        const file = props.sources.get(f.sourceId)
        if (!file) throw new Error()
        const bytes = await crypto.subtle.digest('SHA-256', await file.arrayBuffer())
        hashes.set(f.sourceId, Array.from(new Uint8Array(bytes)).join('.'))
      }
      const keys = [`file:${hashes.get(f.sourceId)}:${f.page}`]
      const rows = rowsByFace.value.get(faceKey(f))
      if (rows?.size === 1) {
        const [row] = rows
        if (row.number) keys.push(`no:${row.code}:${row.number}:${f.page}`)
      }
      if (keys.some(key => seen.has(key) && seen.get(key) !== f.sourceId)) extras.add(faceKey(f))
      for (const key of keys) if (!seen.has(key)) seen.set(key, f.sourceId)
    }
    duplicates.value = extras
    notice.value = (extras.size ? `标记 ${extras.size} 个疑似重复票面，请核对后移除。` : '未发现重复票面。')
      + (props.rows.length ? '按同文件或同票号的相同页序比对。' : '仅比对相同文件的同一页，生成清单后可按票号核对。')
  } catch {
    error.value = '未能完成本机查重，请重新选择原件。'
  } finally { busy.value = '' }
}

async function output(print: boolean) {
  const current = group.value
  if (busy.value || !current?.sheets.length || current.error || !settings.value) return
  const retry = !!frozen.value
  busy.value = print ? '正在本机准备打印' : '正在本机生成 PDF'
  error.value = notice.value = ''
  try {
    if (print) {
      frozen.value = current
      await props.engine.print(current.sheets, current.copies)
    } else {
      await props.engine.savePdf(current.sheets, `发票排版-${label(current.paper)}.pdf`)
    }
  } catch (e) {
    if (!retry) frozen.value = undefined
    if (!(e instanceof DOMException && e.name === 'AbortError')) error.value = e instanceof Error ? e.message : '输出失败，请重试'
  } finally { busy.value = '' }
}
function finish(confirmed: boolean) {
  frozen.value = undefined
  notice.value = confirmed ? '已确认本组出纸。' : '已结束跟踪，请核对是否出纸，避免重复打印。'
}
watch(active, async () => {
  await nextTick()
  if (props.visible) list.value?.querySelector('.is-active')?.scrollIntoView({ block: 'nearest' })
})
</script>

<template>
  <div class="layout">
    <SiNotice v-for="failure in engine.errors.value" :key="failure.sourceId" type="error"
      :title="(names.get(failure.sourceId) ?? '票面') + ' · ' + failure.message" />
    <template v-if="tickets.length">
      <header class="bar">
        <nav aria-label="纸型分组">
          <button :aria-pressed="tab === 'all'" :disabled="disabled" @click="tab = 'all'">全部 {{ counts.all }}</button>
          <template v-for="key in tabs" :key="key">
            <button v-if="counts[key]" :aria-pressed="tab === key" :disabled="disabled" @click="tab = key">
              {{ label(key) }} {{ counts[key] }}
            </button>
          </template>
        </nav>
        <div v-if="frozen" class="tools">
          <span>请核对 {{ label(frozen.paper) }}组是否出纸</span>
          <el-button :disabled="!!busy" @click="finish(false)">结束跟踪</el-button>
          <el-button :disabled="!!busy" @click="output(true)">重试本组</el-button>
          <el-button type="primary" :disabled="!!busy" @click="finish(true)">确认本组出纸</el-button>
        </div>
        <div v-else-if="layout && settings" class="tools">
          <select aria-label="输出纸型" :value="settings.output" :disabled="disabled"
            @change="outputPaper(($event.target as HTMLSelectElement).value as Output)">
            <option v-for="(spec, id) in outputs" :key="id" :value="id">{{ spec.label }}</option>
            <option value="custom">自定义</option>
          </select>
          <template v-if="settings.output === 'custom'">
            <input type="number" aria-label="自定义宽度" v-model.number="layout.paperWidthMm" min="10" max="1000" :disabled="disabled" />
            × <input type="number" aria-label="自定义高度" v-model.number="layout.paperHeightMm" min="10" max="1000" :disabled="disabled" /> mm
          </template>
          <el-button size="small" :disabled="disabled || !group?.sheets.length" @click="output(false)"><Download />另存 PDF</el-button>
          <el-button type="primary" size="small" :disabled="disabled || !group?.sheets.length" @click="output(true)"><Printer />打印本组</el-button>
        </div>
        <span v-else>{{ tab === 'all' ? '切换到具体纸型组，分别打印或另存 PDF' : '请先在左侧分配纸型' }}</span>
      </header>
      <SiNotice v-if="error || group?.error" type="error" :title="error || group?.error || ''" />
      <div v-if="notice || busy" class="message" role="status">
        {{ busy || notice }}
        <button v-if="duplicates.size" :disabled="disabled" @click="scope.forEach(f => emit('select', f, duplicates.has(faceKey(f))))">仅勾选重复项</button>
        <button v-if="!busy" @click="notice = ''">关闭</button>
      </div>
      <div class="workspace">
        <section class="queue" aria-label="排版票面">
          <div class="bulk tools">
            <label><input type="checkbox" :checked="checked.length === scope.length" :indeterminate="checked.length > 0 && checked.length < scope.length"
              :disabled="disabled" @change="scope.forEach(f => emit('select', f, ($event.target as HTMLInputElement).checked))" />全选 {{ checked.length }}/{{ scope.length }}</label>
            <button :disabled="disabled" @click="checkDuplicates"><ScanSearch />查重</button>
            <button class="danger" :disabled="disabled || !checked.length" @click="removePrompt = checked"><Trash2 />删除</button>
            <input aria-label="批量份数" v-model.number="batchCopies" type="number" min="1" max="100" :disabled="disabled" />
            <button :disabled="disabled || !checked.length || !Number.isInteger(batchCopies) || batchCopies < 1 || batchCopies > 100"
              @click="checked.forEach(f => f.copies = batchCopies)">应用份数</button>
            <select aria-label="批量改纸型" :disabled="disabled || !checked.length" @change="assign(checked, ($event.target as HTMLSelectElement).value); ($event.target as HTMLSelectElement).value = ''">
              <option value="" disabled selected>批量改组</option>
              <option value="auto">自动</option>
              <option v-for="p in paperOptions" :key="p" :value="p">{{ label(p) }}</option>
            </select>
          </div>
          <div ref="list" class="face-list">
            <div v-for="(f, i) in scope" :key="faceKey(f)" class="face" :class="{ 'is-active': active === faceKey(f) }">
              <div class="name">
                <input type="checkbox" :aria-label="'勾选 ' + caption(f)" :checked="selected.has(faceKey(f))" :disabled="disabled"
                  @change="emit('select', f, ($event.target as HTMLInputElement).checked)" />
                <button :title="caption(f)" @click="locate(f)">{{ caption(f) }}</button>
              </div>
              <div class="meta">{{ formatPaperSize(+f.widthMm.toFixed(1), +f.heightMm.toFixed(1)) }} · {{ f.copies }} 份 · {{ f.rotation || 0 }}°
                <b v-if="duplicates.has(faceKey(f))">疑似重复</b>
              </div>
              <div class="actions">
                <select :aria-label="caption(f) + '的所属纸型'" :disabled="disabled" :value="overrides.get(faceKey(f)) || 'auto'"
                  @change="assign([f], ($event.target as HTMLSelectElement).value)">
                  <option value="auto">自动 · {{ label(suggestedPaper(f) ?? 'pending') }}</option>
                  <option v-for="p in paperOptions" :key="p" :value="p">{{ label(p) }}</option>
                </select>
                <button aria-label="上移" title="同组上移" :disabled="disabled || !scope.slice(0,i).some(t => paperOf(t) === paperOf(f))" @click="move(f,-1)"><ArrowUp /></button>
                <button aria-label="下移" title="同组下移" :disabled="disabled || !scope.slice(i+1).some(t => paperOf(t) === paperOf(f))" @click="move(f,1)"><ArrowDown /></button>
                <button aria-label="旋转 90°" title="旋转 90°" :disabled="disabled" @click="f.rotation = (((f.rotation || 0) + 90) % 360) as Ticket['rotation']"><RotateCw /></button>
                <button aria-label="删除本票面" class="danger" title="从排版移除" :disabled="disabled" @click="removePrompt = [f]"><Trash2 /></button>
              </div>
            </div>
          </div>
          <div class="amount">
            <span>已选价税合计<span v-if="amount.count"> · {{ amount.count }} 张</span></span>
            <strong>{{ amount.text }}</strong>
            <span v-if="!rows.length">生成发票清单后可核对金额</span>
            <span v-else-if="amount.missing">部分票面未计入，请核对清单</span>
          </div>
        </section>
        <section class="preview" aria-label="纸张预览">
          <div class="bar">
            <div class="tools">
              <button :aria-pressed="!grid" @click="grid = false">单页</button>
              <button :aria-pressed="grid" @click="grid = true"><Grid2x2 />全部</button>
            </div>
            <div class="tools">
              <button aria-label="缩小预览" :disabled="zoom <= 50" @click="zoom -= 25"><Minus /></button>
              <button title="适合页面" @click="zoom = 100">{{ zoom }}%</button>
              <button aria-label="放大预览" :disabled="zoom >= 300" @click="zoom += 25"><Plus /></button>
            </div>
            <div class="tools">
              <button aria-label="上一页" :disabled="!index" @click="go(index-1)"><ChevronLeft /></button>
              {{ index+1 }} / {{ pages.length }}
              <button aria-label="下一页" :disabled="index >= pages.length-1" @click="go(index+1)"><ChevronRight /></button>
            </div>
          </div>
          <div ref="stage" class="stage" :class="{ grid }" :style="{ '--zoom': zoom / 100 }">
            <template v-if="visible">
              <article v-for="{ p, i } in (grid ? pages.map((p,i) => ({p,i})) : page ? [{p:page,i:index}] : [])" :key="i"
                :class="{ current: grid && i === index }" :tabindex="grid ? 0 : undefined" :role="grid ? 'button' : undefined"
                @click="grid && go(i)" @dblclick="go(i); grid = false" @keydown.enter="go(i); grid = false">
                <InvoicePrintPreview :engine="engine" :sheet="p.sheet" :face="p.sheet ? undefined : p.faces[0]"
                  :index="i" :reading="false" :editable="!disabled && !grid && !!settings" :active-face-key="active"
                  @select="active = $event" @move="adjust" />
                <span>第 {{ i + 1 }} 页 · {{ pageLabel(p) }}</span>
              </article>
            </template>
          </div>
          <div v-if="slot && !grid && settings && !disabled" class="fine tools" aria-label="选中票面微调">
            <span>拖动微调</span>
            <button aria-label="缩小票面" @click="scale(-.05)"><Minus /></button>
            {{ Math.round((slot.scale ?? 1) * 100) }}%
            <button aria-label="放大票面" @click="scale(.05)"><Plus /></button>
            <button aria-label="左移一毫米" @click="adjust(active,-1,0)"><ChevronLeft /></button>
            <button aria-label="右移一毫米" @click="adjust(active,1,0)"><ChevronRight /></button>
            <button aria-label="上移一毫米" @click="adjust(active,0,-1)"><ArrowUp /></button>
            <button aria-label="下移一毫米" @click="adjust(active,0,1)"><ArrowDown /></button>
            <button @click="Object.assign(slot,{scale:1,offsetXMm:0,offsetYMm:0})"><Undo2 />重置</button>
          </div>
          <footer class="tools">
            <span>快捷布局</span>
            <button v-for="[r,c] in presets" :key="r+'x'+c" :disabled="disabled || !layout"
              :aria-pressed="layout?.rows === r && layout.columns === c" @click="preset(r,c)">{{ r }}×{{ c }}</button>
            <label v-if="settings && layout && layout.rows * layout.columns > 1">
              <input type="checkbox" v-model="settings.cutLines" :disabled="disabled" />裁切线
            </label>
            <button :disabled="disabled || !settings" @click="more = true"><SlidersHorizontal />参数</button>
          </footer>
        </section>
      </div>
      <el-dialog :model-value="!!removePrompt.length" title="从本次排版中删除？" width="420px" @close="removePrompt = []">
        将移除 {{ removePrompt.length }} 个票面，不改原件和识别清单。
        <template #footer>
          <el-button @click="removePrompt = []">取消</el-button>
          <el-button type="danger" @click="remove">删除</el-button>
        </template>
      </el-dialog>
      <el-drawer v-if="settings && layout" v-model="more" title="本组排版参数" size="380px">
        <el-form label-position="top" :disabled="disabled">
          <el-form-item label="整组打印份数"><el-input-number v-model="settings.copies" :min="1" :max="100" :precision="0" :value-on-clear="1" /></el-form-item>
          <el-form-item v-for="(name,key) in edges" :key="key" :label="name + '边距（毫米）'">
            <el-input-number v-model="layout.margins[key]" :min="0" :precision="1" :value-on-clear="0" />
          </el-form-item>
          <el-form-item label="每页行数"><el-input-number v-model="layout.rows" :min="1" :max="20" :precision="0" :value-on-clear="1" /></el-form-item>
          <el-form-item label="每页列数"><el-input-number v-model="layout.columns" :min="1" :max="20" :precision="0" :value-on-clear="1" /></el-form-item>
          <el-form-item label="行距（毫米）"><el-input-number v-model="layout.rowGapMm" :min="0" :value-on-clear="0" /></el-form-item>
          <el-form-item label="列距（毫米）"><el-input-number v-model="layout.columnGapMm" :min="0" :value-on-clear="0" /></el-form-item>
          <el-form-item label="票面适配"><el-select v-model="layout.fit">
            <el-option value="shrink" label="过大时缩小" /><el-option value="contain" label="适合槽位" />
            <el-option value="original" label="原始大小" /><el-option value="fill" label="填满槽位" />
          </el-select></el-form-item>
          <el-form-item label="页脚"><el-input v-model="layout.footer" maxlength="80" /></el-form-item>
          <el-form-item label="水印"><el-input v-model="layout.watermark" maxlength="80" /></el-form-item>
          <el-checkbox v-model="layout.autoRotate">自动旋转</el-checkbox>
          <el-checkbox v-model="layout.pageNumbers">显示页码</el-checkbox>
          <el-checkbox v-model="layout.printDate">打印日期</el-checkbox>
          <el-checkbox v-model="layout.border">边框</el-checkbox>
          <el-checkbox v-model="layout.numberTickets">票面编号</el-checkbox>
        </el-form>
      </el-drawer>
    </template>
    <p v-else-if="engine.reading.value" role="status">正在本机读取票面</p>
    <p v-else>本批没有可排版的票面，请清除本批后重新选择。</p>
  </div>
</template>

<style scoped>
.layout, .queue, .preview { display:flex; flex-direction:column; min-height:0; min-width:0 }
.layout { flex:1; gap:8px; font:var(--si-font-body); color:var(--si-ink-2); font-variant-numeric:tabular-nums }
.workspace { display:grid; grid-template-columns:clamp(300px,29%,356px) minmax(0,1fr); gap:12px; flex:1; min-height:0 }
.queue, .preview, .layout > .bar { border:1px solid var(--si-hair); border-radius:var(--si-radius-md); background:var(--si-surface-1); overflow:hidden }
.bar, .tools, .name, .actions, nav { display:flex; gap:4px; align-items:center }
.bar, .tools, nav { flex-wrap:wrap }
.bar, footer, .bulk { flex:none; padding:8px 12px; justify-content:space-between }
button:not(.el-button), select, input[type=number] { display:inline-flex; align-items:center; justify-content:center; gap:4px; min-height:30px; padding:0 6px; border-radius:10px; font:inherit; color:inherit; cursor:pointer; background:transparent; border:1px solid transparent }
select, input[type=number] { background:var(--si-surface-1); border-color:var(--si-hair); min-width:0 }
input[type=number] { width:64px }
.bar > .tools :deep(.el-button:not(.el-button--primary):enabled) { background:var(--si-surface-1); color:var(--si-ink-1); border-color:var(--si-hair) }
input[type=checkbox] { accent-color:var(--si-brand); vertical-align:middle }
button:not(.el-button):enabled:hover { background:var(--si-stage) }
button[aria-pressed=true] { color:var(--si-blue-ink); background:var(--si-blue-tint); font-weight:600 }
nav button:not(.el-button) { border-radius:0 }
nav button[aria-pressed=true] { border-bottom-color:var(--si-brand); background:transparent }
button:disabled, select:disabled { opacity:.5; cursor:default }
:is(button,select,input,article):focus-visible { outline:2px solid var(--si-focus); outline-offset:-2px }
.layout :deep(svg.lucide) { width:16px; height:16px; stroke-width:1.75 }
.layout :deep(.el-button + .el-button) { margin-left:0 }
.layout :deep(.el-button > span) { gap:4px }
.bulk { display:grid; grid-template-columns:auto 1fr auto; border-bottom:1px solid var(--si-hair); gap:6px }
.bulk input[type=number] { width:100%; max-width:88px; box-sizing:border-box }
.bulk button { white-space:nowrap }
.face-list, .stage { min-height:0; flex:1; overflow:auto }
.face { padding:10px; border-bottom:1px solid var(--si-hair); border-left:3px solid transparent }
.face.is-active { border-left-color:var(--si-brand); background:var(--si-zone-l) }
.name button { display:block; text-overflow:ellipsis; white-space:nowrap; overflow:hidden; font-weight:600; color:var(--si-ink-1) }
.meta { font:var(--si-font-meta); color:var(--si-ink-3); margin:2px 0 6px 6px }
.meta b { color:var(--si-warn-ink) }
.actions select { flex:1 }
.actions button { padding:4px }
button.danger { color:var(--si-danger-ink) }
.message, .amount { padding:8px 12px; background:var(--si-blue-tint); color:var(--si-blue-ink) }
.amount { border-top:1px solid var(--si-brand-line) }
.amount strong { display:block; font:var(--si-font-h2); font-family:var(--si-font-mono); overflow-wrap:anywhere }
.stage { background:var(--si-stage); padding:12px; container-type:size; display:grid; grid-template-columns:minmax(0,1fr) }
article { display:flex; flex-direction:column; align-items:center; justify-content:center; gap:8px; min-width:0; padding:8px; box-sizing:border-box }
.stage:not(.grid) article { width:calc(100% * var(--zoom)); margin:auto; --preview-height:calc((100cqh - 52px) * var(--zoom)) }
.stage.grid { grid-template-columns:repeat(auto-fill,minmax(calc(224px * var(--zoom)),1fr)); align-content:start; gap:12px }
.grid article { --preview-height:calc(252px * var(--zoom)); border:2px solid transparent; border-radius:10px; cursor:pointer }
.grid article > span { text-align:center; text-wrap:balance; font:var(--si-font-meta) }
.grid article.current { border-color:var(--si-brand); background:var(--si-zone-l) }
.fine, footer { flex:none; justify-content:center; padding:6px; border-top:1px solid var(--si-hair) }
.fine { color:var(--si-blue-ink) }
@container (max-width: 820px) {
  .workspace { grid-template-columns:280px minmax(0,1fr); gap:4px }
  .bulk, .bar { padding:4px }
  .stage.grid { grid-template-columns:repeat(auto-fill,minmax(calc(172px * var(--zoom)),1fr)) }
}
</style>
