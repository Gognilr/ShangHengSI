<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { invoiceSync, type SyncPolicy, type SyncTemplate, type SyncView } from '@/api/invoiceSync'
import { ApiError } from '@/api/http'
import { formatDateTimeMinute, formatClock } from '@/utils/time'
import SettingSection from '@/components/SettingSection.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiCardSkeleton from '@/components/ui/SiCardSkeleton.vue'
import SiNotice from '@/components/ui/SiNotice.vue'

const data = ref<SyncView | null>(null), reading = ref(false), writing = ref(''), editing = ref('')
const error = ref(''), notice = ref(''), feedbackFor = ref('')
const start = ref(''), limited = ref(false), from = ref<number | null>(null), until = ref<number | null>(null)
const hours = Array.from({length:24}, (_,i) => i)
const props = defineProps<{ connectionPending?: boolean; revision?: number }>()
const emit = defineEmits<{ verify: [company: string]; setup: [key: 'connection' | 'sources'] }>()
const readError = ref(''), seen = ref(''), details = ref(''), editRevision = ref('')
const modes = { history: '历史回溯', incremental: '近期扫描', paid: '已支付复查', unpaid: '待支付复查' }
const phases = { running: '执行中', queued: '排队中', stale: '心跳超时，状态待核对' }
const issues = { authorization: '核对地址和授权后再恢复', ocr: '等待文字识别资源或时段', mapping: '请核对支付标记', retry: '本轮失败，等待重试' }
const windows = ['history', 'incremental'] as const
function scans(t: SyncTemplate) {
  return windows.map(mode => ({ name: modes[mode], receipt: mode === 'history' ? t.history_receipt : t.incremental_receipt,
    slice: mode === 'history' ? t.history_slice : t.incremental_slice }))
}
function changed(view: SyncView) {
  data.value = view
  seen.value = formatClock(new Date())
  readError.value = ''
}
const confirming = ref(false)
const blocked = computed(() => readError.value || data.value?.blocked_reason || (props.connectionPending
  ? '请先保存或核对连接与来源，再启用或恢复同步。' : ''))
