<script setup lang="ts">
import { computed, nextTick, ref, watch, onBeforeUnmount } from 'vue'
import { ApiError } from '@/api/http'
import { reportApi, type RevisionPreviewItem as Item, type RevisionPreviewResponse } from '@/api/report'
import { runsApi, type Finding } from '@/api/runs'
import type { TaskFile } from '@/api/tasks'
import { platform } from '@/platform'
import { withOriginal } from '@/utils/originals'
import { conflictWithChosen, receiptText, type RevisionBook } from '@/composables/useRevisionReceipt'
import SiNotice from '@/components/ui/SiNotice.vue'
import SiSegmented from '@/components/ui/SiSegmented.vue'

const props = defineProps<{
  book: RevisionBook; modelValue: boolean; runId: string; sessionId: string; originalFile?: TaskFile
  fileSeq: number; fileName?: string; initialFindingIds?: string[]
}>()
const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  locate: [locs: string[]]
  refresh: []
  updated: [finding: Finding]
}>()
const visible = computed({ get: () => props.modelValue, set: (v: boolean) => emit('update:modelValue', v) })
const mode = ref<'clean' | 'tracked'>('clean')
const modes = [{ value: 'clean', label: '清稿' }, { value: 'tracked', label: '保留本次修订痕迹' }]
const preview = ref<RevisionPreviewResponse | null>(null)
const phase = ref<'idle' | 'loading' | 'editing' | 'generating' | 'saving'>('idle')
const notice = ref<{ type: 'info' | 'warning' | 'error' | 'success'; title: string } | null>(null)
const manual = ref<Record<string, string>>({})
const editor = ref(''), text = ref(''), focusId = ref('')
const group = computed(() => props.book.groups.value.find(g => g.file.id === props.originalFile?.id))
const checkedScope = ref(''), checkedKey = ref('')
const blockedOnly = ref(false)
const stale = ref(false)
let version = 0
const chosen = computed(() => (preview.value?.items ?? []).filter(i => i.handling_status === 'adopted'))
const pending = computed(() => (preview.value?.items ?? []).filter(i => i.handling_status !== 'adopted'))
const conflict = (i: Item) => conflictWithChosen(i, chosen.value)
const blocked = computed(() => chosen.value.filter(i => !i.applicable || conflict(i)))
const writable = computed(() => chosen.value.length - blocked.value.length)
const matched = computed(() => !!preview.value && !!checkedScope.value && checkedScope.value === group.value?.scope)
const previous = computed(() => {
  const receipt = group.value?.receipt
  return matched.value && receipt?.mode === mode.value && receipt.check.key === checkedKey.value ? receiptText(receipt) : ''
})
const ready = computed(() => matched.value && writable.value > 0 && !editor.value && phase.value === 'idle')
const available = computed(() => ready.value && !blocked.value.length)
const showBlocked = computed(() => blockedOnly.value && blocked.value.length > 0)
const busy = computed(() => phase.value !== 'idle')
const sections = computed(() => showBlocked.value ? [{ name: '需核对', list: blocked.value, added: true }] : [
  { name: '工作稿中的修改', list: chosen.value, added: true },
  { name: '其他建议', list: pending.value, added: false },
])
function locate(i: Item) {
  if (busy.value || !i.loc || !matched.value) return
  visible.value = false
  emit('locate', [i.loc])
}
const saveLabel = computed(() => mode.value === 'tracked'
  ? (platform.isDesktop ? '另存带修订痕迹的 Word' : '下载带修订痕迹的 Word')
  : (platform.isDesktop ? '另存 Word 清稿' : '下载 Word 清稿'))
