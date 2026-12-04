<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { ChevronLeft, ChevronRight } from '@lucide/vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import InvoicePrintPreview from './InvoicePrintPreview.vue'
import type { InvoiceFace } from './faces'
import { placementGeometry, type PrintLayout } from './layout'
import { defaultVoucherLayout, formatPaperSize, fullSheetLayout, groupInvoicePages, invoicePreviewPages, isLandscape,
  paperOptions, papers, paperSize, printRuns, suggestedPaper,
  type Paper, type PaperGroup, type PaperOrientation, type PreviewPaper } from './paperGroups'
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

const a4 = ref(fullSheetLayout(papers.a4.width, papers.a4.height))
const voucher = ref(defaultVoucherLayout())
const orientation = ref<PaperOrientation>('auto')
const edges = { top: '上', right: '右', bottom: '下', left: '左' } as const
const paperOverrides = ref(new Map<string, Paper>())
const copies = ref<Record<Paper, number>>({ a4: 1, voucher: 1 })
const first = ref<Paper>('a4')
const previewFilter = ref<PreviewPaper>()
const currentFaceKey = ref<string>()
const faceList = ref<HTMLElement>()
const bulkPaper = ref('')
const busy = ref<'save' | 'print' | null>(null)
const error = ref('')
const task = shallowRef<{ groups: PaperGroup[]; runs: PaperGroup[]; selected: readonly InvoiceFace[] }>()
const current = ref(0)
const opened = ref(false)

const selectedKeys = computed(() => new Set((task.value?.selected ?? props.selected).map(faceKey)))
const reading = computed(() => props.engine.reading.value)
const faces = computed(() => props.engine.faces.value)
const failures = computed(() => props.engine.errors.value)
const draft = computed(() => groupInvoicePages(props.selected, paperOverrides.value, a4.value,
  orientation.value, voucher.value, copies.value))
const groups = computed(() => task.value?.groups ?? [...draft.value.groups].sort(
  (left, right) => Number(right.paper === first.value) - Number(left.paper === first.value),
))
const allPages = computed(() => invoicePreviewPages(faces.value, groups.value, paperOverrides.value))
const availablePapers = computed(() => new Set(allPages.value.map(page => page.paper)))
const previewFilters: PreviewPaper[] = [...paperOptions, 'pending']
const previewPages = computed(() => allPages.value.filter(page => !previewFilter.value || page.paper === previewFilter.value))
const index = computed(() => Math.max(0, previewPages.value.findIndex(page =>
  page.faces.some(face => faceKey(face) === currentFaceKey.value))))
const previewPage = computed(() => previewPages.value[index.value])
const sheet = computed(() => previewPage.value?.sheet)
const originalFace = computed(() => sheet.value ? undefined : previewPage.value?.faces[0])
const sheetKeys = computed(() => (previewPage.value?.faces ?? []).map(faceKey))
const activeFaceKey = computed(() => currentFaceKey.value && sheetKeys.value.includes(currentFaceKey.value)
  ? currentFaceKey.value : sheetKeys.value[0])
const settingsPaper = computed(() => previewPage.value?.paper === 'pending' ? undefined : previewPage.value?.paper)
const settingsLayout = computed(() => settingsPaper.value === 'voucher' ? voucher.value : a4.value)
const runs = computed(() => task.value?.runs ?? groups.value.flatMap(printRuns))
const activeGroup = computed(() => runs.value[current.value])
const controlsDisabled = computed(() => locked.value || !!busy.value)
const canStart = computed(() => !reading.value && !draft.value.pending.length && draft.value.groups.every(group =>
  !group.error && Number.isInteger(group.copies) && group.copies >= 1 && group.copies <= 100))

watch(availablePapers, available => {
  if (previewFilter.value && !available.has(previewFilter.value)) previewFilter.value = undefined
})
watch(activeFaceKey, key => {
  currentFaceKey.value = key
  const list = faceList.value
  const row = list?.querySelector('.face.is-active')
  if (!props.visible || !list || !row) return
  const bounds = list.getBoundingClientRect()
  const target = row.getBoundingClientRect()
  if (target.top < bounds.top) list.scrollTop += target.top - bounds.top
  else if (target.bottom > bounds.bottom) list.scrollTop += target.bottom - bounds.bottom
}, { flush: 'post' })