const resumeTarget = ref<SyncTemplate | null>(null)
const resumeOpen = ref(false)
function canResume(t: SyncTemplate) {
  return data.value?.live_allowed && !!data.value.revision && !blocked.value && !writing.value &&
    !reading.value && !editing.value && t.enabled && t.paused && !!t.history_start
}
function askResume(t: SyncTemplate) {
  if (!canResume(t)) return
  resumeTarget.value = t
  resumeOpen.value = true
}
function confirmResume() {
  const t = resumeTarget.value
  if (!resumeOpen.value || !t || !canResume(t) || !data.value?.templates.includes(t)) return
  resumeOpen.value = false
  void update(t, { paused: false }, '已恢复该模板调度，覆盖以服务器完成记录为准。')
}
const switchError = ref('')
let active = true
async function switchSync() {
  const view = data.value
  if (readError.value || !view?.revision || !confirming.value || writing.value || reading.value || editing.value) return
  if (!view.live_allowed && blocked.value) return
  confirming.value = false; writing.value = 'switch'; switchError.value = ''; error.value = ''; notice.value = ''
  try {
    const next = await invoiceSync.switchSync(!view.live_allowed, view.revision)
    if (active) changed(next)
  } catch (e) {
    if (active) switchError.value = e instanceof ApiError && e.status === 403 ? '当前账号没有管理发票与 OA 的权限，请核对授权。'
      : '未确认操作结果。请刷新状态，核对已保存的连接、来源和权限后再操作。'
  } finally { if (active) writing.value = '' }
}
let timer: number | undefined
let readId = 0
async function refresh() {
  if (!active || writing.value || reading.value || confirming.value || resumeOpen.value) return
  const id = ++readId
  reading.value = true
  try {
    const result = await invoiceSync.status()
    if (active && id === readId) changed(result)
  } catch (e) {
    if (!active || id !== readId) return
    if (e instanceof ApiError && [401, 403].includes(e.status)) {
      data.value = null; editing.value = ''; details.value = ''
    }
    readError.value = data.value ? '刷新失败。下方是上次记录，不能确认当前状态，请刷新后操作。' : '未能读取同步状态，请检查网络与配置权限。'
  } finally { if (active && id === readId) reading.value = false }
}
function foreground() { if (!document.hidden) void refresh() }
onMounted(() => {
  void refresh()
  timer = window.setInterval(foreground, 30000)
  window.addEventListener('focus', foreground)
  document.addEventListener('visibilitychange', foreground)
})
onBeforeUnmount(() => {
  active = false
  window.clearInterval(timer)
  window.removeEventListener('focus', foreground)
  document.removeEventListener('visibilitychange', foreground)
})
watch(() => props.revision, () => {
  ++readId; reading.value = false; confirming.value = false; resumeOpen.value = false
  void refresh()
})
function edit(t: SyncTemplate) {
  feedbackFor.value = t.template_id
  editRevision.value = data.value?.revision ?? ''
  editing.value = t.template_id; start.value = t.history_start ?? ''; from.value = t.ocr_start_hour; until.value = t.ocr_end_hour
  limited.value = from.value !== null && until.value !== null; error.value = ''; notice.value = ''
}
async function showPolicy(company: string) {
  if (reading.value || readError.value || writing.value || editing.value) return
  const selected = data.value?.templates.find(t => t.company === company)
  if (!selected) return
  edit(selected)
  await nextTick()
  policy.value[0]?.scrollIntoView({ block: 'nearest' })
}
const policy = ref<HTMLElement[]>([])
defineExpose({ showPolicy })
async function update(t: SyncTemplate, change: SyncPolicy, done: string) {
  if (writing.value || reading.value || readError.value || !data.value) return
  if (editing.value && editRevision.value !== data.value.revision) {
    error.value = '设置已由其他操作变更。当前草稿已保留，请核对后取消编辑并重新设置。'; return
  }
  if (change.paused === false && !canResume(t)) return
  feedbackFor.value = t.template_id
  writing.value = t.template_id; error.value = ''; notice.value = ''
  try { const next = await invoiceSync.update(t.template_id, { ...change, revision: data.value.revision }); if (active) { changed(next); editing.value = ''; notice.value = done } }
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
  if (!start.value) { error.value = '请先选择已确认的历史回溯起始日。'; return }
  if (data.value?.today && start.value > data.value.today) { error.value = '历史起始日不能晚于今天。'; return }
  const change: SyncPolicy = { ocr_start_hour: limited.value ? from.value : null, ocr_end_hour: limited.value ? until.value : null }
  if (start.value && start.value !== t.history_start) {
    if (t.history_locked || t.covered_from) { error.value = '已有同步进度，不能改写起始日。'; return }
    change.history_start = start.value
  }
  await update(t, change, '同步策略已保存。此操作不会恢复已暂停的同步。')
}
function status(t: SyncTemplate) {
  if (readError.value) return '上次记录'
  if (!t.enabled) return '连接或来源未启用'
  if (!t.history_start) return '待设起始日'
  if (!data.value?.live_allowed) return '未调度'
  if (t.paused) return '已暂停'
  if (data.value.blocked_reason && !t.tasks?.length) return '请核对许可'
  if (t.tasks?.length) return t.tasks.map(task => modes[task.mode] + phases[task.status]).join(' · ')
  return t.next_retry_at ? '等待重试' : t.tasks ? '等待下一轮' : '暂未取得任务状态'
}
function coverage(t: SyncTemplate) {
  if (!t.covered_from || !t.covered_to) return '尚无连续覆盖'
  return t.covered_from + ' 至 ' + t.covered_to
}
function recent(t: SyncTemplate) {
  const row = t.incremental_receipt
  if (row) return row.start + ' 至 ' + row.end + ' · 返回 ' + row.returned + ' 单'
  return t.last_incremental_at ? '暂无区间回执' : '尚无记录'
}
</script>

