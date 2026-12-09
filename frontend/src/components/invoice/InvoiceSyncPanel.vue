<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { invoiceSync, type SyncPolicy, type SyncTemplate, type SyncView } from '@/api/invoiceSync'
import { ApiError } from '@/api/http'
import { formatDateTimeMinute } from '@/utils/time'
import SettingSection from '@/components/SettingSection.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiCardSkeleton from '@/components/ui/SiCardSkeleton.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import CoverageSummary from '@/components/invoice/CoverageSummary.vue'

const data = ref<SyncView | null>(null), reading = ref(true), writing = ref(''), editing = ref('')
const error = ref(''), notice = ref('')
const start = ref(''), limited = ref(false), from = ref<number | null>(null), until = ref<number | null>(null)
const hours = Array.from({length:24}, (_,i) => i)
let active = true
async function refresh() {
  if (writing.value || editing.value) return
  reading.value = true; error.value = ''; notice.value = ''
  try { const result = await invoiceSync.status(); if (active) data.value = result }
  catch { if (active) { data.value = null; error.value = '未能读取同步状态，请检查网络与配置权限。' } }
  finally { if (active) reading.value = false }
}
onMounted(refresh)
onBeforeUnmount(() => { active = false })
function edit(t: SyncTemplate) {
  editing.value = t.template_id; start.value = t.history_start ?? ''; from.value = t.ocr_start_hour; until.value = t.ocr_end_hour
  limited.value = from.value !== null && until.value !== null; error.value = ''; notice.value = ''
}
async function update(t: SyncTemplate, change: SyncPolicy, done: string) {
  if (writing.value || reading.value || !data.value) return
  if (change.paused === false && (!data.value.live_allowed || !t.enabled || !t.history_start)) return
  writing.value = t.template_id; error.value = ''; notice.value = ''
  try { const next = await invoiceSync.update(t.template_id, change); if (active) { data.value = next; editing.value = ''; notice.value = done } }
  catch (e) {
    if (active) error.value = e instanceof ApiError && e.status === 403 ? '当前没有执行权限，或部署端未开放真实同步。' :
      e instanceof ApiError && e.status === 409 ? '服务器记录已变更，或现有覆盖不允许此次修改。请取消编辑后刷新。' :
      '未确认变更成功。请检查日期、时段和权限，再刷新服务器状态。'
  } finally { if (active) writing.value = '' }
}
async function save(t: SyncTemplate) {
  if (editing.value !== t.template_id) return
  if (limited.value && (from.value === null || until.value === null || from.value === until.value)) {
    error.value = '请为识别时段选择不同的起止整点。'; return
  }
  if (t.history_start && !start.value) { error.value = '已设置的历史起始日不能清空。'; return }
  const change: SyncPolicy = { ocr_start_hour: limited.value ? from.value : null, ocr_end_hour: limited.value ? until.value : null }
  if (start.value && start.value !== t.history_start && !t.covered_from) change.history_start = start.value
  await update(t, change, '同步策略已保存。此操作不会恢复已暂停的同步。')
}
function status(t: SyncTemplate) {
  return !data.value?.live_allowed ? '部署未放行' : !t.enabled ? '模板未启用' : t.paused ? '已暂停' :
    !t.history_start ? '待设起始日' : t.failure_count > 0 ? '有待处理异常' : '允许调度'
}
</script>

<template>
  <SettingSection title="同步与历史覆盖" description="按模板查看服务器实际记录。首次回溯起始日需由管理员确认，不以样本诊断日期代替。">
    <template #actions><el-button :disabled="reading || !!writing || !!editing" @click="refresh">刷新状态</el-button></template>
    <SiCardSkeleton v-if="reading" :count="1" />
    <template v-else-if="data">
      <SiNotice v-if="!data.live_allowed" type="info" title="真实 OA 同步未开放" description="当前可以配置策略，但不会开始真实同步。模拟记录或样本诊断不能作为现场覆盖证明。" />
      <p v-else class="hint">部署端已允许调度，不等于现场已验收，也不代表所有历史报销单都已收录。</p>
      <p v-if="!data.templates.length" class="hint">先保存公司模板，再设置回溯起始日。系统不会自行选择历史起点。</p>
      <article v-for="t in data.templates" :key="t.template_id" class="sync-template">
        <header><h3>{{ t.company }}</h3><SiBadge :tone="t.failure_count ? 'warn' : 'neutral'">{{ status(t) }}</SiBadge></header>
        <CoverageSummary :data="t" />
        <p class="hint">策略起始日：{{ t.history_start ?? '待确认' }} · 历史图片文字识别时段：{{ t.ocr_start_hour != null && t.ocr_end_hour != null ? t.ocr_start_hour + ' 时至 ' + t.ocr_end_hour + ' 时' : '不限时段' }}</p>
        <p v-if="t.next_retry_at" class="hint">下次重试：{{ formatDateTimeMinute(t.next_retry_at) }}</p>
        <template v-if="editing === t.template_id">
          <el-form label-position="left" label-width="140px" :disabled="!!writing" @submit.prevent>
            <el-form-item label="历史回溯起始日"><el-date-picker v-model="start" type="date" value-format="YYYY-MM-DD" :disabled="!!t.covered_from" placeholder="选择已确认日期" /></el-form-item>
            <p v-if="t.covered_from" class="hint">已有覆盖记录，不能在此改写历史起始日。</p>
            <el-form-item label="限制识别时段"><el-switch v-model="limited" aria-label="限制历史图片文字识别时段" /></el-form-item>
            <template v-if="limited">
              <el-form-item label="开始整点"><el-select v-model="from" placeholder="请选择"><el-option v-for="h in hours" :key="h" :value="h" :label="h + ' 时'" /></el-select></el-form-item>
              <el-form-item label="结束整点"><el-select v-model="until" placeholder="请选择"><el-option v-for="h in hours" :key="h" :value="h" :label="h + ' 时'" /></el-select></el-form-item>
            </template>
            <el-button type="primary" @click="save(t)">保存策略</el-button><el-button @click="editing = ''; error = ''">取消编辑</el-button>
          </el-form>
        </template>
        <div v-else class="controls">
          <el-button :disabled="!!writing || !!editing" @click="edit(t)">编辑策略</el-button>
          <el-button v-if="!t.paused" :disabled="!!writing || !!editing" @click="update(t, { paused: true }, '该模板已暂停；已收录记录保留。')">暂停同步</el-button>
          <el-popconfirm v-else title="恢复该模板的后台只读同步？" confirm-button-text="恢复同步" cancel-button-text="取消" @confirm="update(t, { paused: false }, '已恢复该模板调度，覆盖以服务器完成记录为准。')">
            <template #reference><el-button :disabled="!data.live_allowed || !t.enabled || !t.history_start || !!writing || !!editing">恢复同步</el-button></template>
          </el-popconfirm>
        </div>
      </article>
    </template>
    <SiNotice v-if="error" type="error" title="操作未完成" :description="error" />
    <p v-if="notice" class="hint" role="status">{{ notice }}</p>
  </SettingSection>
</template>

<style scoped>
.sync-template { padding: 16px 0; border-bottom: 1px solid var(--si-hair-faint); }
.sync-template:last-of-type { border-bottom: none; }
header, .controls { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
h3 { margin: 0; font: var(--si-font-h3); color: var(--si-ink-1); }
.hint { font: var(--si-font-meta); color: var(--si-ink-3); margin: 8px 0; }
.controls, .el-form { margin-top: 12px; }
.el-select { max-width: 220px; }
</style>