function problem(e: unknown, fallback: string) {
  return e instanceof Error ? e.message : fallback
}
async function load(epoch: number) {
  const rid = props.runId, file = props.originalFile, sid = props.sessionId, seq = props.fileSeq
  const current = group.value
  if (!current) throw new Error('没有该文件的导出权限，或本轮文件已变化。')
  const res = await withOriginal(sid, file, () => reportApi.previewRevisions(rid, { file_seq: seq, overrides: manual.value }))
  if (epoch !== version) return null
  if (res.run_id !== rid || res.file_seq !== seq) throw new Error('文件或轮次不匹配，请重新打开工作稿')
  try {
    checkedKey.value = props.book.inspect(current, res, manual.value).key
  } catch (e) {
    props.book.invalidate(current.scope)
    stale.value = true
    throw e
  }
  checkedScope.value = current.scope
  preview.value = res
  return res
}
async function change(i: Item, add: boolean, epoch = version) {
  if (add && (!i.applicable || conflict(i))) {
    notice.value = { type: 'warning', title: i.reason_text || '与已采纳条文重叠。请先撤销冲突项，未应用本条。' }
    return
  }
  phase.value = 'editing'
  const updated = await runsApi.patchFinding(i.finding_id, { handling_status: add ? 'adopted' : 'pending' })
  if (epoch !== version) return
  emit('updated', updated)
  await nextTick()
  if (epoch !== version) return
  if (!await load(epoch)) return
  const item = preview.value?.items.find(item => item.finding_id === i.finding_id)
  if (!item || (add && (!item.applicable || conflict(item) || item.handling_status !== 'adopted'))) {
    notice.value = { type: 'warning', title: '审核意见已变化，请核对本次工作稿；尚未保存文件。' }
  } else {
    notice.value = { type: 'info', title: add ? '已应用到工作稿，尚未保存到本机。' : '已撤销本条修改，原文保持不变。' }
  }
}
async function handle(i: Item, add: boolean) {
  if (busy.value) return
  const epoch = version
  try { await change(i, add, epoch) }
  catch (e) { if (epoch === version) { preview.value = null; notice.value = { type: 'error', title: problem(e, '未能核对工作稿，请刷新后重试') } } }
  finally { if (epoch === version) phase.value = 'idle' }
}
async function refresh() {
  const epoch = ++version
  phase.value = 'loading'; notice.value = null; preview.value = null; stale.value = false
  try {
    await load(epoch)
  } catch (e) {
    if (epoch !== version) return
    if (e instanceof ApiError && e.code === 'ORIGINAL_ACTION_REQUIRED') visible.value = false
    else { preview.value = null; notice.value = { type: 'error', title: problem(e, '无法读取工作稿，请重试') } }
  } finally { if (epoch === version) phase.value = 'idle' }
}
watch([() => props.modelValue, () => props.runId, () => props.fileSeq, () => props.sessionId,
  () => props.originalFile?.id, () => props.originalFile?.sha256, () => group.value?.ownerId,
  () => props.initialFindingIds?.join(',')], () => {
  version++; phase.value = 'idle'; preview.value = null; notice.value = null
  manual.value = {}; editor.value = ''; text.value = ''; mode.value = 'clean'
  focusId.value = props.initialFindingIds?.[0] ?? ''
  blockedOnly.value = !!focusId.value && !!group.value?.check?.blocked.includes(focusId.value)
  if (visible.value) void refresh()
}, { immediate: true, flush: 'post' })
onBeforeUnmount(() => { version++ })
async function recheck(id: string) {
  if (!text.value.trim() || busy.value) return
  const hadPrevious = Object.hasOwn(manual.value, id)
  const previousValue = manual.value[id]
  manual.value[id] = text.value.trim()
  editor.value = ''
  const epoch = version + 1
  await refresh()
  if (epoch !== version) return
  if (!preview.value) {
    // 复检失败时回滚本次手工覆盖，避免弹窗清掉卡片后持续带着坏输入卡死重试。
    if (hadPrevious && previousValue !== undefined) manual.value[id] = previousValue
    else delete manual.value[id]
    return
  }
  if (!preview.value.items.find(i => i.finding_id === id)?.applicable) return
  notice.value = { type: 'info', title: '本次工作稿的文字已通过复检。关闭窗口后需重新核对人工调整。' }
}
async function save(partial = false) {
  const snap = preview.value, current = group.value
  if (!snap || !current || !ready.value || (partial ? mode.value !== 'clean' || !blocked.value.length : !available.value)) return
  const epoch = version
  let generated = false
  phase.value = 'generating'; notice.value = null
  try {
    const receipt = await props.book.generate(current, snap, mode.value, partial, manual.value, () => epoch === version, () => {
      generated = true
      phase.value = 'saving'
      notice.value = { type: 'info', title: platform.isDesktop
        ? '公司服务器已生成，正在选择保存位置…' : '公司服务器已生成，正在发起浏览器下载…' }
    })
    if (epoch !== version) return
    notice.value = { type: receipt.result === 'cancelled' ? 'warning' : 'info', title: receiptText(receipt) }
  } catch (e) {
    if (epoch !== version) return
    if (e instanceof ApiError && e.code === 'ORIGINAL_ACTION_REQUIRED') visible.value = false
    else {
      const prefix = generated ? '公司服务器已生成，本机未确认保存：' : ''
      notice.value = { type: 'error', title: prefix + problem(e, '操作失败，请重试') }
      if (e instanceof ApiError && (e.status === 409 || e.status === 404)) {
        props.book.invalidate(current.scope)
        stale.value = e.code === 'DRAFT_CHANGED'
        preview.value = null
      }
    }
  } finally { if (epoch === version) phase.value = 'idle' }
}
</script>