const filterLabel = (paper: PreviewPaper) => paper === 'pending' ? '待选纸型' : papers[paper].label

function locateFace(face: InvoiceFace) {
  const key = faceKey(face)
  if (previewFilter.value && !previewPages.value.some(page => page.faces.some(item => faceKey(item) === key))) {
    previewFilter.value = undefined
  }
  currentFaceKey.value = key
}

function turnPage(offset: number) {
  const page = previewPages.value[index.value + offset]
  if (page) currentFaceKey.value = faceKey(page.faces[0])
}

const faceName = (face: InvoiceFace) => props.names.get(face.sourceId) ?? '票面'
const faceLabel = (face: InvoiceFace) => `${faceName(face)} · 第 ${face.page} 页`

const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 })
const faceSize = (face: InvoiceFace) => formatPaperSize(Number(face.widthMm.toFixed(2)), Number(face.heightMm.toFixed(2)))
const layoutSize = (layout: PrintLayout) => formatPaperSize(layout.paperWidthMm, layout.paperHeightMm)
const sourceLabel = (face: InvoiceFace) => face.kind === 'image' ? '估算' : face.kind === 'xml' ? '生成版面' : '原页'
const scaleLabel = (face: InvoiceFace, position: number) => {
  const current = sheet.value!
  const { scale } = placementGeometry(face, current.slots[position], current.layout, face)
  return number.format(scale * 100) + '%'
}
const mixedA4 = computed(() => runs.value.filter(group => group.paper === 'a4').length > 1)
const runLabel = (group: PaperGroup) => group.paper === 'a4'
  ? `A4 ${isLandscape(group.sheets[0].layout) ? '横向' : '纵向'}`
  : papers.voucher.label
const paperState = (paper: Paper) => {
  if (activeGroup.value?.paper === paper) return '当前组'
  return runs.value.slice(current.value).some(run => run.paper === paper) ? '待打印' : '已确认出纸'
}

function quickLayout(tickets: 1 | 2) {
  a4.value.columns = 1
  a4.value.rows = tickets
}

function changePaper(pages: readonly InvoiceFace[], paper: string) {
  for (const face of pages) {
    if (paper === 'a4' || paper === 'voucher') paperOverrides.value.set(faceKey(face), paper)
    else paperOverrides.value.delete(faceKey(face))
  }
}

function changeCheckedPaper(paper: string) {
  changePaper(props.selected, paper)
  bulkPaper.value = ''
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
  await outputFailed(() => props.engine.savePdf(group.sheets,
    `发票排版-${papers[group.paper].label}.pdf`))
}

async function print() {
  const group = activeGroup.value
  if (busy.value || !group || (!task.value && !canStart.value)) return
  const starting = !task.value
  if (starting) {
    task.value = { groups: groups.value, runs: runs.value, selected: [...props.selected] }
    locked.value = true
  }
  locateFace(group.sheets[0].placements[0])
  busy.value = 'print'
  error.value = ''
  const failed = await outputFailed(() => props.engine.print(group.sheets, group.copies))
  if (!failed) opened.value = true
  else if (starting) resetTask()
}

function confirmOutput() {
  if (!task.value || !opened.value || busy.value) return
  current.value++
  opened.value = false
  error.value = ''
  if (activeGroup.value) {
    locateFace(activeGroup.value.sheets[0].placements[0])
  }
}
</script>

