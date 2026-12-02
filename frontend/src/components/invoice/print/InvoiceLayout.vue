<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import InvoicePrintPreview from './InvoicePrintPreview.vue'
import type { InvoiceFace } from './faces'
import { fullSheetLayout, groupInvoicePages, paperOptions, papers, paperSize, suggestedPaper,
  type Paper, type PaperGroup } from './paperGroups'
import { faceKey } from './selection'
import type { InvoicePrint } from './useInvoicePrint'

const props = defineProps<{
  engine: InvoicePrint
  selected: readonly InvoiceFace[]
  names: ReadonlyMap<string, string>
  visible: boolean
}>()
const locked = defineModel<boolean>('locked', { required: true })
const emit = defineEmits<{ select: [face: InvoiceFace, selected: boolean] }>()

const a4 = ref(fullSheetLayout('a4'))
const paperOverrides = ref(new Map<string, Paper>())
const copies = ref<Record<Paper, number>>({ a4: 1, voucher: 1 })
const first = ref<Paper>('a4')
const previewPaper = ref<Paper>('a4')
const index = ref(0)
const busy = ref<'save' | 'print' | null>(null)
const error = ref('')
const task = shallowRef<{ groups: PaperGroup[]; selected: readonly InvoiceFace[] }>()
const current = ref(0)
const opened = ref(false)

const selectedKeys = computed(() => new Set((task.value?.selected ?? props.selected).map(faceKey)))
const reading = computed(() => props.engine.reading.value)
const faces = computed(() => props.engine.faces.value)
const failures = computed(() => props.engine.errors.value)
const draft = computed(() => groupInvoicePages(props.selected, paperOverrides.value, a4.value, copies.value))
const groups = computed(() => task.value?.groups ?? [...draft.value.groups].sort(
  (left, right) => Number(right.paper === first.value) - Number(left.paper === first.value),
))
const previewGroup = computed(() => groups.value.find(group => group.paper === previewPaper.value) ?? groups.value[0])
const placements = computed(() => previewGroup.value?.pages.map(page => page.face) ?? [])
const scales = computed(() => new Map(groups.value.flatMap(group => group.pages.map(page => [faceKey(page.face), page.scale] as const))))
const activeGroup = computed(() => groups.value[current.value])
const canStart = computed(() => !reading.value && !draft.value.pending.length && draft.value.groups.every(group =>
  !group.error && Number.isInteger(group.copies) && group.copies >= 1 && group.copies <= 100))

watch(() => previewGroup.value?.paper, () => { index.value = 0 })
watch(() => previewGroup.value?.count ?? 0, count => {
  index.value = Math.max(0, Math.min(index.value, count - 1))
})

function faceLabel(face: InvoiceFace) {
  return `${props.names.get(face.sourceId)} · 第 ${face.page} 页（${face.sourceId}）`
}

const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 })
const faceSize = (face: InvoiceFace) => `${number.format(face.widthMm)} × ${number.format(face.heightMm)} mm`
const scaleLabel = (face: InvoiceFace) => {
  const scale = scales.value.get(faceKey(face))
  return scale === undefined ? '' : ` · ${number.format(scale * 100)}%`
}

function changePaper(pages: readonly InvoiceFace[], paper: string) {
  for (const face of pages) {
    if (paper === 'a4' || paper === 'voucher') paperOverrides.value.set(faceKey(face), paper)
    else paperOverrides.value.delete(faceKey(face))
  }
}

function changeCheckedPaper(event: Event) {
  const control = event.target as HTMLSelectElement
  changePaper(props.selected, control.value)
  control.value = ''
}

function chooseFirst() {
  previewPaper.value = first.value
}

function resetTask() {
  task.value = undefined
  locked.value = false
  current.value = 0
  opened.value = false
}

function endTask() {
  resetTask()
  error.value = ''
}

async function outputFailed(work: () => Promise<unknown>) {
  try {
    await work()
    return false
  } catch (cause) {
    if (!(cause instanceof DOMException && cause.name === 'AbortError')) {
      error.value = cause instanceof Error ? cause.message : '无法生成排版，请重试'
    }
    return true
  } finally {
    busy.value = null
  }
}

async function save(group: PaperGroup) {
  if (busy.value || group.error) return
  busy.value = 'save'
  error.value = ''
  await outputFailed(() => props.engine.savePdf(group.pages.map(page => page.face), group.layout,
    `发票排版-${papers[group.paper].label}.pdf`))
}

async function print() {
  const group = activeGroup.value
  if (busy.value || !group || (!task.value && !canStart.value)) return
  const starting = !task.value
  if (starting) {
    task.value = { groups: groups.value, selected: [...props.selected] }
    locked.value = true
  }
  previewPaper.value = group.paper
  busy.value = 'print'
  error.value = ''
  const failed = await outputFailed(() => props.engine.print(group.pages.map(page => page.face), group.layout, group.copies))
  if (!failed) opened.value = true
  else if (starting) resetTask()
}

function confirmOutput() {
  if (!task.value || !opened.value || busy.value) return
  current.value++
  opened.value = false
  error.value = ''
  if (activeGroup.value) previewPaper.value = activeGroup.value.paper
}
</script>