<template>
  <el-dialog v-model="visible" class="revision-dialog" :title="'合同工作稿 · ' + (fileName || '送审文件')" width="min(780px, 94vw)" top="6vh"
    :close-on-click-modal="!busy" :close-on-press-escape="!busy" :show-close="!busy" destroy-on-close>
    <div class="draft">
      <p class="intro">核对本次修改，可选择清稿或保留本次修订痕迹。送审原件不改，不再次发送给外部 AI。</p>
      <SiNotice v-if="notice" :type="notice.type" :title="notice.title" :closable="false" role="status" />
      <p v-else-if="previous && !busy" class="intro" role="status">上次：{{ previous }}</p>
      <p v-if="phase === 'loading'" aria-live="polite">正在核对原件与已采纳条文…</p>
      <el-button v-if="!busy && (stale || (preview && !matched))" @click="visible = false; emit('refresh')">重新读取意见</el-button>
      <el-button v-else-if="!preview && !busy" @click="refresh()">重新读取工作稿</el-button>
      <template v-if="matched">
        <div class="summary">
          <strong>已采纳 {{ chosen.length }} 处 · 可写入 {{ writable }} 处</strong>
          <el-button v-if="blocked.length" text class="warn" :disabled="busy || !!editor" :aria-pressed="showBlocked"
            @click="blockedOnly = !showBlocked">{{ showBlocked ? '查看全部' : blocked.length + ' 处需核对' }}</el-button>
        </div>
        <p v-if="blocked.length" class="warn">{{ writable && mode === 'clean'
          ? '请先核对受阻条文再完整保存。也可以只生成可写部分，另 ' + blocked.length + ' 处不会写入。'
          : '请先核对或撤销受阻的采纳，再保存完整工作稿。' }}</p>
        <div class="scroll" :key="String(showBlocked)">
          <template v-for="group in sections" :key="group.name">
            <details v-if="group.list.length" :open="group.added || !chosen.length || group.list.some(i => i.finding_id === focusId)">
              <summary>{{ group.name }} · {{ group.list.length }}</summary>
              <article v-for="i in group.list" :key="i.finding_id" :class="{ active: group.added }">
                <header><strong>{{ i.title }}</strong><small>{{ i.location || i.loc }}</small></header>
                <div class="changes" v-if="i.quote || i.replacement">
                  <div v-if="i.quote"><small>送审原文</small><span>{{ i.context_before }}</span><del>{{ i.quote }}</del><span>{{ i.context_after }}</span></div>
                  <div v-if="i.replacement"><small>{{ group.added && i.applicable && !conflict(i) ? '工作稿' : '建议改为' }}</small><span>{{ i.context_before }}</span><ins>{{ i.replacement }}</ins><span>{{ i.context_after }}</span></div>
                </div>
                <p v-if="i.reason_text || conflict(i)" class="warn">{{ i.reason_text || '与已选条文重叠，请先撤销其中一条。' }}</p>
                <p v-else-if="i.warnings.length" class="warn">{{ i.warnings.includes('SHORT_QUOTE') ? '原文引用较短，请核对替换范围。' : '改写较长，请核对条文含义。' }}</p>
                <div v-if="editor === i.finding_id" class="manual">
                  <el-input v-model="text" type="textarea" :rows="3" maxlength="4000" aria-label="核对后的条文" />
                  <el-button size="small" :disabled="busy || !text.trim()" @click="recheck(i.finding_id)">复检条文</el-button>
                  <el-button size="small" text @click="editor = ''">取消编辑</el-button>
                </div>
                <div class="actions">
                  <el-button v-if="i.loc" size="small" text :disabled="busy || !!editor" @click="locate(i)">查看原文位置</el-button>
                  <el-button v-if="i.editable_for_marks && editor !== i.finding_id" size="small" text :disabled="busy" @click="editor = i.finding_id; text = i.replacement || ''">核对未还原文字</el-button>
                  <el-button v-if="group.added" size="small" text :disabled="busy" @click="handle(i, false)">撤销本条采纳</el-button>
                  <el-button v-else size="small" :disabled="busy || !i.applicable || conflict(i)" @click="handle(i, true)">采纳并应用</el-button>
                </div>
              </article>
            </details>
          </template>
          <p v-if="!chosen.length" class="intro">尚未加入修改。请选择要应用的条文；未采纳或已忽略的内容不会写入。</p>
        </div>
        <div class="format"><span>保存格式</span><SiSegmented :model-value="mode" :options="modes.map(option => ({ ...option, disabled: busy }))" ariaLabel="保存格式" @update:model-value="v => { if (!busy) mode = v === 'tracked' ? 'tracked' : 'clean' }" /></div>
        <p class="intro">清稿只落实本次采纳，不会接受别人原有的修订。{{ platform.isDesktop ? '在这里另存时，可自行选择位置。' : '在这里导出时，由浏览器下载。' }}</p>
      </template>
    </div>
    <template #footer>
      <el-button :disabled="busy" @click="visible = false">关闭</el-button>
      <el-button v-if="matched && blocked.length && writable && mode === 'clean'" type="primary"
        :disabled="!ready" @click="save(true)">{{ platform.isDesktop ? '仅另存' : '仅下载' }}可写的 {{ writable }} 处</el-button>
      <el-button :type="blocked.length ? 'default' : 'primary'" :disabled="!available" :loading="phase === 'generating' || phase === 'saving'" @click="save(false)">{{ saveLabel }}（{{ chosen.length }} 处）</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