<template>
  <div class="layout">
    <section v-if="faces.length" class="queue" aria-label="打印操作">
      <div class="queue-row" :class="{ mixed: groups.length > 1 }">
        <div v-for="group in groups" :key="group.paper" class="paper-group"
          :class="{ current: task && group.paper === activeGroup?.paper }">
          <div v-if="groups.length > 1" class="group-heading">
            <span class="group-label num">
              {{ papers[group.paper].label }} · {{ group.paper === 'a4' && mixedA4 ? '横向与纵向' : paperSize(group.paper) }}
              · {{ group.sheets.length }} 张
            </span>
            <SiBadge v-if="task"
              :tone="paperState(group.paper) === '已确认出纸' ? 'ok' : group.paper === activeGroup?.paper ? 'brand' : 'neutral'">
              {{ paperState(group.paper) }}
            </SiBadge>
          </div>
          <SiNotice v-if="group.error" class="group-error" type="error" :title="group.error" />
          <label v-if="!task" class="copies">
            打印份数
            <el-input-number v-model="copies[group.paper]" size="small" :min="1" :max="100" :precision="0" :value-on-clear="1"
              :disabled="!!busy" :aria-label="papers[group.paper].label + '打印份数'" />
          </label>
          <span v-else class="meta num">{{ group.copies }} 份</span>
          <el-button size="small" :disabled="!!busy || !group.sheets.length"
            :aria-label="'保存 ' + papers[group.paper].label + ' PDF'" @click="save(group)">保存 PDF</el-button>
        </div>
        <p v-if="!selectedKeys.size" class="meta">勾选票面后可打印或保存排版 PDF。</p>
        <div v-if="!task && activeGroup" class="queue-setup">
          <label v-if="groups.length > 1" class="first-paper">
            当前已装纸
            <el-select v-model="first" size="small" aria-label="当前已装纸" :disabled="!!busy">
              <el-option v-for="group in groups" :key="group.paper" :value="group.paper" :label="papers[group.paper].label" />
            </el-select>
          </label>
          <el-button size="small" type="primary" :disabled="!!busy || !canStart" @click="print">
            打印 {{ runLabel(activeGroup) }}组
          </el-button>
        </div>
      </div>
      <p v-if="mixedA4" class="meta">A4 含横向和纵向。请按提示分次打印，在每个打印窗口核对方向和纸张大小。</p>
      <SiNotice v-if="error" type="error" :title="error" />
      <div v-if="task || busy" class="queue-footer">
        <div class="print-state" role="status">
          <template v-if="busy === 'print'">正在本机准备打印</template>
          <template v-else-if="busy === 'save'">正在本机生成 PDF</template>
          <template v-else-if="opened && activeGroup">已打开 {{ runLabel(activeGroup) }}打印窗口。请核对实际出纸。取消或出纸失败时可重试当前组。</template>
          <template v-else-if="task && activeGroup">
            <template v-if="runs[current - 1]?.paper !== activeGroup.paper">请换上{{ papers[activeGroup.paper].label }}。</template>
            接下来打印 {{ runLabel(activeGroup) }}（{{ layoutSize(activeGroup.sheets[0].layout) }}）。
          </template>
          <template v-else-if="task">本次所有组均已确认出纸。</template>
        </div>
        <div v-if="task" class="queue-actions">
          <el-button :disabled="!!busy" @click="endTask">结束本次任务</el-button>
          <template v-if="opened">
            <el-button :disabled="!!busy" @click="print">重试当前组</el-button>
            <el-button type="primary" :disabled="!!busy" @click="confirmOutput">确认本组出纸</el-button>
          </template>
          <el-button v-else-if="activeGroup && current > 0" type="primary" :disabled="!!busy" @click="print">
            打印 {{ runLabel(activeGroup) }}组
          </el-button>
        </div>
      </div>
    </section>

    <div class="layout-grid">
      <section class="paper layout-panel" aria-labelledby="preview-title">
        <header class="panel-heading">
          <h2 id="preview-title">纸张预览</h2>
          <p v-if="sheet && settingsPaper" class="meta num">{{ papers[settingsPaper].label }} · {{ layoutSize(sheet.layout) }}</p>
          <p v-else-if="originalFace" class="meta num">
            {{ settingsPaper ? papers[settingsPaper].label : '待选纸型' }} · {{ faceSize(originalFace) }}
          </p>
        </header>
        <div v-if="faces.length" class="preview-filters" role="group" aria-label="预览纸型">
          <button type="button" class="preview-filter" :aria-pressed="!previewFilter"
            @click="previewFilter = undefined">全部</button>
          <button v-for="paper in previewFilters" v-show="availablePapers.has(paper)" :key="paper" type="button"
            class="preview-filter" :aria-pressed="previewFilter === paper"
            @click="previewFilter = previewFilter === paper ? undefined : paper">{{ filterLabel(paper) }}</button>
        </div>
        <div v-if="visible" class="preview-area">
          <InvoicePrintPreview :engine="engine" :sheet="sheet" :face="originalFace"
            :active-face-key="activeFaceKey" :index="index" :reading="reading" />
        </div>
        <div v-if="previewPages.length" class="page-picker" role="group" aria-label="预览翻页">
          <el-button circle aria-label="上一页" :disabled="index === 0" @click="turnPage(-1)">
            <ChevronLeft :size="16" aria-hidden="true" />
          </el-button>
          <span class="num" aria-live="polite">第 {{ index + 1 }} / {{ previewPages.length }} 页</span>
          <el-button circle aria-label="下一页" :disabled="index >= previewPages.length - 1" @click="turnPage(1)">
            <ChevronRight :size="16" aria-hidden="true" />
          </el-button>
        </div>
      </section>

      <section class="face-panel layout-panel" aria-labelledby="face-title">
        <header class="panel-heading">
          <h2 id="face-title">票面</h2>
          <p v-if="faces.length" class="meta num">{{ selectedKeys.size }} / {{ faces.length }} 已勾选</p>
        </header>
        <div ref="faceList" class="face-list">
          <SiNotice v-if="failures.length" class="face-notice" type="error"
            :title="'有 ' + failures.length + ' 个文件无法读取票面'">
            <ul class="file-failures">
              <li v-for="failure in failures" :key="failure.sourceId">
                {{ names.get(failure.sourceId) }} · {{ failure.message }}
              </li>
            </ul>
          </SiNotice>
          <SiNotice v-if="!task && draft.pending.length" class="face-notice" type="warning"
            :title="draft.pending.length + ' 个已选票面待选纸型。请逐页选择或批量改纸型。'" />
          <el-select v-if="selectedKeys.size" v-model="bulkPaper" class="bulk-paper" aria-label="批量改纸型"
            placeholder="批量改纸型" :disabled="controlsDisabled" @change="changeCheckedPaper">
            <el-option value="auto" label="自动" />
            <el-option v-for="paper in paperOptions" :key="paper" :value="paper" :label="papers[paper].label" />
          </el-select>
          <template v-if="faces.length">
            <div v-for="face in faces" :key="faceKey(face)" class="face"
              :class="{ 'is-active': activeFaceKey === faceKey(face), 'on-sheet': sheetKeys.includes(faceKey(face)) }">
              <div class="face-actions">
                <el-checkbox :aria-label="'勾选 ' + faceLabel(face)" :model-value="selectedKeys.has(faceKey(face))"
                  :disabled="controlsDisabled" @change="(checked: unknown) => emit('select', face, checked === true)" />
                <button type="button" class="face-name" :title="faceLabel(face)"
                  :aria-current="activeFaceKey === faceKey(face) ? 'true' : undefined"
                @click="locateFace(face)">
                <span class="file-name">{{ faceName(face) }}</span>
                <span class="file-page num"> · 第 {{ face.page }} 页</span>
              </button>
              </div>
              <p class="meta num">
                {{ sourceLabel(face) }} {{ faceSize(face) }}
                <SiBadge v-if="sheetKeys.length > 1 && sheetKeys.includes(faceKey(face))" tone="brand">同页</SiBadge>
              </p>
              <el-select :aria-label="faceLabel(face) + '的输出纸型'" :model-value="paperOverrides.get(faceKey(face)) ?? 'auto'"
                :disabled="controlsDisabled" @change="(paper: string) => changePaper([face], paper)">
                <el-option value="auto" :label="'自动 · ' + (suggestedPaper(face) ? papers[suggestedPaper(face)!].label : '待选纸型')" />
                <el-option v-for="paper in paperOptions" :key="paper" :value="paper" :label="papers[paper].label" />
              </el-select>
            </div>
          </template>
          <p v-else-if="!reading" class="meta">这批文件没有可用于排版的票面。</p>
        </div>
      </section>

      <section v-if="faces.length" class="settings layout-panel" aria-labelledby="settings-title">
        <header class="panel-heading"><h2 id="settings-title">纸张与排版</h2></header>
        <div class="settings-body">
          <div v-if="sheet || originalFace" class="setting-group">
            <h3>当前纸页</h3>
            <p v-if="sheet" class="meta num">目标 {{ layoutSize(sheet.layout) }}</p>
            <ul v-if="sheet" class="sheet-faces">
              <li v-for="(face, position) in sheet.placements" :key="faceKey(face)"
                :class="{ 'is-active': activeFaceKey === faceKey(face) }">
                <span class="sheet-face-name" :title="faceLabel(face)">
                  <span class="file-name">{{ faceName(face) }}</span>
                  <span class="file-page num"> · 第 {{ face.page }} 页</span>
                </span>
                <p class="meta num">{{ sourceLabel(face) }} {{ faceSize(face) }} · {{ scaleLabel(face, position) }}</p>
              </li>
            </ul>
            <template v-else-if="originalFace">
              <p class="sheet-face-name" :title="faceLabel(originalFace)">
                <span class="file-name">{{ faceName(originalFace) }}</span>
                <span class="file-page num"> · 第 {{ originalFace.page }} 页</span>
              </p>
              <p class="meta num">
                {{ sourceLabel(originalFace) }} {{ faceSize(originalFace) }}
                · {{ !selectedKeys.has(faceKey(originalFace)) ? '未勾选' : settingsPaper ? '原页预览' : '待选纸型' }}
              </p>
            </template>
          </div>
          <el-form v-if="settingsPaper" :disabled="controlsDisabled" label-position="top" @submit.prevent>
            <div class="setting-group">
              <el-form-item v-if="settingsPaper === 'a4'" label="A4 方向">
                <el-select v-model="orientation">
                  <el-option value="auto" label="跟随原页" />
                  <el-option value="portrait" label="纵向" />
                  <el-option value="landscape" label="横向" />
                </el-select>
              </el-form-item>
              <h3>{{ settingsPaper === 'voucher' ? '凭证纸边距与装订' : 'A4 边距' }}</h3>
              <div class="layout-fields">
                <el-form-item v-for="(label, edge) in edges" :key="edge"
                  :label="(settingsPaper === 'voucher' && edge === 'left' ? '左装订边' : label + '边距') + '（毫米）'">
                  <el-input-number v-model="settingsLayout.margins[edge]" controls-position="right" :min="0"
                    :precision="1" :value-on-clear="0" />
                </el-form-item>
              </div>
              <el-button v-if="settingsPaper === 'voucher'" :disabled="controlsDisabled"
                @click="voucher = defaultVoucherLayout()">恢复默认边距</el-button>
            </div>
          </el-form>
          <el-form v-if="settingsPaper === 'a4'" :disabled="controlsDisabled" label-position="top" @submit.prevent>
            <div class="setting-group">
              <h3>版面布局</h3>
              <div class="quick-layout">
                <el-button :disabled="controlsDisabled" @click="quickLayout(1)">一页一票</el-button>
                <el-button :disabled="controlsDisabled" @click="quickLayout(2)">一页两票</el-button>
              </div>
              <div class="layout-fields">
                <el-form-item label="每页行数"><el-input-number v-model="a4.rows" controls-position="right" :min="1" :max="20" :value-on-clear="1" /></el-form-item>
                <el-form-item label="每页列数"><el-input-number v-model="a4.columns" controls-position="right" :min="1" :max="20" :value-on-clear="1" /></el-form-item>
                <el-form-item label="行距（毫米）"><el-input-number v-model="a4.rowGapMm" controls-position="right" :min="0" :value-on-clear="0" /></el-form-item>
                <el-form-item label="列距（毫米）"><el-input-number v-model="a4.columnGapMm" controls-position="right" :min="0" :value-on-clear="0" /></el-form-item>
              </div>
              <el-form-item label="票面适配">
                <el-select v-model="a4.fit">
                  <el-option value="shrink" label="过大时缩小" />
                  <el-option value="contain" label="适合槽位" />
                  <el-option value="original" label="原始大小" />
                  <el-option value="fill" label="填满槽位" />
                </el-select>
              </el-form-item>
              <el-checkbox v-model="a4.autoRotate">自动旋转</el-checkbox>
            </div>
            <div class="setting-group">
              <h3>输出细节</h3>
              <el-form-item label="页脚"><el-input v-model="a4.footer" maxlength="80" /></el-form-item>
              <el-form-item label="水印"><el-input v-model="a4.watermark" maxlength="80" /></el-form-item>
              <div class="setting-checks">
                <el-checkbox v-model="a4.cutLines">显示切线</el-checkbox>
                <el-checkbox v-model="a4.pageNumbers">显示页码</el-checkbox>
              </div>
            </div>
          </el-form>
          <p v-else-if="settingsPaper === 'voucher'" class="meta">每张凭证纸放一个票面并居中，过大时等比缩小。</p>
          <p v-else class="meta">选好纸型后可调整打印排版。</p>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.layout { container-type: inline-size; display: flex; flex: 1 0 auto; flex-direction: column; gap: 12px; }
