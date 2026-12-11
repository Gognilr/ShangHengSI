<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ApiError } from '@/api/http'
import { reportApi } from '@/api/report'
import type { Finding } from '@/api/runs'
import type { TaskFile } from '@/api/tasks'
import { platform } from '@/platform'
import { useAuthStore } from '@/stores/auth'
import { withOriginal } from '@/utils/originals'
import { saveBlob } from '@/utils/save'

const props = defineProps<{
  runId: string
  sessionId: string
  files: TaskFile[]
  findings: Finding[]
  target: (finding: Finding) => number | undefined
}>()
const emit = defineEmits<{ details: [seq: number]; saved: []; refresh: [] }>()
const auth = useAuthStore()
const beside = ref(true)
const busy = ref(false)
const selected = ref<number>()
const saved = ref<Record<number, string>>({})
const notice = ref(''), stale = ref(false)
let active = true
onBeforeUnmount(() => { active = false })

const groups = computed(() => props.files.flatMap(file => {
  const findings = props.findings.filter(f => f.handling_status === 'adopted' && f.carry !== 'resolved' && props.target(f) === file.seq)
  if (!findings.length) return []
  const signature = JSON.stringify(findings.map(f => [f.id, f.use_discussed, f.suggested_text, f.discussed_text]))
  return [{ file, ids: findings.map(f => f.id), count: findings.length, signature, dirty: saved.value[file.seq] !== signature }]
}))
const current = computed(() => groups.value.find(group => group.file.seq === selected.value)
  ?? groups.value.find(group => group.dirty) ?? groups.value[0])
watch([() => props.runId, () => props.sessionId, () => current.value?.file.id, () => auth.user?.id], () => { notice.value = ''; stale.value = false })