<template>
  <div class="layout">
    <p v-if="reading" role="status">正在本机读取票面</p>
    <div v-for="failure in failures" :key="failure.sourceId" class="failure">
      {{ names.get(failure.sourceId) }} · {{ failure.message }}
    </div>
    <p v-if="!reading && !faces.length">这批文件没有可用于排版的票面。</p>
    <template v-if="faces.length">
      <section class="queue" aria-label="打印分组">
        <div class="queue-head">
          <strong>已选 {{ selectedKeys.size }} 个票面 · {{ groups.length }} 组</strong>
          <label v-if="!task && groups.length > 1">
            当前已装纸
            <select v-model="first" @change="chooseFirst">
              <option v-for="group in groups" :key="group.paper" :value="group.paper">{{ papers[group.paper].label }}</option>
            </select>
          </label>
        </div>
        <SiNotice v-if="!task && draft.pending.length" type="warning"
          :title="`${draft.pending.length} 个已选票面待选纸型。请逐页选择或批量改纸型。`" />
        <div v-for="(group, position) in groups" :key="group.paper" class="paper-group">
          <button type="button" class="group-preview" :aria-pressed="previewGroup?.paper === group.paper"
            @click="previewPaper = group.paper">
            {{ papers[group.paper].label }} · {{ paperSize(group.paper) }} · {{ group.count }} 张
          </button>
          <span v-if="group.error" class="failure">{{ group.error }}</span>
          <label v-if="!task">
            打印份数
            <el-input-number v-model="copies[group.paper]" :min="1" :max="100" :precision="0" :value-on-clear="1"
              :aria-label="`${papers[group.paper].label}打印份数`" />
          </label>
          <span v-else>{{ group.copies }} 份 · {{ position < current ? '已确认出纸' : position === current ? '当前组' : '待打印' }}</span>
          <el-button :disabled="!!busy || !group.count" :aria-label="`保存 ${papers[group.paper].label} PDF`"
            @click="save(group)">保存 PDF</el-button>
        </div>
        <SiNotice v-if="error" type="error" :title="error" />
        <div v-if="task || groups.length" class="queue-actions">
          <div class="print-state" role="status">
            <template v-if="busy === 'print'">正在本机准备打印</template>
            <template v-else-if="busy === 'save'">正在本机生成 PDF</template>
            <template v-else-if="opened">已打开打印窗口。请核对实际出纸。取消或出纸失败时可重试当前组。</template>
            <template v-else-if="task && activeGroup">请换上{{ papers[activeGroup.paper].label }}（{{ paperSize(activeGroup.paper) }}）。</template>
            <template v-else-if="task">本次所有组均已确认出纸。</template>
          </div>
          <el-button v-if="!task && activeGroup" type="primary" :disabled="!!busy || !canStart" @click="print">
            打印{{ papers[activeGroup.paper].label }}组
          </el-button>
          <template v-else-if="task">
            <el-button :disabled="!!busy" @click="endTask">结束本次任务</el-button>
            <template v-if="opened">
              <el-button :disabled="!!busy" @click="print">重试当前组</el-button>
              <el-button type="primary" :disabled="!!busy" @click="confirmOutput">确认本组出纸</el-button>
            </template>
            <el-button v-else-if="activeGroup && current > 0" type="primary" :disabled="!!busy" @click="print">
              已换好纸，打印{{ papers[activeGroup.paper].label }}组
            </el-button>
          </template>
        </div>
      </section>
      <div class="layout-grid">
        <fieldset class="face-list" :disabled="locked || !!busy">
          <legend>票面</legend>
          <select v-if="selectedKeys.size" class="bulk-paper" aria-label="批量改纸型" @change="changeCheckedPaper">
            <option value="" disabled selected>批量改纸型（已勾选）</option>
            <option v-for="paper in paperOptions" :key="paper" :value="paper">{{ papers[paper].label }}</option>
            <option value="suggested">恢复逐页建议</option>
          </select>
          <div v-for="face in faces" :key="faceKey(face)" class="face">
            <label class="face-name" :title="faceLabel(face)">
              <input type="checkbox" :checked="selectedKeys.has(faceKey(face))"
                @change="emit('select', face, ($event.target as HTMLInputElement).checked)">
              <span>{{ faceLabel(face) }}</span>
            </label>
            <p>{{ face.kind === 'image' ? '估算' : face.kind === 'xml' ? '生成版面' : '原页' }} {{ faceSize(face) }}{{ scaleLabel(face) }}</p>
            <select :aria-label="`${faceLabel(face)}的输出纸型`" :value="paperOverrides.get(faceKey(face)) ?? ''"
              @change="changePaper([face], ($event.target as HTMLSelectElement).value)">
              <option value="">{{ suggestedPaper(face) ? `建议 · ${papers[suggestedPaper(face)!].label}` : '请选择纸型' }}</option>
              <option v-for="paper in paperOptions" :key="paper" :value="paper">{{ papers[paper].label }}</option>
            </select>
          </div>
        </fieldset>
        <div class="paper">
          <template v-if="previewGroup">
            <p class="paper-label">{{ papers[previewGroup.paper].label }} · {{ paperSize(previewGroup.paper) }}</p>
            <SiNotice v-if="previewGroup.error" type="error" :title="previewGroup.error" />
            <InvoicePrintPreview v-else-if="visible" :engine="engine" :placements="placements"
              :layout="previewGroup.layout" :index="index" />
            <div v-if="previewGroup.count" class="page-picker">
              <el-button :disabled="index === 0" @click="index--">上一页</el-button>
              <span>第 {{ index + 1 }} / {{ previewGroup.count }} 页</span>
              <el-button :disabled="index >= previewGroup.count - 1" @click="index++">下一页</el-button>
            </div>
          </template>
          <p v-else>勾选票面并选择纸型后可查看预览。</p>
        </div>
        <fieldset class="settings" :disabled="locked || !!busy">
          <legend>纸张与排版</legend>
          <template v-if="previewGroup?.paper === 'a4'">
            <label>每页行数 <el-input-number v-model="a4.rows" :min="1" :max="20" :value-on-clear="1" /></label>
            <label>每页列数 <el-input-number v-model="a4.columns" :min="1" :max="20" :value-on-clear="1" /></label>
            <label>行距（毫米） <el-input-number v-model="a4.rowGapMm" :min="0" :value-on-clear="0" /></label>
            <label>列距（毫米） <el-input-number v-model="a4.columnGapMm" :min="0" :value-on-clear="0" /></label>
            <label>票面适配
              <select v-model="a4.fit">
                <option value="shrink">过大时缩小</option>
                <option value="contain">适合槽位</option>
                <option value="original">原始大小</option>
                <option value="fill">填满槽位</option>
              </select>
            </label>
            <label>页脚 <el-input v-model="a4.footer" maxlength="80" /></label>
            <label>水印 <el-input v-model="a4.watermark" maxlength="80" /></label>
            <el-checkbox v-model="a4.autoRotate">自动旋转</el-checkbox>
            <el-checkbox v-model="a4.cutLines">显示切线</el-checkbox>
            <el-checkbox v-model="a4.pageNumbers">显示页码</el-checkbox>
          </template>
          <p v-else-if="previewGroup?.paper === 'voucher'">每张凭证纸放一个票面并居中，过大时等比缩小。</p>
          <p v-else>为已选票面指定纸型后，可查看对应排版。</p>
        </fieldset>
      </div>
    </template>
  </div>