<template>
  <SettingSection title="后台同步与历史覆盖" :description="(seen ? '上次读取 ' + seen + ' · ' : '') + '前台每 30 秒刷新本地记录，不访问 OA。近期扫描不代表历史已补齐。'">
    <template #actions><el-button :disabled="reading || !!writing || confirming || resumeOpen" @click="refresh">刷新状态</el-button></template>
    <SiNotice v-if="readError" type="error" title="同步状态未更新" :description="readError" />
    <SiCardSkeleton v-if="reading && !data" :count="1" />
    <template v-else-if="data">
      <div class="sync-switch" data-oa-switch>
        <div>
          <h3>{{ readError ? '上次调度记录' : data.live_allowed ? '后台同步已启用' : '后台同步未启用' }}</h3>
          <p class="hint" role="status" v-if="!readError">{{ blocked || (data.live_allowed
            ? '仅调度已恢复的公司。返回数不是新增数，单据和发票为本地累计。'
            : '启用后各来源仍暂停；按公司确认起始日，再单独恢复。') }}</p>
        </div>
        <el-button :type="data.live_allowed ? 'default' : 'primary'" :loading="writing === 'switch'"
          :disabled="!!readError || reading || !data.revision || (!data.live_allowed && !!blocked) || !!writing || !!editing"
          @click="confirming = true">{{ data.live_allowed ? '暂停后台同步' : '启用后台同步' }}</el-button>
      </div>
      <div v-if="data.blocked_reason && !readError" class="config-links">
        <el-button text @click="emit('setup', 'connection')">核对连接</el-button>
        <el-button text @click="emit('setup', 'sources')">设置来源</el-button>
      </div>
      <SiNotice v-if="switchError" type="error" title="请核对后台同步状态" :description="switchError" />
      <el-dialog v-model="confirming" width="min(420px, calc(100vw - 32px))" align-center append-to-body :title="data.live_allowed ? '暂停全部来源的后台同步？' : '启用后台同步？'">
        <p v-if="data.live_allowed">等待正在处理的一批结束后暂停所有公司。已收录的单据和同步进度保留，恢复时需分公司确认。</p>
        <p v-else>请确认已完成现场核验并获准只读访问。此操作不拉取单据，仍需按公司单独恢复；恢复后会读取对应期间的报销单及电子发票附件。</p>
        <template #footer>
          <el-button @click="confirming = false">取消</el-button>
          <el-button type="primary" :disabled="!data.live_allowed && !!blocked" @click="switchSync">{{ data.live_allowed ? '确认暂停' : '确认启用' }}</el-button>
        </template>
      </el-dialog>
      <p v-if="!data.templates.length" class="hint">先保存来源流程，再设置回溯起始日。系统不会自行选择历史起点。</p>
      <article v-for="t in data.templates" :key="t.template_id" class="sync-template">
        <header>
          <h3>{{ t.company }}</h3>
          <SiBadge :tone="t.failure_count || t.tasks?.some(j => j.status === 'stale') ? 'warn' : !readError && !t.paused && data.live_allowed && t.enabled && t.tasks?.some(j => j.status === 'running') ? 'brand' : 'neutral'">{{ status(t) }}</SiBadge>
          <SiBadge v-if="t.failure_count" tone="warn">待处理 {{ t.failure_count }} 项</SiBadge>
        </header>
        <dl class="metrics">
          <div><dt>历史连续覆盖</dt><dd>{{ coverage(t) }}</dd>
            <dd class="caption">起始日 {{ t.history_start || '待确认' }}<template v-if="t.covered_to && data.today"> · {{ t.covered_to === data.today ? '已覆盖至今天' : '尚未覆盖至今天' }}</template></dd>
          </div>
          <div><dt>最近一次增量扫描</dt><dd>{{ recent(t) }}</dd>
            <dd class="caption" v-if="t.incremental_receipt">{{ formatDateTimeMinute(t.incremental_receipt.at) }}{{ t.incremental_receipt.review ? ' · 有待核验附件' : '' }}</dd>
            <dd class="caption" v-else-if="t.last_incremental_at">最近扫至当日 {{ formatDateTimeMinute(t.last_incremental_at) }}</dd>
          </div>
          <div><dt>累计收录</dt><dd>报销单 {{ t.order_count ?? '暂未取得' }} · 去重发票 {{ t.invoice_count ?? '暂未取得' }}</dd>
            <dd class="caption">上次窗口成功 {{ formatDateTimeMinute(t.last_success_at) }}</dd>
          </div>
        </dl>
        <p v-if="t.gap_from" class="warning">自 {{ t.gap_from }} 有核验缺口。{{ t.discovered_to ? '历史已扫描至 ' + t.discovered_to + '，不计入连续覆盖。' : '' }}</p>
        <p v-if="t.unresolved_attachments" class="warning">{{ t.unresolved_attachments }} 份附件待核对，不代表未报销。</p>
        <p v-for="issue in t.issues" :key="issue.mode" class="warning">{{ modes[issue.mode] }}：{{ issues[issue.reason] }}</p>
        <p v-if="t.next_retry_at" class="hint">重试时间：{{ formatDateTimeMinute(t.next_retry_at) }}（以调度许可为准）</p>
        <template v-for="scan in scans(t)" :key="scan.name">
          <p v-if="scan.slice" class="hint">{{ scan.name }}分片 {{ scan.slice.start }} 至 {{ scan.slice.end }} · 已处理 {{ scan.slice.processed }} / {{ scan.slice.total }} 单</p>
          <p v-if="details === t.template_id" class="hint">上次{{ scan.name }}：<template v-if="scan.receipt">{{ scan.receipt.start }} 至 {{ scan.receipt.end }} · 返回 {{ scan.receipt.returned }} 单 · {{ formatDateTimeMinute(scan.receipt.at) }}{{ scan.receipt.review ? ' · 有待核验附件' : '' }}</template><template v-else>暂无窗口回执</template></p>
        </template>
        <p v-if="details === t.template_id" class="hint">历史图片识别：{{ t.ocr_start_hour != null && t.ocr_end_hour != null ? t.ocr_start_hour + ' 时至 ' + t.ocr_end_hour + ' 时' : '不限时段' }}</p>
        <div v-if="editing === t.template_id" ref="policy">
          <el-form label-position="left" label-width="140px" :disabled="!!writing" @submit.prevent>
            <el-form-item label="历史回溯起始日"><el-date-picker v-model="start" type="date" value-format="YYYY-MM-DD" :disabled="t.history_locked || !!t.covered_from" placeholder="选择已确认日期" /></el-form-item>
            <p v-if="t.history_locked || t.covered_from" class="hint">已有同步进度，不能在此改写历史起始日。</p>
            <el-form-item label="限制识别时段"><el-switch v-model="limited" aria-label="限制历史图片文字识别时段" /></el-form-item>
            <template v-if="limited">
              <el-form-item label="开始整点"><el-select v-model="from" placeholder="请选择"><el-option v-for="h in hours" :key="h" :value="h" :label="h + ' 时'" /></el-select></el-form-item>
              <el-form-item label="结束整点"><el-select v-model="until" placeholder="请选择"><el-option v-for="h in hours" :key="h" :value="h" :label="h + ' 时'" /></el-select></el-form-item>
            </template>
            <el-button type="primary" :disabled="reading || !!readError" @click="save(t)">保存策略</el-button><el-button @click="editing = ''; error = ''">取消编辑</el-button>
          </el-form>
        </div>
        <div v-else class="controls">
          <el-button text :aria-expanded="details === t.template_id" @click="details = details === t.template_id ? '' : t.template_id">{{ details === t.template_id ? '收起记录' : '查看记录' }}</el-button>
          <el-button text :disabled="!!writing || !!editing || !!readError" @click="emit('verify', t.company)">选单验证</el-button>
          <el-button :disabled="!!writing || !!editing || !!readError || reading" @click="edit(t)">编辑策略</el-button>
          <el-button v-if="!t.paused" :disabled="!!writing || !!editing || !!readError || reading" @click="update(t, { paused: true }, '该模板已暂停；已收录记录保留。')">暂停同步</el-button>
          <el-button v-else :disabled="!canResume(t)" @click="askResume(t)">恢复同步</el-button>
        </div>
        <SiNotice v-if="error && feedbackFor === t.template_id" type="error" title="操作未完成" :description="error" />
        <p v-if="notice && feedbackFor === t.template_id" class="hint" role="status">{{ notice }}</p>
      </article>
      <el-dialog v-model="resumeOpen" title="恢复 OA 同步？" width="min(420px, calc(100vw - 32px))"
        align-center append-to-body @closed="resumeTarget = null">
        <template v-if="resumeTarget">
          <p class="resume-note">仅从 OA 读取报销单和发票附件，不会修改原单据。</p>
          <dl class="resume-scope">
            <dt>公司</dt><dd>{{ resumeTarget.company }}</dd>
            <dt>历史起始日</dt><dd><time :datetime="resumeTarget.history_start ?? undefined">{{ resumeTarget.history_start }}</time></dd>
          </dl>
        </template>
        <template #footer>
          <el-button @click="resumeOpen = false">取消</el-button>
          <el-button type="primary" :disabled="!resumeTarget || !canResume(resumeTarget)" @click="confirmResume">恢复同步</el-button>
        </template>
      </el-dialog>
    </template>
  </SettingSection>
