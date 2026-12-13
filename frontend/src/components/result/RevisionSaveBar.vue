<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ApiError } from '@/api/http'
import { reportApi } from '@/api/report'
import { platform } from '@/platform'
import { withOriginal } from '@/utils/originals'
import { receiptText, type RevisionBook } from '@/composables/useRevisionReceipt'

const props = defineProps<{ book: RevisionBook }>()
const emit = defineEmits<{ details: [seq: number, ids?: string[]]; refresh: [] }>()
const beside = ref(true)
const busy = ref(false)
const selected = ref<number>()
const notice = ref(''), stale = ref(false)
let active = true
onBeforeUnmount(() => { active = false })

const groups = computed(() => props.book.groups.value.filter(g => g.adopted.length))
const current = computed(() => groups.value.find(group => group.file.seq === selected.value)
  ?? groups.value.find(group => group.dirty) ?? groups.value[0])
const check = computed(() => current.value?.check)
watch([() => current.value?.scope, () => current.value?.receipt], () => { notice.value = ''; stale.value = false }, { flush: 'sync' })

async function save() {
  const group = current.value
  if (!group || busy.value) return
  const { file, scope, sessionId, runId, ownerId } = group
  const stillCurrent = () => active && current.value?.scope === scope
  const useBeside = platform.isDesktop && beside.value
  let generated = false
  busy.value = true
  stale.value = false
  notice.value = ''
  try {
    const preview = await withOriginal(sessionId, file, () => reportApi.previewRevisions(runId, { file_seq: file.seq }))
    if (!stillCurrent()) return
    const next = props.book.inspect(group, preview)
    // 第一次发现跳过项只预告。二次点击须命中刚才确认的同一批条目及正文版本。
    if (!next.writable || ((next.blocked.length || group.check?.blocked.length) && group.check?.key !== next.key)) {
      notice.value = !next.writable ? '没有可自动写入的条文，请核对原因。'
        : next.blocked.length ? '只生成可写部分，其余采纳不会写入。' : '核对结果已变化，请确认后再保存。'
      return
    }
    const target = useBeside ? { ownerId, sessionId, fileId: file.id, sha256: preview.file_sha256 } : undefined
    if (target && file.storage_mode !== 'local') {
      let state
      try { state = (await platform.originals.action(ownerId, sessionId, file.id, target.sha256, 'save-location')).status }
      catch { throw new Error('当前客户端未能关联原件目录。可取消勾选后选择保存位置，或更新 Windows 客户端。') }
      if (!stillCurrent()) return
      if (state !== 'ready') {
        notice.value = state === 'cancelled' ? '已取消选择送审原件，未生成文件。' : '未匹配到这份送审原件，请选择内容相同的文件，或取消勾选另选位置。'
        return
      }
    }
    await props.book.generate(group, preview, 'clean', true, {}, stillCurrent, () => { generated = true }, target)
    if (active && props.book.current(scope)) selected.value = file.seq
  } catch (e) {
    if (!stillCurrent()) return
    if (e instanceof ApiError && e.code === 'DRAFT_CHANGED') {
      props.book.invalidate(scope)
      stale.value = true
    }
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
            :label="group.file.original_name + (group.dirty ? ' · 待保存清稿' : '')" />
        </el-select>
        <span aria-live="polite">已采纳 {{ current.adopted.length }} 处 · {{ check ? '可写入 ' + check.writable + ' 处' : '待核对' }}</span>
        <el-button v-if="check?.blocked.length" text size="small" class="save-check" :disabled="busy"
          @click="emit('details', current.file.seq, check.blocked)">{{ check.blocked.length }} 处需核对</el-button>
        <el-button v-else text size="small" aria-label="工作稿详情" :disabled="busy" @click="emit('details', current.file.seq)">详情</el-button>
        <el-button v-if="stale" size="small" :disabled="busy" @click="emit('refresh')">重新读取意见</el-button>
      </div>
      <div class="save-submit">
        <span v-if="current.dirty" class="save-pending">{{ current.receipt?.result === 'downloaded' ? '待确认' : '清稿待保存' }}</span>
        <el-checkbox v-if="platform.isDesktop" v-model="beside" :disabled="busy" size="small">默认保存至原文件同目录</el-checkbox>
        <el-button class="pilot-primary" size="small" :type="current.dirty ? 'primary' : 'default'" :loading="busy" @click="save">
          {{ check?.blocked.length ? check.writable ? '仅保存可写的 ' + check.writable + ' 处' : '重新核对' : '保存修改版本' }}
        </el-button>
      </div>
    </div>
    <p v-if="notice || current.receipt" class="save-note save-feedback" role="status">{{ notice || (current.receipt && receiptText(current.receipt)) }}</p>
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
.save-check { color: var(--si-warn-ink); }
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