:global(.el-dialog.revision-dialog) { display: flex; flex-direction: column; max-height: 88vh; overflow-wrap: anywhere; }
:global(.revision-dialog .el-dialog__body) { display: flex; flex-direction: column; min-height: 0; overflow: auto; }
:global(.revision-dialog .el-dialog__footer) { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 8px; }
:global(.revision-dialog .el-dialog__footer .el-button) { margin: 0; }
.draft { display: flex; flex-direction: column; min-height: 0; gap: 12px; color: var(--si-ink-2); }
.draft > :not(.scroll) { flex: none; }
p.warn { margin: 0; }
.intro { margin: 0; color: var(--si-ink-3); font: var(--si-font-body); }
.summary, .format, header, .actions { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; }
.summary, .format { border-top: 1px solid var(--si-hair-faint); padding-top: 12px; }
.summary strong, header strong { color: var(--si-ink-1); }
.scroll { min-height: 118px; max-height: 49vh; overflow: auto; }
summary { cursor: pointer; color: var(--si-ink-2); font: var(--si-font-label); padding: 8px 0; }
article { border: 1px solid var(--si-hair); border-radius: var(--si-radius-card); padding: 12px; margin-bottom: 8px; }
article.active { border-color: var(--si-brand-line); }
header { justify-content: space-between; }
small { font: var(--si-font-caption); color: var(--si-ink-3); }
.changes { display: grid; gap: 6px; margin: 8px 0; font: var(--si-font-reading); overflow-wrap: anywhere; }
.changes small { display: inline-block; min-width: 5em; padding-right: 6px; }
.changes span { color: var(--si-ink-3); }
del, ins { padding: 1px 3px; border-radius: 3px; }
del { color: var(--si-danger-ink); background: var(--si-danger-soft); }
ins { color: var(--si-blue-ink); background: var(--si-blue-tint); text-decoration: none; }
.warn { color: var(--si-warn-ink); font: var(--si-font-body); }
.actions { justify-content: flex-end; }
.manual { display: flex; flex-wrap: wrap; gap: 8px; }
</style>
