<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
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
const props = defineProps<{ connectionPending?: boolean }>()
const confirming = ref(false)
const blocked = computed(() => data.value?.blocked_reason || (props.connectionPending
  ? '请先保存或核对上方连接，再启用或恢复同步。' : ''))
const switchError = ref('')
let active = true
async function switchSync() {
  const view = data.value
  if (!view?.revision || !confirming.value || writing.value || reading.value || editing.value) return
  if (!view.live_allowed && blocked.value) return
  confirming.value = false; writing.value = 'switch'; switchError.value = ''; error.value = ''; notice.value = ''
  try {
    const next = await invoiceSync.switchSync(!view.live_allowed, view.revision)
    if (active) data.value = next
  } catch (e) {
    if (active) switchError.value = e instanceof ApiError && e.status === 403 ? '当前账号没有管理发票与 OA 的权限，请核对授权。'
      : '未确认操作结果。请刷新状态，核对已保存的连接、来源和权限后再操作。'
  } finally { if (active) writing.value = '' }
}
async function refresh() {
  if (writing.value || editing.value) return
  reading.value = true; error.value = ''; notice.value = ''; switchError.value = ''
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
  if (change.paused === false && (blocked.value || !data.value.live_allowed || !t.enabled || !t.history_start)) return
  writing.value = t.template_id; error.value = ''; notice.value = ''
  try { const next = await invoiceSync.update(t.template_id, { ...change, revision: data.value.revision }); if (active) { data.value = next; editing.value = ''; notice.value = done } }
  catch (e) {
    if (active) error.value = e instanceof ApiError && e.status === 403 ? '当前没有执行权限，请核对账号授权。' :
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
  return !t.enabled ? '连接或来源未启用' : !t.history_start ? '待设起始日' : t.paused ? '已暂停' :
    !data.value?.live_allowed ? '不调度' : data.value.blocked_reason ? '请核对许可' : t.failure_count > 0 ? '有待处理异常' : '允许调度'
}
</script>

<template>
  <SettingSection title="后台同步与历史覆盖" description="按来源查看实际覆盖。历史起始日由管理员单独确认，不使用样本诊断日期。">
    <template #actions><el-button :disabled="reading || !!writing || !!editing" @click="refresh">刷新状态</el-button></template>
    <SiCardSkeleton v-if="reading" :count="1" />
    <template v-else-if="data">
      <div class="sync-switch" data-oa-switch>
        <div>
          <h3>{{ data.live_allowed ? '后台同步已启用' : '后台同步未启用' }}</h3>
          <p class="hint" role="status">{{ blocked || (data.live_allowed
            ? '只同步已恢复的来源。请核对下方各公司起始日和实际覆盖。'
            : '启用后各来源仍暂停；按公司确认起始日，再单独恢复。') }}</p>
        </div>
        <el-button :type="data.live_allowed ? 'default' : 'primary'" :loading="writing === 'switch'"
          :disabled="!data.revision || (!data.live_allowed && !!blocked) || !!writing || !!editing"
          @click="confirming = true">{{ data.live_allowed ? '暂停后台同步' : '启用后台同步' }}</el-button>
      </div>
      <SiNotice v-if="switchError" type="error" title="请核对后台同步状态" :description="switchError" />
      <el-dialog v-model="confirming" width="420px" append-to-body :title="data.live_allowed ? '暂停全部来源的后台同步？' : '启用后台同步？'">
        <p v-if="data.live_allowed">等待正在处理的一批结束后暂停所有公司。已收录的单据和同步进度保留，恢复时需分公司确认。</p>
        <p v-else>请确认已完成现场核验并获准只读访问。此操作不拉取单据，仍需按公司单独恢复；恢复后会读取对应期间的报销单及电子发票附件。</p>
        <template #footer>
          <el-button @click="confirming = false">取消</el-button>
          <el-button type="primary" :disabled="!data.live_allowed && !!blocked" @click="switchSync">{{ data.live_allowed ? '确认暂停' : '确认启用' }}</el-button>
        </template>
      </el-dialog>
      <p v-if="!data.templates.length" class="hint">先保存来源流程，再设置回溯起始日。系统不会自行选择历史起点。</p>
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
          <el-popconfirm v-else :title="'确认从 ' + t.history_start + ' 起同步' + t.company + '的报销单和发票附件？'" confirm-button-text="恢复同步" cancel-button-text="取消" @confirm="update(t, { paused: false }, '已恢复该模板调度，覆盖以服务器完成记录为准。')">
            <template #reference><el-button :disabled="!!blocked || !data.live_allowed || !t.enabled || !t.history_start || !!writing || !!editing">恢复同步</el-button></template>
          </el-popconfirm>
        </div>
      </article>
    </template>
    <SiNotice v-if="error" type="error" title="操作未完成" :description="error" />
    <p v-if="notice" class="hint" role="status">{{ notice }}</p>
  </SettingSection>
</template>

<style scoped>
.sync-switch { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; padding: 16px; border: 1px solid var(--si-hair-faint); border-radius: 14px; }
.sync-switch .hint { margin-bottom: 0; }
.sync-template { padding: 16px 0; border-bottom: 1px solid var(--si-hair-faint); }
.sync-template:last-of-type { border-bottom: none; }
header, .controls { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
h3 { margin: 0; font: var(--si-font-h3); color: var(--si-ink-1); }
.hint { font: var(--si-font-meta); color: var(--si-ink-3); margin: 8px 0; }
.controls, .el-form { margin-top: 12px; }
.el-select { max-width: 220px; }
</style>
