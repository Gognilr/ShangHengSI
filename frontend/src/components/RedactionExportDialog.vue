<script setup lang="ts">
import { Copy, Download, RotateCcw, ShieldAlert } from '@lucide/vue'
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'
import { ApiError } from '@/api/http'
import {
  redactionApi,
  type AgentExportFormat,
  type AgentExportOut,
  type RestoreExternalOut,
} from '@/api/redaction'
import SiNotice from '@/components/ui/SiNotice.vue'
import { saveBlob } from '@/utils/save'
import { toast } from '@/utils/toast'

const props = withDefaults(defineProps<{
  modelValue: boolean
  taskId: string
  initialTab?: 'export' | 'restore'
}>(), { initialTab: 'export' })

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
}>()

const activeTab = ref<'export' | 'restore'>(props.initialTab)

// ---- 导出脱敏稿 ----
const format = ref<AgentExportFormat>('md')
const includeHeader = ref(true)
const includeLocs = ref(false)
const loading = ref(false)
const acting = ref(false)
const loadError = ref('')
const result = ref<AgentExportOut | null>(null)

let previewSeq = 0
async function loadPreview() {
  if (!props.modelValue || !props.taskId) return
  const seq = ++previewSeq
  loading.value = true
  loadError.value = ''
  try {
    const data = await redactionApi.exportForAgent(props.taskId, {
      format: format.value,
      include_locs: includeLocs.value,
      include_header: includeHeader.value,
      action: 'preview',
    })
    if (seq !== previewSeq) return
    result.value = data
  } catch (e) {
    if (seq !== previewSeq) return
    result.value = null
    loadError.value = e instanceof ApiError ? e.message : '加载脱敏稿失败，请稍后重试'
  } finally {
    if (seq === previewSeq) loading.value = false
  }
}

watch(() => props.modelValue, open => {
  if (open) {
    activeTab.value = props.initialTab
    void loadPreview()
  }
})
watch([format, includeHeader, includeLocs], () => {
  if (props.modelValue && activeTab.value === 'export') void loadPreview()
})

const canAct = computed(() => !loading.value && !acting.value && !!result.value && !result.value.blocked && !!result.value.text)

async function writeClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch { /* 降级到 execCommand */ }
  try {
    const ta = document.createElement('textarea')
    ta.value = text
    ta.style.position = 'fixed'
    ta.style.opacity = '0'
    document.body.appendChild(ta)
    ta.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(ta)
    return ok
  } catch {
    return false
  }
}

async function onCopy() {
  if (!canAct.value) return
  acting.value = true
  try {
    const data = await redactionApi.exportForAgent(props.taskId, {
      format: format.value,
      include_locs: includeLocs.value,
      include_header: includeHeader.value,
      action: 'copy',
    })
    result.value = data
    if (data.blocked) {
      ElMessage.warning(`发现 ${data.leak_count} 处待处理敏感信息，已拦截导出`)
      return
    }
    const ok = await writeClipboard(data.text)
    if (ok) toast('已复制脱敏稿，可直接粘贴到外部智能体')
    else ElMessage.warning('浏览器限制了自动复制，请手动全选下方预览内容复制')
  } catch (e) {
    ElMessage.error(e instanceof ApiError ? e.message : '复制失败，请重试')
  } finally {
    acting.value = false
  }
}

async function onDownload() {
  if (!canAct.value) return
  acting.value = true
  try {
    const data = await redactionApi.exportForAgent(props.taskId, {
      format: format.value,
      include_locs: includeLocs.value,
      include_header: includeHeader.value,
      action: 'download',
    })
    result.value = data
    if (data.blocked) {
      ElMessage.warning(`发现 ${data.leak_count} 处待处理敏感信息，已拦截导出`)
      return
    }
    const mime = format.value === 'md' ? 'text/markdown;charset=utf-8' : 'text/plain;charset=utf-8'
    const blob = new Blob([data.text], { type: mime })
    await saveBlob(blob, data.filename)
    toast(`已导出 ${data.filename}`)
  } catch (e) {
    ElMessage.error(e instanceof ApiError ? e.message : '导出失败，请重试')
  } finally {
    acting.value = false
  }
}