.queue, .layout-panel {
  min-width: 0; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md);
  background: var(--si-surface-1);
}
.queue { display: grid; gap: 8px; padding: 8px 12px; }
.queue-row, .queue-setup, .paper-group, .group-heading, .queue-footer, .queue-actions, .page-picker, .panel-heading {
  display: flex; flex-wrap: wrap; align-items: center; gap: 8px;
}
.panel-heading { justify-content: space-between; }
.queue-row { align-items: end; }
.queue-setup { margin-left: auto; }
.panel-heading h2 { margin: 0; color: var(--si-ink-1); font: var(--si-font-h4); }
.meta { margin: 0; color: var(--si-ink-3); font: var(--si-font-meta); }
.num { font-variant-numeric: tabular-nums; }
.first-paper, .copies { display: flex; align-items: center; gap: 8px; color: var(--si-ink-2); font: var(--si-font-body); }
.first-paper .el-select { width: 104px; }
.mixed .paper-group {
  display: grid; grid-template-columns: auto auto; justify-items: start;
  padding: 6px 8px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-sm);
}
.mixed .paper-group.current { border-color: var(--si-brand-line); background: var(--si-blue-tint); }
.group-heading, .mixed .group-error { grid-column: 1 / -1; }
.group-label { color: var(--si-ink-1); font: var(--si-font-meta); }
.preview-filters { display: flex; flex-wrap: wrap; gap: 4px; padding: 8px 12px; }
.preview-filter, .face-name {
  max-width: 100%; padding: 6px 8px; border: 1px solid transparent; border-radius: var(--si-radius-sm);
  color: var(--si-ink-1); background: transparent; font: var(--si-font-body); text-align: left; cursor: pointer;
}
.preview-filter:hover, .face-name:hover { background: var(--si-hover-bg); }
.preview-filter[aria-pressed='true'] { color: var(--si-blue-ink); border-color: var(--si-brand-line); background: var(--si-blue-tint); }
.preview-filter:focus-visible, .face-name:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; }
.group-error { flex-basis: 100%; order: 1; }
.copies :deep(.el-input-number) { width: 88px; }
.queue-footer { justify-content: space-between; }
.print-state { flex: 1 1 260px; color: var(--si-ink-2); font: var(--si-font-body); }
.print-state:empty { display: none; }
.queue-actions { margin-left: auto; justify-content: flex-end; }
.queue-actions :deep(.el-button + .el-button) { margin-left: 0; }