</template>

<style scoped>
.queue { display: grid; gap: 8px; margin-bottom: 16px; padding: 12px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-surface-1); }
.queue-head, .paper-group, .queue-actions, .page-picker { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.queue-head strong, .group-preview, .print-state { margin-right: auto; }
.paper-group { padding-top: 8px; border-top: 1px solid var(--si-hair); }
.group-preview { text-align: left; padding: 6px 8px; color: var(--si-ink-1); background: var(--si-surface-1); border: 1px solid var(--si-hair); border-radius: var(--el-border-radius-base); font: var(--si-font-body); cursor: pointer; }
.group-preview[aria-pressed='true'] { border-color: var(--si-brand); }
.queue :deep(.el-input-number) { width: 108px; }
.queue :deep(.el-button + .el-button), .page-picker :deep(.el-button + .el-button) { margin-left: 0; }
.layout-grid { display: grid; grid-template-columns: minmax(205px, 1.2fr) minmax(0, 2.5fr) minmax(175px, 1fr); gap: 16px; align-items: start; }
.layout-grid fieldset { min-width: 0; margin: 0; padding: 10px 12px 12px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-surface-1); }
.layout-grid legend { color: var(--si-ink-1); font: var(--si-font-h4); }
.face-list { max-height: 65vh; overflow: auto; }
.face { display: grid; gap: 4px; padding: 8px 0; overflow-wrap: anywhere; border-bottom: 1px solid var(--si-hair); }
.face:last-child { border-bottom: 0; }
.face-name { display: flex; align-items: start; gap: 8px; }
.face input { flex: none; accent-color: var(--si-brand); }
.face p, .settings p, .paper-label { margin: 0; color: var(--si-ink-2); }
.paper-label { margin-bottom: 8px; }
.settings { display: grid; gap: 8px; }
.settings label:not(.el-checkbox) { display: grid; gap: 4px; }
.settings :deep(.el-input-number), .settings select, .face-list select { width: 100%; }
select { min-height: 36px; padding: 0 8px; color: var(--si-ink-1); background: var(--si-surface-1); border: 1px solid var(--si-hair); border-radius: var(--el-border-radius-base); font: var(--si-font-body); }
select:focus-visible, .group-preview:focus-visible { outline: 2px solid var(--si-brand); outline-offset: 2px; }
select:disabled { opacity: .65; }
.page-picker { justify-content: center; padding: 10px 0; }
.paper :deep(.invoice-print-preview img) { max-height: 62vh; }
.failure { margin-bottom: 10px; color: var(--si-warn-ink); overflow-wrap: anywhere; }
@media (max-width: 980px) {
  .layout-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .paper { grid-column: 1 / -1; grid-row: 1; }
}
</style>