// ---- 外部回复本机还原 ----
const externalText = ref('')
const restoring = ref(false)
const restoreError = ref('')
const restored = ref<RestoreExternalOut | null>(null)

async function onRestore() {
  if (!externalText.value.trim() || restoring.value) return
  restoring.value = true
  restoreError.value = ''
  try {
    restored.value = await redactionApi.restoreExternal(props.taskId, externalText.value)
  } catch (e) {
    restored.value = null
    restoreError.value = e instanceof ApiError ? e.message : '还原失败，请稍后重试'
  } finally {
    restoring.value = false
  }
}

async function onCopyRestored() {
  if (!restored.value?.text) return
  const ok = await writeClipboard(restored.value.text)
  if (ok) toast('已复制还原后的内容')
  else ElMessage.warning('浏览器限制了自动复制，请手动选择复制')
}

function clearRestore() {
  externalText.value = ''
  restored.value = null
  restoreError.value = ''
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="脱敏稿导出与外部回复还原"
    width="820px"
    append-to-body
    class="agent-export-dialog"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <el-tabs v-model="activeTab" class="tabs">
      <el-tab-pane label="导出脱敏稿" name="export">
        <div class="controls">
          <el-radio-group v-model="format" size="small">
            <el-radio-button value="md">Markdown (.md，推荐)</el-radio-button>
            <el-radio-button value="txt">纯文本 (.txt)</el-radio-button>
          </el-radio-group>
          <div class="checks">
            <el-checkbox v-model="includeHeader">附带脱敏说明头</el-checkbox>
            <el-checkbox v-model="includeLocs">保留位置编号 [F1-P12]</el-checkbox>
          </div>
        </div>

        <SiNotice
          v-if="loadError"
          type="error"
          :closable="false"
          :title="loadError"
          class="notice"
        />

        <div v-else-if="result?.blocked" class="blocked-box">
          <SiNotice
            type="warning"
            :closable="false"
            :title="`出口复检发现 ${result.leak_count} 处疑似未脱敏内容，已拦截导出`"
            class="notice"
          />
          <p class="hint">
            <ShieldAlert :size="15" :stroke-width="1.75" class="inline-icon" />
            为防止敏感信息流向外部智能体，请先在确认脱敏页处理以下位置后再导出：
          </p>
          <ul class="leak-list">
            <li v-for="(item, idx) in result.leaks" :key="`${item.loc}-${item.char_start}-${idx}`">
              <span class="leak-loc">{{ item.section || item.loc }}</span>
              <span class="leak-label">{{ item.label }}</span>
              <span class="leak-snippet">{{ item.before }}<mark>{{ item.text }}</mark>{{ item.after }}</span>
            </li>
          </ul>
        </div>

        <div v-else v-loading="loading" class="preview-wrap">
          <div class="meta-bar">
            <span class="hint">仅含脱敏正文，不含原件、原始文件名与代号对照表</span>
            <span v-if="result" class="num-meta">共 {{ result.chars.toLocaleString() }} 字</span>
          </div>
          <pre class="preview-box">{{ result?.text || (loading ? '正在生成脱敏稿并执行出口复检…' : '') }}</pre>
        </div>

        <div class="foot-actions">
          <el-button :disabled="!canAct" :loading="acting" @click="onCopy">
            <Copy :size="15" :stroke-width="1.75" class="btn-icon" />一键复制
          </el-button>
          <el-button type="primary" :disabled="!canAct" :loading="acting" @click="onDownload">
            <Download :size="15" :stroke-width="1.75" class="btn-icon" />下载 {{ format === 'md' ? '.md' : '.txt' }}
          </el-button>
        </div>
      </el-tab-pane>

      <el-tab-pane label="外部回复本机还原" name="restore">
        <p class="hint restore-desc">
          将外部智能体返回的带代号文本（如 <code>[我方]</code>、<code>[客户_A]</code>、<code>[[ORG_1]]</code> 等）粘贴到下方，在本机按当前任务对照表还原为原文。内容仅在本机内存处理，不落库、不发外网。
        </p>

        <el-input
          v-model="externalText"
          type="textarea"
          :rows="6"
          :maxlength="200000"
          placeholder="粘贴外部智能体的回复内容…"
          aria-label="外部智能体回复内容"
        />

        <div class="restore-actions">
          <el-button :disabled="!externalText && !restored" @click="clearRestore">清空</el-button>
          <el-button type="primary" :disabled="!externalText.trim()" :loading="restoring" @click="onRestore">
            <RotateCcw :size="15" :stroke-width="1.75" class="btn-icon" />本机还原
          </el-button>
        </div>

        <SiNotice v-if="restoreError" type="error" :closable="false" :title="restoreError" class="notice" />

        <div v-if="restored" class="restore-result">
          <div class="meta-bar">
            <span class="restore-stat">
              已还原 <b class="num">{{ restored.restored_count }}</b> 处代号<template v-if="restored.date_shifted">（含平移日期还原）</template>
            </span>
            <el-button size="small" @click="onCopyRestored">
              <Copy :size="14" :stroke-width="1.75" class="btn-icon" />复制还原结果
            </el-button>
          </div>
          <SiNotice
            v-if="restored.unresolved_codes.length"
            type="info"
            :closable="false"
            :title="`另有 ${restored.unresolved_codes.length} 个代号未在当前任务对照表中唯一匹配：${restored.unresolved_codes.join('、')}`"
            class="notice"
          />
          <pre class="preview-box">{{ restored.text }}</pre>
        </div>
      </el-tab-pane>
    </el-tabs>
  </el-dialog>
</template>

<style scoped>
.controls {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 16px;
  margin-bottom: 12px;
}
.checks {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}
.notice {
  margin-bottom: 12px;
}
.meta-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 8px;
}
.num-meta {
  font: var(--si-font-caption);
  color: var(--si-ink-2);
  font-variant-numeric: tabular-nums;
}
.preview-box {
  margin: 0;
  padding: 14px 16px;
  max-height: 46vh;
  overflow-y: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  border: 1px solid var(--si-hair);
  border-radius: var(--si-radius-sm);
  background: var(--si-surface-2);
  color: var(--si-ink-1);
  font: var(--si-font-body);
  line-height: 1.65;
}
.foot-actions {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  margin-top: 14px;
}
.btn-icon {
  margin-right: 6px;
}
.inline-icon {
  vertical-align: -2px;
  margin-right: 4px;
  color: var(--si-warn-ink);
}
.blocked-box .hint {
  margin: 0 0 10px;
  color: var(--si-ink-2);
  font: var(--si-font-body);
}
.leak-list {
  margin: 0;
  padding: 0;
  list-style: none;
  max-height: 36vh;
  overflow-y: auto;
  border: 1px solid var(--si-hair);
  border-radius: var(--si-radius-sm);
}
.leak-list li {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--si-hair-soft);
  font: var(--si-font-caption);
}
.leak-list li:last-child {
  border-bottom: none;
}
.leak-loc {
  flex: none;
  color: var(--si-ink-3);
  font-variant-numeric: tabular-nums;
}
.leak-label {
  flex: none;
  color: var(--si-warn-ink);
  font-weight: 500;
}
.leak-snippet {
  color: var(--si-ink-2);
  overflow-wrap: anywhere;
}
.leak-snippet mark {
  background: var(--si-warn-soft);
  color: var(--si-ink-1);
  padding: 0 2px;
  border-radius: 3px;
}
.restore-desc {
  margin: 0 0 10px;
  color: var(--si-ink-2);
  font: var(--si-font-body);
}
.restore-desc code {
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--si-surface-2);
  color: var(--si-ink-1);
  font-size: 13px;
}
.restore-actions {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  margin: 10px 0 14px;
}
.restore-result {
  margin-top: 4px;
}
.restore-stat {
  color: var(--si-ink-2);
  font: var(--si-font-body);
}
.num {
  font-variant-numeric: tabular-nums;
  color: var(--si-ink-1);
}
</style>
