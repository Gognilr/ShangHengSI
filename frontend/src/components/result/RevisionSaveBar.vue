<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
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
const emit = defineEmits<{ details: [seq: number]; saved: [] }>()
const auth = useAuthStore()
const beside = ref(true)
const busy = ref(false)
const selected = ref<number>()
const saved = ref<Record<number, string>>({})
const notice = ref('')
let active = true
onBeforeUnmount(() => { active = false })

const groups = computed(() => props.files.flatMap(file => {
  const findings = props.findings.filter(f => f.handling_status === 'adopted' && f.carry !== 'resolved' && props.target(f) === file.seq)
  if (!findings.length) return []
  const signature = JSON.stringify(findings.map(f => [f.id, f.use_discussed, f.suggested_text, f.discussed_text]))
  return [{ file, count: findings.length, signature, dirty: saved.value[file.seq] !== signature }]
}))
const current = computed(() => groups.value.find(group => group.file.seq === selected.value)
  ?? groups.value.find(group => group.dirty) ?? groups.value[0])
const canSaveBeside = computed(() => !!auth.user?.id && current.value?.file.storage_mode === 'local' && !!current.value.file.sha256)

async function save() {
  const group = current.value
  if (!group || busy.value) return
  const { file, signature } = group
  const { runId, sessionId } = props
  const ownerId = auth.user?.id
  const stillCurrent = () => active && auth.user?.id === ownerId
  const target = platform.isDesktop && beside.value && canSaveBeside.value && ownerId && file.sha256
    ? { ownerId, sessionId, fileId: file.id, sha256: file.sha256 }
    : undefined
  busy.value = true
  notice.value = ''
  try {
    const preview = await withOriginal(sessionId, file, () => reportApi.previewRevisions(runId, { file_seq: file.seq }))
    if (!stillCurrent()) return
    if (preview.run_id !== runId || preview.file_seq !== file.seq) throw new Error('轮次或文件已变化，请重新保存。')
    const adopted = preview.items.filter(item => item.handling_status === 'adopted')
    const eligible = new Set(adopted.filter(item => item.applicable).map(item => item.finding_id))
    const items = adopted
      .filter(item => eligible.has(item.finding_id) && !item.conflict_with.some(id => eligible.has(id)))
      .map(item => ({ finding_id: item.finding_id, preview_token: item.preview_token }))
    const skipped = adopted.length - items.length
    if (!items.length) {
      notice.value = '本文件暂无可自动写入的采纳。可打开工作稿详情核对原因。'
      return
    }
    const out = await withOriginal(sessionId, file, () => reportApi.generateRevisions(runId, {
      file_seq: file.seq, file_sha256: preview.file_sha256, draft_mode: 'clean', items,
    }))
    if (!stillCurrent()) return
    if (out.applied !== items.length || out.skipped !== 0) throw new Error('公司服务器未完整生成工作稿，请重新保存。')
    const result = await saveBlob(out.blob, out.filename, true, target)
    if (!stillCurrent()) return
    if (result === 'cancelled') { notice.value = '已取消保存，可再次保存工作稿。'; return }
    saved.value[file.seq] = signature
    selected.value = file.seq
    const other = skipped ? `。另有 ${skipped} 处需在工作稿详情核对` : ''
    notice.value = `${result === 'downloaded' ? '已开始下载' : '已保存到本机'}，共写入 ${out.applied} 处${other}。`
    if (result === 'saved') emit('saved')
  } catch (e) {
    if (!stillCurrent()) return
    notice.value = e instanceof ApiError && e.code === 'ORIGINAL_ACTION_REQUIRED'
      ? '请按原文预览上的提示处理本机原件后重试。'
      : e instanceof Error ? e.message : '工作稿保存失败，请重试。'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section v-if="current" class="revision-save" aria-label="保存已采纳的工作稿">
    <div class="save-actions">
      <el-select v-if="groups.length > 1" :model-value="current.file.seq" aria-label="选择要保存的文件"
        size="small" :disabled="busy" @update:model-value="(v: number) => { selected = v; notice = '' }">
        <el-option v-for="group in groups" :key="group.file.id" :value="group.file.seq"
          :label="group.file.original_name + (group.dirty ? ' · 待保存' : '')" />
      </el-select>
      <el-checkbox v-if="platform.isDesktop && canSaveBeside" v-model="beside" :disabled="busy">默认保存至原文件同目录</el-checkbox>
      <span v-else-if="platform.isDesktop" class="save-note">此文件没有可核对的本机原件路径，保存时请选择位置。</span>
      <el-button text size="small" :disabled="busy" @click="emit('details', current.file.seq)">工作稿详情</el-button>
      <el-button :type="current.dirty ? 'primary' : 'default'" :loading="busy" @click="save">
        保存修改版本（{{ current.count }}）
      </el-button>
    </div>
    <p v-if="notice" class="save-note" role="status">{{ notice }}</p>
  </section>
</template>

<style scoped>
.revision-save { align-self: center; flex: none; max-width: 100%; margin: 0 0 12px; padding: 8px 12px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-card); background: var(--si-surface-1); box-shadow: var(--si-shadow-2); }
.save-actions { display: flex; align-items: center; justify-content: flex-end; flex-wrap: wrap; gap: 8px; }
.save-actions :deep(.el-button) { margin: 0; }
.save-actions :deep(.el-select) { width: 212px; }
.save-note { margin: 0; color: var(--si-ink-2); font: var(--si-font-meta); }
p.save-note { padding-top: 6px; text-align: right; }
</style>
