<script setup lang="ts">
import { withOriginal } from '@/utils/originals'
import type { TaskFile } from '@/api/tasks'
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { AlertTriangle, CheckCircle2, FileDiff, RefreshCw, Sparkle } from '@lucide/vue'
import { ApiError } from '@/api/http'
import {
  reportApi,
  type RevisionPreviewItem,
  type RevisionPreviewResponse,
} from '@/api/report'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import { severityLabel } from '@/utils/labels'
import { saveBlob } from '@/utils/save'

const props = defineProps<{
  modelValue: boolean
  runId: string
  sessionId: string
  originalFile?: TaskFile
  fileSeq: number
  fileName?: string
  initialFindingIds?: string[]
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  saved: [payload: { applied: number; skipped: number; filename: string }]
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const loading = ref(false)
const loadError = ref('')
const preview = ref<RevisionPreviewResponse | null>(null)
const selectedIds = ref<string[]>([])
const overrides = ref<Record<string, string>>({})
const editingId = ref('')
const editDraft = ref('')
const recheckingId = ref('')

// 严格区分“服务端生成中” -> “服务端已生成，等待当前电脑保存” -> “取消/失败”
const phase = ref<'idle' | 'generating' | 'saving'>('idle')
const phaseNotice = ref<{ type: 'info' | 'warning' | 'error'; title: string } | null>(null)

const WARNING_LABELS: Record<string, string> = {
  SHORT_QUOTE: '原文引用较短，请核对上下文替换范围',
  LARGE_EXPANSION: '建议条文较原文大幅扩写，请核对衔接',
}

const SOURCE_LABELS: Record<string, string> = {
  discussed: '讨论修改稿',
  suggested: 'AI 建议条文',
  override: '已人工核对修正',
}

const items = computed(() => preview.value?.items ?? [])
const applicableItems = computed(() => items.value.filter(it => it.applicable))
const skippedItems = computed(() => items.value.filter(it => !it.applicable))
const selectedSet = computed(() => new Set(selectedIds.value))

// 检查当前已勾选集合内部是否存在同段落重叠冲突
const activeConflicts = computed(() => {
  const chosen = selectedSet.value
  const pairs: Array<{ a: RevisionPreviewItem; b: RevisionPreviewItem }> = []
  const seen = new Set<string>()
  const byId = new Map(items.value.map(it => [it.finding_id, it]))
  for (const it of applicableItems.value) {
    if (!chosen.has(it.finding_id)) continue
    for (const cid of it.conflict_with) {
      if (!chosen.has(cid)) continue
      const key = [it.finding_id, cid].sort().join(':')
      if (seen.has(key)) continue
      seen.add(key)
      const other = byId.get(cid)
      if (other) pairs.push({ a: it, b: other })
    }
  }
  return pairs
})

const canGenerate = computed(() =>
  !loading.value
  && phase.value === 'idle'
  && !!preview.value
  && selectedIds.value.length > 0
  && activeConflicts.value.length === 0,
)

function hasActiveConflict(item: RevisionPreviewItem): boolean {
  if (!selectedSet.value.has(item.finding_id)) return false
  return item.conflict_with.some(cid => selectedSet.value.has(cid))
}

function toggleSelect(id: string) {
  const cur = new Set(selectedIds.value)
  if (cur.has(id)) cur.delete(id)
  else cur.add(id)
  selectedIds.value = [...cur]
}

function selectAllSafe() {
  const picked: string[] = []
  const pickedSet = new Set<string>()
  for (const it of applicableItems.value) {
    if (it.conflict_with.some(cid => pickedSet.has(cid))) continue
    picked.push(it.finding_id)
    pickedSet.add(it.finding_id)
  }
  selectedIds.value = picked
}

function clearSelection() {
  selectedIds.value = []
}

async function fetchPreview(keepSelection = false) {
  if (!props.runId || !props.fileSeq) return
  loading.value = true
  loadError.value = ''
  phaseNotice.value = null
  try {
    const res = await withOriginal(props.sessionId, props.originalFile, () => reportApi.previewRevisions(props.runId, {
      file_seq: props.fileSeq,
      finding_ids: props.initialFindingIds?.length ? props.initialFindingIds : undefined,
      overrides: Object.keys(overrides.value).length ? overrides.value : undefined,
    }))
    preview.value = res
    if (!keepSelection) {
      if (props.initialFindingIds?.length) {
        selectedIds.value = res.items.filter(it => it.applicable).map(it => it.finding_id)
      } else {
        const defaults = res.items.filter(it => it.default_selected).map(it => it.finding_id)
        if (defaults.length) {
          selectedIds.value = defaults
        } else {
          // 没有已采纳项时，默认选中无冲突的可应用项，减少点击成本，仍需用户明确点击生成
          selectAllSafe()
        }
      }
    } else {
      const validIds = new Set(res.items.filter(it => it.applicable).map(it => it.finding_id))
      selectedIds.value = selectedIds.value.filter(id => validIds.has(id))
    }
  } catch (e) {
    if (e instanceof ApiError && e.code === 'ORIGINAL_ACTION_REQUIRED') visible.value = false
    loadError.value = e instanceof ApiError ? e.message : '加载修订预览失败，请稍后重试'
  } finally {
    loading.value = false
  }
}

watch(() => [props.modelValue, props.runId, props.fileSeq, props.initialFindingIds?.join(',') ?? ''], ([open]) => {
  if (!open) {
    editingId.value = ''
    editDraft.value = ''
    phase.value = 'idle'
    phaseNotice.value = null
    return
  }
  overrides.value = {}
  selectedIds.value = []
  preview.value = null
  void fetchPreview(false)
})

function startEdit(item: RevisionPreviewItem) {
  editingId.value = item.finding_id
  editDraft.value = overrides.value[item.finding_id] ?? item.replacement ?? ''
}

function cancelEdit() {
  editingId.value = ''
  editDraft.value = ''
}

async function applyEditRecheck(item: RevisionPreviewItem) {
  const text = editDraft.value.trim()
  if (!text) {
    ElMessage.warning('请输入核对后的建议条文')
    return
  }
  recheckingId.value = item.finding_id
  overrides.value = { ...overrides.value, [item.finding_id]: text }
  try {
    await fetchPreview(true)
    const updated = preview.value?.items.find(it => it.finding_id === item.finding_id)
    if (updated?.applicable) {
      editingId.value = ''
      editDraft.value = ''
      if (!selectedIds.value.includes(item.finding_id) && !updated.conflict_with.some(cid => selectedSet.value.has(cid))) {
        selectedIds.value = [...selectedIds.value, item.finding_id]
      }
      ElMessage.success('服务端复检通过，已可勾选应用')
    } else {
      ElMessage.warning(updated?.reason_text || '复检未通过，请继续核对')
    }
  } finally {
    recheckingId.value = ''
  }
}

async function onGenerate() {
  if (!canGenerate.value || !preview.value) return
  phaseNotice.value = null
  phase.value = 'generating'
  let generated: Awaited<ReturnType<typeof reportApi.generateRevisions>>
  try {
    const snapshot = preview.value
    generated = await withOriginal(props.sessionId, props.originalFile, () => reportApi.generateRevisions(props.runId, {
      file_seq: snapshot.file_seq,
      file_sha256: snapshot.file_sha256,
      items: selectedIds.value.map(id => ({
        finding_id: id,
        text: overrides.value[id] ?? null,
      })),
    }))
  } catch (e) {
    phase.value = 'idle'
    if (e instanceof ApiError && e.code === 'ORIGINAL_ACTION_REQUIRED') visible.value = false
    phaseNotice.value = {
      type: 'error',
      title: e instanceof ApiError ? e.message : '公司服务器生成修订版失败，请稍后重试',
    }
    return
  }

  // 第一阶段完成：服务端已生成；进入第二阶段：保存到当前电脑
  phase.value = 'saving'
  phaseNotice.value = {
    type: 'info',
    title: `公司服务器已生成修订版（应用 ${generated.applied} 处），正在保存到当前电脑…`,
  }
  try {
    const saveResult = await saveBlob(generated.blob, generated.filename)
    if (saveResult === 'cancelled') {
      phaseNotice.value = {
        type: 'warning',
        title: `公司服务器已生成修订版（应用 ${generated.applied} 处），但你取消了保存到当前电脑，文件尚未落盘。`,
      }
      return
    }
    if (saveResult === 'downloaded') {
      ElMessage.success(`修订版已开始下载（应用 ${generated.applied} 处）`)
    }
    if (saveResult === 'saved') emit('saved', { applied: generated.applied, skipped: generated.skipped, filename: generated.filename })
    visible.value = false
  } catch (e) {
    phaseNotice.value = {
      type: 'error',
      title: `修订版已在公司服务器生成，但保存到当前电脑失败：${e instanceof Error ? e.message : '未知错误'}`,
    }
  } finally {
    phase.value = 'idle'
  }
}
</script>

<template>
  <el-dialog
    v-model="visible"
    :title="`生成 DOCX 修订版${fileName ? ` · ${fileName}` : ''}`"
    width="760px"
    top="6vh"
    :close-on-click-modal="phase === 'idle'"
    :close-on-press-escape="phase === 'idle'"
    class="rev-dialog"
    destroy-on-close
  >
    <div class="rev-body">
      <div class="rev-banner">
        <FileDiff :size="16" :stroke-width="1.75" class="banner-icon" />
        <p class="banner-text">
          由公司服务器在内存中生成带 Word 原生修订痕迹的新副本（作者：商衡SI），<strong>不修改原件</strong>。副本含原件正文和还原后的修订，不再次发送给外部 AI。保存至当前电脑后，可在 Word / WPS 中逐条接受或拒绝。
        </p>
      </div>

      <SiNotice v-if="loadError" type="error" :closable="false" :title="loadError" />
      <SiNotice v-if="phaseNotice" :type="phaseNotice.type" :closable="false" :title="phaseNotice.title" />

      <div v-if="loading" class="rev-loading">正在由公司服务器校验原件定位与修订条目…</div>

      <template v-else-if="preview">
        <div class="rev-toolbar">
          <div class="rev-summary">
            <span class="sum-chip sum-chip--ok">可应用 <b class="num">{{ applicableItems.length }}</b></span>
            <span v-if="skippedItems.length" class="sum-chip sum-chip--skip">不可自动应用 <b class="num">{{ skippedItems.length }}</b></span>
            <span class="sum-chip sum-chip--picked">已勾选 <b class="num">{{ selectedIds.length }}</b></span>
          </div>
          <div class="rev-actions">
            <el-button size="small" text :disabled="!applicableItems.length || phase !== 'idle'" @click="selectAllSafe">全选无冲突项</el-button>
            <el-button size="small" text :disabled="!selectedIds.length || phase !== 'idle'" @click="clearSelection">清空</el-button>
            <el-button size="small" text :disabled="phase !== 'idle'" @click="fetchPreview(true)">
              <RefreshCw :size="13" :stroke-width="1.75" />刷新预检
            </el-button>
          </div>
        </div>

        <SiNotice
          v-if="activeConflicts.length"
          type="warning"
          :closable="false"
          :title="`已勾选条目中存在 ${activeConflicts.length} 组同段落范围重叠冲突，请取消其中一项或先讨论合并后再生成`"
        />

        <div class="rev-list">
          <section v-if="applicableItems.length" class="rev-group">
            <h4 class="group-title">
              <span>可自动应用的修改建议</span>
              <span class="ai-pill"><Sparkle :size="12" :stroke-width="2" />AI 建议 · 请核实</span>
            </h4>
            <article
              v-for="item in applicableItems"
              :key="item.finding_id"
              class="rev-card"
              :class="{
                'is-selected': selectedSet.has(item.finding_id),
                'is-conflict': hasActiveConflict(item),
              }"
            >
              <header class="card-head">
                <el-checkbox
                  :model-value="selectedSet.has(item.finding_id)"
                  :disabled="phase !== 'idle'"
                  @update:model-value="toggleSelect(item.finding_id)"
                >
                  <span class="seq num">#{{ String(item.seq).padStart(2, '0') }}</span>
                  <span class="card-title">{{ item.title }}</span>
                </el-checkbox>
                <div class="card-tags">
                  <SiBadge :tone="item.severity === 'high' ? 'danger' : item.severity === 'medium' ? 'warning' : 'info'" plain>
                    {{ severityLabel(item.severity) }}
                  </SiBadge>
                  <SiBadge v-if="item.handling_status === 'adopted'" tone="success" plain>已采纳</SiBadge>
                  <span v-if="SOURCE_LABELS[item.text_source]" class="src-tag">{{ SOURCE_LABELS[item.text_source] }}</span>
                </div>
              </header>

              <div v-if="item.location" class="card-loc">{{ item.location }}</div>

              <div class="diff-box">
                <span v-if="item.context_before" class="ctx">{{ item.context_before }}</span>
                <del class="diff-del">{{ item.quote }}</del>
                <ins class="diff-ins">{{ item.replacement }}</ins>
                <span v-if="item.context_after" class="ctx">{{ item.context_after }}</span>
              </div>

              <div v-if="item.warnings.length || hasActiveConflict(item)" class="card-warns">
                <span v-if="hasActiveConflict(item)" class="warn-chip">
                  <AlertTriangle :size="13" :stroke-width="2" />与同段落另一已选条目范围重叠，请择一取消
                </span>
                <span v-for="w in item.warnings" :key="w" class="warn-chip">
                  <AlertTriangle :size="13" :stroke-width="2" />{{ WARNING_LABELS[w] ?? w }}
                </span>
              </div>
            </article>
          </section>

          <section v-if="skippedItems.length" class="rev-group rev-group--skip">
            <h4 class="group-title">
              <span>不可自动应用（系统已确定性跳过，不猜改）</span>
            </h4>
            <article v-for="item in skippedItems" :key="item.finding_id" class="rev-card rev-card--skip">
              <header class="card-head">
                <div class="skip-left">
                  <span class="seq num">#{{ String(item.seq).padStart(2, '0') }}</span>
                  <span class="card-title">{{ item.title }}</span>
                </div>
                <SiBadge tone="warning" plain>{{ item.reason_code }}</SiBadge>
              </header>
              <p class="skip-reason">{{ item.reason_text }}</p>

              <!-- UNRESOLVED_MARKS 支持人工核对修正后经服务端复检放行 -->
              <template v-if="item.editable_for_marks">
                <div v-if="editingId === item.finding_id" class="override-box">
                  <el-input
                    v-model="editDraft"
                    type="textarea"
                    :rows="3"
                    maxlength="4000"
                    placeholder="请将未还原代号或待核对内容修正为最终合同条文（单段不含换行）"
                  />
                  <div class="override-actions">
                    <el-button size="small" type="primary" :loading="recheckingId === item.finding_id" @click="applyEditRecheck(item)">
                      <CheckCircle2 :size="14" :stroke-width="1.75" />服务端复检
                    </el-button>
                    <el-button size="small" text @click="cancelEdit">取消</el-button>
                  </div>
                </div>
                <div v-else class="override-trigger">
                  <el-button size="small" link type="primary" @click="startEdit(item)">核对并修正建议条文</el-button>
                </div>
              </template>
            </article>
          </section>

          <div v-if="!items.length" class="rev-empty">本轮该文件没有待应用的审核建议。</div>
        </div>
      </template>
    </div>

    <template #footer>
      <div class="rev-footer">
        <span v-if="preview" class="output-name" :title="preview.output_filename">
          输出文件：{{ preview.output_filename }}
        </span>
        <div class="footer-btns">
          <el-button :disabled="phase !== 'idle'" @click="visible = false">取消</el-button>
          <el-button type="primary" :disabled="!canGenerate" :loading="phase !== 'idle'" @click="onGenerate">
            {{ phase === 'generating' ? '公司服务器生成中…' : phase === 'saving' ? '正在保存到当前电脑…' : `生成并保存修订版（${selectedIds.length} 处）` }}
          </el-button>
        </div>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.rev-body { display: flex; flex-direction: column; gap: 12px; }
