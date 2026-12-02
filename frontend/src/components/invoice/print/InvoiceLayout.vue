<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import SiNotice from '@/components/ui/SiNotice.vue'
import InvoicePrintPreview from './InvoicePrintPreview.vue'
import type { InvoiceFace } from './faces'
import { arrangeInvoiceSheets, type PrintLayout } from './layout'
import { faceKey } from './selection'
import type { InvoicePrint } from './useInvoicePrint'

const props = defineProps<{
  engine: InvoicePrint
  selected: readonly InvoiceFace[]
  names: ReadonlyMap<string, string>
}>()
const layout = defineModel<PrintLayout>('layout', { required: true })
const index = defineModel<number>('index', { required: true })
const emit = defineEmits<{ select: [face: InvoiceFace, selected: boolean] }>()

const selectedKeys = computed(() => new Set(props.selected.map(faceKey)))
const reading = computed(() => props.engine.reading.value)
const faces = computed(() => props.engine.faces.value)
const failures = computed(() => props.engine.errors.value)
const busy = ref(false)
const sheets = computed(() => {
  try { return { count: arrangeInvoiceSheets(props.selected, layout.value).length, error: '' } }
  catch (error) { return { count: 0, error: (error as Error).message } }
})
watch(() => sheets.value.count, count => {
  index.value = Math.max(0, Math.min(index.value, count - 1))
}, { immediate: true })

async function output(kind: 'save' | 'print') {
  if (busy.value || !sheets.value.count) return
  busy.value = true
  try {
    if (kind === 'save') await props.engine.savePdf(props.selected, layout.value)
    else await props.engine.print(props.selected, layout.value)
  } catch (error) {
    if (!(error instanceof DOMException && error.name === 'AbortError')) {
      ElMessage.error(error instanceof Error ? error.message : '无法生成排版，请重试')
    }
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="layout">
    <div class="layout-head">
      <p>已选 {{ selected.length }} 个票面 · {{ sheets.count }} 张 A4</p>
      <el-button :disabled="busy || !sheets.count" @click="output('save')">保存 PDF</el-button>
      <el-button type="primary" :disabled="busy || !sheets.count" @click="output('print')">打印</el-button>
    </div>
    <p v-if="reading" role="status">正在本机读取票面</p>
    <div v-for="failure in failures" :key="failure.sourceId" class="failure">
      {{ names.get(failure.sourceId) }} · {{ failure.message }}
    </div>
    <p v-if="!reading && !faces.length">这批文件没有可用于排版的票面。</p>
    <div v-if="faces.length" class="layout-grid">
      <fieldset class="face-list">
        <legend>票面</legend>
        <label v-for="face in faces" :key="faceKey(face)" class="face" :title="names.get(face.sourceId)">
          <input type="checkbox" :checked="selectedKeys.has(faceKey(face))"
            @change="emit('select', face, ($event.target as HTMLInputElement).checked)">
          <span>{{ names.get(face.sourceId) }} · 第 {{ face.page }} 页 <small>（{{ face.sourceId }}）</small></span>
        </label>
      </fieldset>
      <div class="paper">
        <SiNotice v-if="sheets.error" type="error" :title="sheets.error" />
        <InvoicePrintPreview v-else :engine="engine" :placements="selected" :layout="layout" :index="index" />
        <div v-if="sheets.count" class="page-picker">
          <el-button :disabled="index === 0" @click="index--">上一页</el-button>
          <span>第 {{ index + 1 }} / {{ sheets.count }} 页</span>
          <el-button :disabled="index >= sheets.count - 1" @click="index++">下一页</el-button>
        </div>
      </div>
      <fieldset class="settings">
        <legend>纸张与排版</legend>
        <label>每页行数 <el-input-number v-model="layout.rows" :min="1" :max="20" :value-on-clear="2" /></label>
        <label>每页列数 <el-input-number v-model="layout.columns" :min="1" :max="20" :value-on-clear="1" /></label>
        <label>行距（毫米） <el-input-number v-model="layout.rowGapMm" :min="0" :value-on-clear="0" /></label>
        <label>列距（毫米） <el-input-number v-model="layout.columnGapMm" :min="0" :value-on-clear="0" /></label>
        <label>票面适配
          <select v-model="layout.fit"><option value="contain">适合槽位</option><option value="original">原始大小</option><option value="fill">填满槽位</option></select>
        </label>
        <label>页脚 <el-input v-model="layout.footer" maxlength="80" /></label>
        <label>水印 <el-input v-model="layout.watermark" maxlength="80" /></label>
        <el-checkbox v-model="layout.autoRotate">自动旋转</el-checkbox>
        <el-checkbox v-model="layout.cutLines">显示切线</el-checkbox>
        <el-checkbox v-model="layout.pageNumbers">显示页码</el-checkbox>
      </fieldset>
    </div>
  </div>
</template>

<style scoped>
.layout-head, .page-picker { display: flex; align-items: center; gap: 10px; }
.layout-head { margin-bottom: 16px; }
.layout-head p { margin: 0 auto 0 0; }
.layout-head :deep(.el-button + .el-button), .page-picker :deep(.el-button + .el-button) { margin-left: 0; }
.layout-grid { display: grid; grid-template-columns: minmax(170px, 1fr) minmax(0, 2.5fr) minmax(175px, 1fr); gap: 16px; align-items: start; }
.layout-grid fieldset { min-width: 0; margin: 0; padding: 10px 12px 12px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-surface-1); }
.layout-grid legend { color: var(--si-ink-1); font: var(--si-font-h4); }
.face-list { max-height: 65vh; overflow: auto; }
.face { display: flex; align-items: start; gap: 8px; padding: 6px 0; overflow-wrap: anywhere; }
.face input { flex: none; accent-color: var(--si-brand); }
.face small { color: var(--si-ink-3); }
.settings { display: grid; gap: 8px; }
.settings label:not(.el-checkbox) { display: grid; gap: 4px; }
.settings :deep(.el-input-number), .settings select { width: 100%; }
.settings select { min-height: 36px; padding: 0 8px; color: var(--si-ink-1); background: var(--si-surface-1); border: 1px solid var(--si-hair); border-radius: var(--el-border-radius-base); font: var(--si-font-body); }
.page-picker { justify-content: center; flex-wrap: wrap; padding: 10px 0; }
.paper :deep(.invoice-print-preview img) { max-height: 62vh; }
.failure { margin-bottom: 10px; color: var(--si-warn-ink); overflow-wrap: anywhere; }
@media (max-width: 980px) {
  .layout-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .paper { grid-column: 1 / -1; grid-row: 1; }
}
</style>