.layout-grid {
  display: grid; grid-template-columns: minmax(0, 1fr);
  grid-template-areas: 'paper' 'faces' 'settings'; gap: 12px;
}
.layout-panel { display: flex; flex-direction: column; }
.layout-panel > * { flex: none; }
.panel-heading { padding: 10px 12px; border-bottom: 1px solid var(--si-hair); }
.paper { grid-area: paper; }
.preview-area:last-child { border-radius: 0 0 var(--si-radius-md) var(--si-radius-md); overflow: hidden; }
.page-picker { justify-content: center; padding: 8px 12px; color: var(--si-ink-2); font: var(--si-font-body); }
.face-panel { grid-area: faces; }
.face-list > .meta, .settings-body > .meta { margin: 12px; }
.face-notice { margin: 8px; }
.file-failures { max-height: 9rem; margin: 0; padding-left: 16px; overflow-y: auto; overflow-wrap: anywhere; }
.bulk-paper { width: calc(100% - 24px); margin: 10px 12px 0; }
.face-list { max-height: 62vh; overflow: auto; scrollbar-gutter: stable; }
.face { display: grid; grid-template-columns: minmax(0, 1fr); gap: 4px; padding: 10px 12px; border-bottom: 1px solid var(--si-hair-faint); }
.face:last-child { border-bottom: 0; }
.face.on-sheet { background: var(--si-blue-tint); }
.face.is-active, .sheet-faces .is-active { box-shadow: inset 3px 0 var(--si-brand-line); }
.face-actions { display: flex; align-items: center; gap: 4px; }
.face-actions :deep(.el-checkbox) { margin-right: 0; }
.face-name { min-width: 0; padding: 4px; }
.face-name, .sheet-face-name { display: flex; gap: 4px; align-items: baseline; }
.file-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.file-page { flex: none; white-space: nowrap; }
.sheet-face-name { margin: 0; }
.face-name[aria-current='true'], .sheet-faces .is-active { font-weight: 600; }
.face .el-select, .settings :deep(.el-input-number), .settings :deep(.el-select) { width: 100%; }
.settings { grid-area: settings; }
.setting-group { padding: 10px 12px; overflow-wrap: anywhere; }
.setting-group + .setting-group, .settings .el-form { border-top: 1px solid var(--si-hair-faint); }
.setting-group h3 { margin: 0 0 6px; color: var(--si-ink-1); font: var(--si-font-label); }
.sheet-faces { display: grid; grid-template-columns: minmax(0, 1fr); gap: 4px; margin: 4px 0 0; padding: 0; list-style: none; }
.sheet-faces li { padding: 4px 8px; }
.quick-layout { display: flex; flex-wrap: wrap; gap: 4px; margin: 0 0 8px; }
.quick-layout :deep(.el-button) { margin: 0; padding-inline: 8px; }
.layout-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 8px; }
.settings :deep(.el-form-item) { margin-bottom: 8px; }
.settings :deep(.el-form-item__label) { margin-bottom: 4px; }
.layout-fields :deep(.el-input-number) { --el-input-number-controls-width: 22px; }
.setting-checks { display: flex; flex-wrap: wrap; gap: 0 8px; }
.setting-checks :deep(.el-checkbox) { margin-right: 0; }

@media (min-width: 1024px) {
  .layout { flex: 1 0 0; }
  @container (min-width: 800px) {
    .layout-grid {
      flex: 1 0 300px; min-height: 0; grid-template-rows: minmax(0, 1fr);
      grid-template-columns: clamp(184px, 22%, 268px) minmax(0, 1fr) clamp(228px, 25%, 300px);
      grid-template-areas: 'faces paper settings';
    }
    .face-list, .settings-body { flex: 1; min-height: 0; max-height: none; overflow: auto; scrollbar-gutter: stable; }
    .preview-area { flex: 1; min-height: 0; container-type: size; --preview-height: calc(100cqh - 24px); }
  }
}
</style>