.rev-banner { display: flex; align-items: flex-start; gap: 10px; padding: 10px 14px; border: 1px solid var(--si-brand-line); border-radius: var(--si-radius-md); background: var(--si-zone-l); color: var(--si-ink-2); font: var(--si-font-meta); }
.banner-icon { flex: none; margin-top: 2px; color: var(--si-brand-2); }
.banner-text { margin: 0; line-height: 1.55; }
.banner-text strong { color: var(--si-ink-1); font-weight: 600; }
.rev-loading, .rev-empty { padding: 28px 16px; text-align: center; color: var(--si-ink-3); font: var(--si-font-body); }
.rev-toolbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; padding-bottom: 4px; border-bottom: 1px solid var(--si-hair-faint); }
.rev-summary { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.sum-chip { display: inline-flex; align-items: center; gap: 4px; height: 24px; padding: 0 10px; border-radius: var(--si-radius-badge); font: var(--si-font-badge); }
.sum-chip--ok { background: var(--si-blue-tint); color: var(--si-blue-ink); }
.sum-chip--skip { background: var(--si-warn-soft); color: var(--si-warn-ink); }
.sum-chip--picked { background: var(--si-surface-2); color: var(--si-ink-1); }
.rev-actions { display: flex; align-items: center; gap: 4px; }
.rev-actions :deep(.el-button > span) { gap: 4px; }
.rev-list { max-height: 52vh; overflow-y: auto; display: flex; flex-direction: column; gap: 16px; padding-right: 4px; }
.rev-group { display: flex; flex-direction: column; gap: 10px; }
.group-title { display: flex; align-items: center; justify-content: space-between; margin: 0; color: var(--si-ink-2); font: var(--si-font-label); }
.ai-pill { display: inline-flex; align-items: center; gap: 4px; height: 22px; padding: 0 8px; border-radius: var(--si-radius-badge); background: var(--si-ai-soft); color: var(--si-ai-ink); font: var(--si-font-badge); }
.ai-pill svg { color: var(--si-ai); }
.rev-card { display: flex; flex-direction: column; gap: 8px; padding: 12px 14px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-card); background: var(--si-surface-1); transition: border-color var(--si-d2) var(--si-ease-out); }
.rev-card.is-selected { border-color: var(--si-brand-2); box-shadow: 0 0 0 2px var(--si-ring); }
.rev-card.is-conflict { border-color: var(--si-warn); box-shadow: 0 0 0 2px var(--si-warn-soft); }
.rev-card--skip { background: var(--si-card-2); border-color: var(--si-hair-faint); }
.card-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; }
.card-head :deep(.el-checkbox) { height: auto; align-items: flex-start; white-space: normal; }
.card-head :deep(.el-checkbox__input) { margin-top: 3px; }
.card-head :deep(.el-checkbox__label) { display: inline-flex; align-items: baseline; gap: 6px; line-height: 1.45; color: var(--si-ink-1); font: var(--si-font-label); }
.skip-left { display: inline-flex; align-items: baseline; gap: 6px; color: var(--si-ink-2); font: var(--si-font-label); }
.seq { color: var(--si-ink-4); font: var(--si-font-code-sm); }
.card-title { color: var(--si-ink-1); font-weight: 600; overflow-wrap: anywhere; }
.card-tags { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; flex: none; }
.src-tag { display: inline-flex; align-items: center; height: 22px; padding: 0 8px; border-radius: var(--si-radius-badge); background: var(--si-ai-soft); color: var(--si-ai-ink); font: var(--si-font-badge); }
.card-loc { color: var(--si-ink-3); font: var(--si-font-caption); }
.diff-box { padding: 10px 12px; border: 1px solid var(--si-hair-faint); border-radius: var(--si-radius-md); background: var(--si-card-2); font: var(--si-font-reading); line-height: 1.75; overflow-wrap: anywhere; }
.ctx { color: var(--si-ink-3); }
.diff-del { padding: 1px 4px; border-radius: 4px; background: var(--si-danger-soft); color: var(--si-danger-ink); text-decoration: line-through; }
.diff-ins { margin-left: 3px; padding: 1px 4px; border-radius: 4px; background: var(--si-blue-tint); color: var(--si-blue-ink); text-decoration: none; font-weight: 500; }
.card-warns { display: flex; flex-wrap: wrap; gap: 6px; }
.warn-chip { display: inline-flex; align-items: center; gap: 4px; padding: 3px 8px; border-radius: var(--si-radius-sm); background: var(--si-warn-soft); color: var(--si-warn-ink); font: var(--si-font-caption); }
.skip-reason { margin: 0; color: var(--si-ink-3); font: var(--si-font-meta); }
.override-box { display: flex; flex-direction: column; gap: 8px; }
.override-actions { display: flex; align-items: center; gap: 6px; }
.override-actions :deep(.el-button > span) { gap: 4px; }
.override-trigger { display: flex; }
.rev-footer { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.output-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; text-align: left; color: var(--si-ink-3); font: var(--si-font-caption); }
.footer-btns { display: flex; align-items: center; gap: 8px; flex: none; }
</style>