async function save() {
  const group = current.value
  if (!group || busy.value) return
  const { file, signature } = group
  const { runId, sessionId } = props
  const ownerId = auth.user?.id
  const stillCurrent = () => active && auth.user?.id === ownerId && props.runId === runId && props.sessionId === sessionId
  const unchanged = () => current.value?.file.id === file.id && current.value.signature === signature
  const useBeside = platform.isDesktop && beside.value
  let generated = false
  busy.value = true
  stale.value = false
  notice.value = ''
  try {
    const preview = await withOriginal(sessionId, file, () => reportApi.previewRevisions(runId, { file_seq: file.seq }))
    if (!stillCurrent()) return
    if (preview.run_id !== runId || preview.file_seq !== file.seq) throw new Error('轮次或文件已变化，请重新保存。')
    const adopted = preview.items.filter(item => item.handling_status === 'adopted')
    const eligible = new Set(adopted.filter(item => item.applicable).map(item => item.finding_id))
    if (!unchanged() || adopted.length !== group.ids.length || adopted.some(i => !group.ids.includes(i.finding_id))) {
      stale.value = true
      notice.value = '当前意见列表和服务器的采纳状态不一致，请重新读取意见再核对；未输出文件。'
      return
    }
    const items = adopted.map(item => ({ finding_id: item.finding_id, preview_token: item.preview_token }))
    const applicable = adopted.filter(i => eligible.has(i.finding_id) && !i.conflict_with.some(id => eligible.has(id))).length
    const skipped = items.length - applicable
    if (!applicable) {
      notice.value = '本文件暂无可自动写入的采纳。可打开工作稿详情核对原因。'
      return
    }
    const target = useBeside && ownerId ? { ownerId, sessionId, fileId: file.id, sha256: preview.file_sha256 } : undefined
    if (useBeside && !target) throw new Error('账号已变化，请重新打开本次审核。')
    if (target && file.storage_mode !== 'local') {
      let state
      try { state = (await platform.originals.action(target.ownerId, sessionId, file.id, target.sha256, 'save-location')).status }
      catch { throw new Error('当前客户端未能关联原件目录。可取消勾选后选择保存位置，或更新 Windows 客户端。') }
      if (!stillCurrent()) return
      if (state !== 'ready') {
        notice.value = state === 'cancelled' ? '已取消选择送审原件，未生成文件。' : '未匹配到这份送审原件，请选择内容相同的文件，或取消勾选另选位置。'
        return
      }
    }
    if (!unchanged()) { notice.value = '采纳内容已变化，请核对后再次保存。'; return }
    const out = await withOriginal(sessionId, file, () => reportApi.generateRevisions(runId, {
      file_seq: file.seq, file_sha256: preview.file_sha256, draft_mode: 'clean', skip_blocked_adoptions: true, items,
    }))
    if (!stillCurrent()) return
    generated = true
    if (!unchanged()) { notice.value = '生成期间采纳内容已变化，未下载或写入。请核对后再次保存。'; return }
    if (out.applied !== applicable || out.skipped !== skipped) throw new Error('公司服务器未完整生成工作稿，请重新保存。')
    const result = await saveBlob(out.blob, out.filename, true, target)
    if (!stillCurrent()) return
    if (result === 'cancelled') { notice.value = '已取消保存，可再次保存工作稿。'; return }
    if (!skipped) saved.value[file.seq] = signature
    else delete saved.value[file.seq]
    selected.value = file.seq
    const other = skipped ? `。另有 ${skipped} 处需在工作稿详情核对` : ''
    notice.value = `${result === 'downloaded' ? '已开始下载' : '已保存到本机'}，共写入 ${out.applied} 处${other}。`
    if (result === 'saved') emit('saved')
  } catch (e) {
    if (!stillCurrent()) return
    stale.value = e instanceof ApiError && e.code === 'DRAFT_CHANGED'
    notice.value = generated ? '公司服务器已生成，本机未确认保存：' + (e instanceof Error ? e.message : '请重试。')
      : e instanceof ApiError && e.code === 'ORIGINAL_ACTION_REQUIRED'
      ? '请按原文预览上的提示处理本机原件后重试。'
      : e instanceof Error ? e.message : '工作稿保存失败，请重试。'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section v-if="current" class="revision-save" aria-label="保存已采纳的工作稿">
    <div class="save-row">
      <div class="save-context">
        <el-select v-if="groups.length > 1" :model-value="current.file.seq" aria-label="选择要保存的文件"
          size="small" :disabled="busy" @update:model-value="(v: number) => { selected = v; notice = '' }">
          <el-option v-for="group in groups" :key="group.file.id" :value="group.file.seq"
            :label="group.file.original_name + (group.dirty ? ' · 待保存' : '')" />
        </el-select>
        <span v-if="current.dirty" class="save-pending">待保存</span>
        <el-button v-if="stale" size="small" :disabled="busy" @click="emit('refresh')">重新读取意见</el-button>
        <el-button text size="small" aria-label="工作稿详情" :disabled="busy" @click="emit('details', current.file.seq)">详情</el-button>
      </div>
      <div class="save-submit">
        <el-checkbox v-if="platform.isDesktop" v-model="beside" :disabled="busy" size="small">默认保存至原文件同目录</el-checkbox>
        <el-button class="pilot-primary" size="small" :type="current.dirty ? 'primary' : 'default'" :loading="busy" @click="save">
          保存修改版本（{{ current.count }}）
        </el-button>
      </div>
    </div>
    <p v-if="notice" class="save-note save-feedback" role="status">{{ notice }}</p>
  </section>
</template>

<style scoped>
.revision-save {
  flex: none; display: grid; gap: 4px; min-width: 0; padding: 6px 10px;
  max-height: 50%; overflow-y: auto;
  border-top: 1px solid var(--si-hair); background: var(--si-card-2);
}
.save-row, .save-context, .save-submit {
  display: flex; align-items: center; flex-wrap: wrap; min-width: 0; gap: 4px 8px;
}
.save-submit { justify-content: flex-end; margin-inline-start: auto; }
.save-pending {
  padding: 2px 6px; border-radius: var(--si-radius-sm); background: var(--si-warn-soft);
  border: 1px solid var(--si-warn-line); color: var(--si-warn-ink); font: var(--si-font-caption);
}
.save-submit :deep(.el-checkbox) { height: auto; min-width: 0; max-width: 100%; margin: 0; white-space: normal; }
.save-submit :deep(.el-checkbox__label) { min-width: 0; overflow-wrap: anywhere; }
.save-row :deep(.el-button) { margin: 0; }
.save-context :deep(.el-select) { width: min(212px, 100%); }
.save-submit :deep(.pilot-primary.el-button--primary:not(.is-disabled):not(.is-loading)) {
  box-shadow: inset 0 1px color-mix(in srgb, currentColor 32%, transparent), var(--si-btn-shadow);
}
.save-row :deep(.el-button:focus-visible) { outline: 2px solid var(--si-focus); outline-offset: 2px; }
.save-note { margin: 0; color: var(--si-ink-2); font: var(--si-font-body); overflow-wrap: anywhere; }
.save-feedback { padding: 6px 8px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-surface-1); }
@media (forced-colors: active) {
  .save-submit :deep(.pilot-primary) { box-shadow: none; }
}
</style>