</template>

<style scoped>
.sync-switch { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; padding: 8px 12px; border-radius: var(--si-radius-md); background: var(--si-surface-2); }
.sync-switch .hint { margin: 4px 0 0; }
.metrics { display: grid; grid-template-columns: 1fr 1.24fr 1fr; gap: 8px 16px; margin: 12px 0; font-variant-numeric: tabular-nums; }
.metrics dt, .metrics .caption, .warning { font: var(--si-font-meta); color: var(--si-ink-3); }
.metrics dd { margin: 4px 0 0; font: var(--si-font-body); overflow-wrap: anywhere; }
.warning { color: var(--si-warn-ink); margin: 4px 0; }
header h3, header :deep(.si-badge) { max-width: 100%; overflow-wrap: anywhere; white-space: normal; }
.controls :deep(.el-button) { margin: 0; }
@container (max-width: 720px) { .metrics { grid-template-columns: 1fr; } }
@container (min-width: 721px) {
  .sync-template { display: grid; grid-template-columns: minmax(0, 1fr) auto; column-gap: 8px; }
  .sync-template > * { grid-column: 1 / -1; }
  .sync-template > header { grid-column: 1; min-width: 0; }
  .sync-template > .controls { grid-area: 1 / 2; margin: 0; }
  .sync-template .metrics { margin: 8px 0 0; }
}
.sync-template { padding: 12px 0; border-bottom: 1px solid var(--si-hair-faint); }
.sync-template:last-of-type { border-bottom: none; padding-bottom: 0; }
header, .controls { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
h3 { margin: 0; font: var(--si-font-h3); color: var(--si-ink-1); }
.hint { font: var(--si-font-meta); color: var(--si-ink-3); margin: 8px 0; }
.controls, .el-form { margin-top: 12px; }
.el-select { max-width: 220px; }
.resume-note { margin: 0; }
.resume-scope {
  display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 8px 16px;
  margin: 16px 0 4px; padding: 16px; border-radius: var(--si-radius-md);
  background: var(--si-surface-2);
}
.resume-scope dt { color: var(--si-ink-3); }
.resume-scope dd { margin: 0; font: var(--si-font-h4); color: var(--si-ink-1); overflow-wrap: anywhere; }
.resume-scope time { white-space: nowrap; font-variant-numeric: tabular-nums; }
@media (max-width: 420px) {
  .resume-scope { grid-template-columns: minmax(0, 1fr); gap: 4px; }
  .resume-scope dt:not(:first-child) { margin-top: 8px; }
}
</style>
