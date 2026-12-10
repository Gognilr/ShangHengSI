<script setup lang="ts">
import OriginalBadge from '@/components/result/OriginalBadge.vue'
import SiTrip from '@/components/ui/SiTrip.vue'
import { computed } from 'vue'
import { Ellipsis, Trash2 } from '@lucide/vue'
import type { TaskDetail } from '@/api/tasks'
import type { RunDetail, RunListItem } from '@/api/runs'
import ExportButton from '@/components/result/ExportButton.vue'
import ReceiptStrip from '@/components/result/ReceiptStrip.vue'
import { TEMPLATE_STATE, docTypeLabel, runStatusLabel, sourceLabel, stanceLabel, statusLabel } from '@/utils/labels'
import { formatDateTime } from '@/utils/time'
import { reviewTrip } from '@/utils/trip'

/** 结果页工具条（V31-U3 3.2）：第一行文件、轮次、回执与操作；第二行次要信息，单行省略、悬停看全文。 */
const props = defineProps<{ task: TaskDetail; run: RunDetail | null; rounds: RunListItem[]; selectedRun: string; reqVersion: string; warnings: string[]; exportReason: string; exporting: string; savedTick: number; deleting: boolean }>()
const emit = defineEmits<{ selectRun: [id: string]; exportReport: [format?: 'issue-list']; exportAnnotated: [seq: number]; exportRevised: [seq: number]; remove: [] }>()

const mainFile = computed(() => props.task.files.find(f => f.is_main) ?? props.task.files[0])
const runStatus = computed(() => props.run?.status ?? props.rounds.find(round => round.id === props.selectedRun)?.status)
const trip = computed(() => reviewTrip({ status: props.task.status, policy: props.task.policy, runStatus: runStatus.value }))
const seconds = computed(() => {
  const { started_at, finished_at } = props.run ?? {}
  if (!started_at || !finished_at) return null
  const duration = (Date.parse(finished_at) - Date.parse(started_at)) / 1000
  return duration > 0 ? duration : null
})
const badge = computed(() => {
  const ext = mainFile.value?.ext ?? ''
  return ['docx', 'doc', 'wps', 'rtf'].includes(ext) ? 'DOC' : ['xlsx', 'xls', 'et'].includes(ext) ? 'XLS' : ext === 'pdf' ? 'PDF' : 'IMG'
})
const modelText = computed(() => props.run?.model_label ? `${props.run.model_label}（${props.run.model_name ?? '—'}）` : props.run?.model_name ?? '—')
const details = computed(() => {
  const r = props.run
  const parts = [
    docTypeLabel(r?.main_doc_type ?? mainFile.value?.doc_type),
    `${stanceLabel(r?.stance ?? props.task.stance)} / ${sourceLabel(r?.source ?? props.task.source)}`,
  ]
  if (!r && props.task.policy === 'local_only' && props.task.status === 'completed_local') parts.push('本次校验在公司服务器完成，未调用外部模型')
  if (r) parts.push(`审核于 ${formatDateTime(r.finished_at)}`, `模型 ${modelText.value}`, `要求 ${props.reqVersion}`)
  if (r?.template) parts.push(`本轮对照公司范本：${r.template.name}${TEMPLATE_STATE[r.template.status] ?? ''}`)
  return parts.join(' · ')
})
</script>

<template>
  <header class="toolbar">
    <div class="top">
      <div class="identity">
        <el-button link type="primary" @click="$router.push('/history')">← 历史记录</el-button>
        <span class="file-badge">{{ badge }}</span>
        <div class="file-name" :title="`${mainFile?.original_name ?? task.title}${task.files.length > 1 ? `（另有 ${task.files.length - 1} 个附件）` : ''}`">{{ mainFile?.original_name ?? task.title }}</div>
        <OriginalBadge v-if="mainFile" :mode="mainFile.storage_mode" />
        <span v-if="task.files.length > 1" class="hint nowrap attachments">另有 {{ task.files.length - 1 }} 个附件</span>
        <SiTrip v-if="runStatus || task.status === 'completed_local'" class="trip" :trip="trip" :scale="['done', 'partial'].includes(trip.state) ? 'bar' : 'mini'" :seconds="seconds" />
        <span v-else-if="!selectedRun" class="hint nowrap">{{ statusLabel(task.status) }}</span>
        <el-select v-if="rounds.length > 1" :model-value="selectedRun" aria-label="审核轮次" class="round-select" size="small" @update:model-value="emit('selectRun', $event)">
          <el-option v-for="item in rounds" :key="item.id" :value="item.id" :label="`第 ${item.run_no} 轮`">第 {{ item.run_no }} 轮 · {{ formatDateTime(item.finished_at ?? item.queued_at) }} · {{ runStatusLabel(item.status) }}</el-option>
        </el-select>
        <ReceiptStrip v-if="run && task.policy === 'ai'" :run="run" :file-names="task.files.map(f => f.original_name)" />
      </div>
      <div class="actions">
        <slot name="before-export" />
        <ExportButton :task="task" :run="run" :export-reason="exportReason" :exporting="exporting" :deleting="deleting" :saved-tick="savedTick"
          @report="emit('exportReport', $event)" @annotated="emit('exportAnnotated', $event)" @revised="emit('exportRevised', $event)" />
        <slot />
        <el-dropdown trigger="click" placement="bottom-end" :disabled="deleting" @command="emit('remove')">
          <el-button text :loading="deleting" aria-label="更多操作"><Ellipsis :size="16" :stroke-width="1.75" /></el-button>
          <template #dropdown>
            <el-dropdown-menu><el-dropdown-item command="remove" class="danger-item"><Trash2 :size="14" :stroke-width="1.75" />删除任务</el-dropdown-item></el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
    </div>
    <div class="details" :title="[details, ...warnings].join(' · ')">
      {{ details }}<template v-for="warning in warnings" :key="warning"> · <span class="warning">{{ warning }}</span></template>
    </div>
  </header>
</template>

<style scoped>
.toolbar { flex: none; padding: 6px 0 8px; border-bottom: 1px solid var(--si-hair); }
.top { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 10px; min-height: 48px; container: result-toolbar / inline-size; }
/* 元数据和操作各自成组；空间不够时整组操作换行，不压扁文件名和回执。 */
.identity { display: flex; align-items: center; gap: 10px; flex: 1 0 auto; width: min-content; max-width: 100%; }
.file-badge { flex: none; width: 32px; height: 32px; display: grid; place-items: center; border-radius: var(--si-radius-sm); color: var(--el-color-primary); background: var(--el-color-primary-light-9); font: var(--si-font-label-sm); }
.file-name { min-width: 120px; max-width: 280px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font: var(--si-font-h2); }
.nowrap { white-space: nowrap; }
.trip { flex: none; }
.round-select { flex: none; width: 112px; }
/* 工具条较窄时附件数只放在文件名的悬停提示里，保证右侧操作不被挤出 */
@container result-toolbar (max-width: 1200px) { .attachments { display: none; } }
.actions { flex: none; display: flex; align-items: center; gap: 8px; margin-inline-start: auto; padding-inline-start: 12px; border-inline-start: 1px solid var(--si-hair); }
.actions :deep(.el-button + .el-button) { margin-left: 0; }
.details { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--si-ink-3); font: var(--si-font-caption); }
.warning { color: var(--si-warn-ink); }
.danger-item { gap: 6px; color: var(--el-color-danger); }
</style>
