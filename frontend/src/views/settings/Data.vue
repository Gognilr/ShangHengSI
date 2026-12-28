<script setup lang="ts">
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import {
  adminDataApi,
  adminUsersApi,
  type BackupRecords,
  type OutboundDetail,
  type OutboundRow,
  type SystemStatus,
  type RetentionSettings,
  type RetentionForecast,
  type AuditRow,
  type UserRow,
} from '@/api/admin'
import {
  ASSIST_MODE_LABELS,
  ASSIST_REASON_LABELS,
  ASSIST_SESSION_STATUS_LABELS,
  assistApi,
  assistEndReasonLabel,
  type AssistSession,
} from '@/api/assist'
import { ApiError } from '@/api/http'
import { useAuthStore } from '@/stores/auth'
import EmptyState from '@/components/EmptyState.vue'
import TableSkeleton from '@/components/TableSkeleton.vue'
import SettingSection from '@/components/SettingSection.vue'
import SaveState from '@/components/SaveState.vue'
import SiStack, { type StackSeg } from '@/components/ui/SiStack.vue'
import SiSpark from '@/components/ui/SiSpark.vue'
import { DatabaseBackup } from '@lucide/vue'
import { useAutoSave } from '@/utils/autosave'
import { useTableMaxHeight } from '@/utils/tableHeight'
import {
  BACKUP_STATUS_TAG,
  OUTBOUND_STATUS,
  LLM_PURPOSE,
  OUTBOUND_STATUS_TAG,
  backupStatusLabel,
  backupTriggerLabel,
  llmPurposeLabel,
  outboundStatusLabel,
  toOptions,
  AUDIT_ACTION,
  auditActionLabel,
  auditTargetLabel,
} from '@/utils/labels'
import { formatDateTime } from '@/utils/time'

const auth = useAuthStore()
const errText = (e: unknown, fallback: string) => (e instanceof ApiError ? e.message : fallback)

/** 字节数显示为 MB / GB，保留 1 位小数。 */
function formatBytes(n: number | null | undefined): string {
  if (n === null || n === undefined) return '—'
  const gb = n / 1024 ** 3
  if (gb >= 1) return `${gb.toFixed(1)} GB`
  return `${(n / 1024 ** 2).toFixed(1)} MB`
}

// ---- ① 备份 ----
const backup = reactive({ time: '02:00', keep: 7 })
const records = ref<BackupRecords | null>(null)
const backupLoading = ref(false)
const backupError = ref('')
const backupBase = reactive({ time: '02:00', keep: 7 })
const backupStarting = ref(false)
let backupLoaded = false

async function loadBackup() {
  backupLoading.value = true
  backupError.value = ''
  try {
    const [s, r] = await Promise.all([adminDataApi.getBackupSettings(), adminDataApi.backupRecords()])
    backup.time = backupBase.time = s.time
    backup.keep = backupBase.keep = s.keep
    backupLoaded = true
    records.value = r
  } catch (e) {
    backupError.value = `加载失败：${errText(e, '请刷新页面')}`
  } finally {
    backupLoading.value = false
  }
}

const backupDirty = () => backupLoaded && typeof backup.keep === 'number' && !!backup.time && (backup.time !== backupBase.time || backup.keep !== backupBase.keep)
async function saveBackup() {
  if (!backupDirty()) return
  const s = await adminDataApi.saveBackupSettings(backup.time, backup.keep)
  backupBase.time = s.time
  backupBase.keep = s.keep
  await auth.refresh()
}
// 时间选择改动即保存，份数停顿 1 秒后保存（V31-U5F-06 17）
const backupSave = useAutoSave(saveBackup)
watch(() => [backup.time, backup.keep] as const, ([time], [oldTime]) => { if (backupDirty()) backupSave.schedule(time !== oldTime ? 0 : 1000) })

// 点击“立即备份”后每 3 秒刷新记录，直到出现新的、已结束的记录；离开页面停止（SPEC 21）
let timer: ReturnType<typeof setInterval> | null = null
let baselineId = 0
let polls = 0
const MAX_POLLS = 200
const polling = ref(false)

function stopPolling() {
  if (timer !== null) clearInterval(timer)
  timer = null
  polling.value = false
}

async function pollOnce() {
  try {
    records.value = await adminDataApi.backupRecords()
  } catch {
    return // 网络错误不打断轮询
  }
  polls += 1
  const latest = records.value.latest
  const finished = latest !== null && latest.id > baselineId && latest.status !== 'running'
  if (finished || polls >= MAX_POLLS) {
    stopPolling()
    await auth.refresh()
  }
}

async function runBackup() {
  backupStarting.value = true
  try {
    baselineId = records.value?.latest?.id ?? 0
    await adminDataApi.runBackup()
    ElMessage.success('已开始备份')
    polls = 0
    polling.value = true
    if (timer === null) timer = setInterval(() => void pollOnce(), 3000)
    await pollOnce()
  } catch (e) {
    ElMessage.error(errText(e, '无法开始备份，请稍后重试'))
  } finally {
    backupStarting.value = false
  }
}

// ---- ② 原件保留期限 ----
const retention = reactive<RetentionSettings>({ temp_idle_hours: 24, original_days: 30, result_days: 365, outbound_days: 180, audit_days: 0, unfinished_days: 30 })
const retentionLoaded = ref(false)
const retentionOptions = [30, 90, 180, 365, 0]
const retentionFields: { key: keyof RetentionSettings; label: string }[] = [
  { key: 'original_days', label: '原件与原文' }, { key: 'result_days', label: '审核结果与对话' },
  { key: 'outbound_days', label: '外发记录正文' }, { key: 'audit_days', label: '审计日志' },
  { key: 'unfinished_days', label: '未完成任务' },
]
const retentionBase = reactive<RetentionSettings>({ ...retention })
const retentionError = ref('')

async function loadRetention() {
  retentionError.value = ''
  try {
    Object.assign(retention, await adminDataApi.getRetention())
    Object.assign(retentionBase, retention)
    retentionLoaded.value = true
  } catch (e) {
    retentionError.value = `加载失败：${errText(e, '请刷新页面')}`
  }
}

// 缩短保留期会删数据，须二次确认；其余档位改动即保存（V31-U5F-06 17）
const days = (n: number) => (n === 0 ? Infinity : n)
async function saveRetention() {
  const saved = await adminDataApi.saveRetention({ ...retention })
  Object.assign(retention, saved)
  Object.assign(retentionBase, saved)
  await auth.refresh()
}
const retentionSave = useAutoSave(saveRetention)
async function changeRetention(key: keyof RetentionSettings) {
  if (key === 'temp_idle_hours' && (!Number.isInteger(retention[key]) || retention[key] < 1 || retention[key] > 72)) { retention[key] = retentionBase[key]; return }
  if (retention[key] === retentionBase[key]) return
  if (days(retention[key]) < days(retentionBase[key])) {
    const label = key === 'temp_idle_hours' ? '临时原件' : retentionFields.find(f => f.key === key)?.label ?? ''
    const to = key === 'temp_idle_hours' ? `${retention[key]} 小时` : retention[key] === 0 ? '永久' : `${retention[key]} 天`
    try {
      await ElMessageBox.confirm(`将“${label}”的保留期缩短为 ${to}，${key === 'temp_idle_hours' ? '仅清理空闲的加密工作副本，历史报告与本机原件不受影响。' : '超期的数据会在之后的清理中删除，无法恢复。'}`, '缩短保留期', { type: 'warning', confirmButtonText: '确认缩短', cancelButtonText: '取消' })
    } catch { retention[key] = retentionBase[key]; return }
  }
  retentionSave.schedule(0)
}

// ---- ③ 外发记录 ----
const users = ref<UserRow[]>([])
const filters = reactive<{ user_id: string; range: [string, string] | null; status: string; purpose: OutboundRow['purpose'] | '' }>({
  user_id: '',
  range: null,
  status: '',
  purpose: '',
})
const logs = ref<OutboundRow[]>([])
const logTotal = ref(0)
const logPage = ref(1)
const logSize = ref(20)
const logLoading = ref(false)
const logLoaded = ref(false)
const auditLoaded = ref(false)
const tableMax = useTableMaxHeight(360)
const logError = ref('')
const drawer = ref(false)
const detail = ref<OutboundDetail | null>(null)
const detailLoading = ref(false)
const detailError = ref('')

async function loadLogs() {
  logLoading.value = true
  logError.value = ''
  try {
    const res = await adminDataApi.outboundLogs({
      purpose: filters.purpose || undefined,
      user_id: filters.user_id || undefined,
      from: filters.range?.[0],
      to: filters.range?.[1],
      status: filters.status || undefined,
      page: logPage.value,
    })
    logs.value = res.items
    logTotal.value = res.total
    logSize.value = res.page_size
  } catch (e) {
    logError.value = `加载失败：${errText(e, '请刷新页面')}`
  } finally {
    logLoading.value = false
    logLoaded.value = true
  }
}

function search() {
  logPage.value = 1
  void loadLogs()
}

async function openDetail(row: OutboundRow) {
  drawer.value = true
  detail.value = null
  detailError.value = ''
  detailLoading.value = true
  try {
    detail.value = await adminDataApi.outboundLog(row.id)
  } catch (e) {
    detailError.value = `加载失败：${errText(e, '请稍后重试')}`
  } finally {
    detailLoading.value = false
  }
}

// ---- ④ 系统状态 ----
const status = ref<SystemStatus | null>(null)
const statusLoading = ref(false)

async function loadStatus() {
  statusLoading.value = true
  try {
    status.value = await adminDataApi.systemStatus()
  } catch {
    status.value = null
  } finally {
    statusLoading.value = false
  }
}

// ---- ⑤ 只读审计日志 ----
const auditFilters = reactive<{ user_id: string; action: string; range: [string, string] | null }>({ user_id: '', action: '', range: null })
const auditRows = ref<AuditRow[]>([])
const auditTotal = ref(0)
const auditPage = ref(1)
const auditLoading = ref(false)
const auditError = ref('')
const selectedAudit = ref<AuditRow | null>(null)
const auditDrawer = ref(false)

function openAudit(row: AuditRow) {
  selectedAudit.value = row
  auditDrawer.value = true
}

async function loadAudit() {
  auditLoading.value = true
  auditError.value = ''
  try {
    const result = await adminDataApi.auditLogs({ user_id: auditFilters.user_id || undefined, action: auditFilters.action || undefined,
      from: auditFilters.range?.[0], to: auditFilters.range?.[1], page: auditPage.value })
    auditRows.value = result.items
    auditTotal.value = result.total
  } catch (e) {
    auditError.value = `加载失败：${errText(e, '请刷新页面')}`
  } finally { auditLoading.value = false; auditLoaded.value = true }
}

function searchAudit() {
  auditPage.value = 1
  void loadAudit()
}

// ---- ⑥ 远程协助记录（复用 sys.audit 权限，仅展示会话元数据） ----
const assistRows = ref<AssistSession[]>([])
const assistTotal = ref(0)
const assistPage = ref(1)
const assistLoading = ref(false)
const assistLoaded = ref(false)
const assistError = ref('')

async function loadAssistAudit() {
  assistLoading.value = true
  assistError.value = ''
  try {
    const res = await assistApi.listAudit({ page: assistPage.value, page_size: 20 })
    assistRows.value = res.items
    assistTotal.value = res.total
  } catch (e) {
    assistError.value = `加载失败：${errText(e, '请刷新页面')}`
  } finally {
    assistLoading.value = false
    assistLoaded.value = true
  }
}

// ---- 主图（二版 6.28）：存储构成分段条、未来 30 天到期时间轴、备份状态一行 ----
const forecast = ref<RetentionForecast | null>(null)
async function loadForecast() { try { forecast.value = await adminDataApi.retentionForecast() } catch { forecast.value = null } }
const storageSegs = computed<StackSeg[]>(() => status.value ? [
  { key: 'files', label: '原件', value: status.value.files_bytes ?? 0, color: 'var(--si-m-review)' },
  { key: 'db', label: '数据库', value: status.value.db_bytes ?? 0, color: 'var(--si-m-trans)' },
  { key: 'backup', label: '备份', value: status.value.backup_dir_bytes ?? 0, color: 'var(--si-ink-4)' },
] : [])
const storageTotal = computed(() => storageSegs.value.reduce((n, s) => n + s.value, 0))
const sparkDays = computed(() => (forecast.value?.counts ?? []).map((v, i) => {
  const d = new Date(`${forecast.value!.start}T00:00:00`)
  d.setDate(d.getDate() + i)
  const date = `${d.getMonth() + 1}-${String(d.getDate()).padStart(2, '0')}`
  return { date, label: date, value: v, weekend: [0, 6].includes(d.getDay()) }
}))
// 备份卷剩余空间不足三次备份（V351-C-01）
const backupLow = computed(() => !!status.value && status.value.backup_free_bytes != null && !!status.value.latest_backup_bytes && status.value.backup_free_bytes < status.value.latest_backup_bytes * 3)
const backupCopies = computed(() => status.value?.backup_free_bytes != null && status.value.latest_backup_bytes ? Math.floor(status.value.backup_free_bytes / status.value.latest_backup_bytes) : 0)

const canData = computed(() => auth.can('sys.data'))
const canAudit = computed(() => auth.can('sys.audit'))

onMounted(async () => {
  // 分区按权限点显示：备份与保留期用 sys.data，外发记录与审计日志用 sys.audit
  if (canData.value) {
    void loadBackup()
    void loadRetention()
    void loadStatus()
    void loadForecast()
  }
  if (canAudit.value) {
    void loadLogs()
    void loadAudit()
    void loadAssistAudit()
  }
  if (!canAudit.value || !auth.can('sys.accounts')) return
  try {
    users.value = (await adminUsersApi.list()).items
  } catch {
    users.value = [] // 用户下拉取不到时仍可按其他条件筛选
  }
})

onBeforeUnmount(stopPolling)
</script>

<template>
  <div class="settings-page">
    <div class="panel setting-panel">
      <template v-if="auth.can('sys.data')">
        <section class="card hero"><div class="hrow"><b>存储构成</b><span class="num tot">共 {{ formatBytes(storageTotal) }}</span></div>
          <SiStack v-if="status && storageTotal" :segments="storageSegs" :pickable="false" />
          <p v-else class="hint">{{ statusLoading ? '正在统计存储用量' : '暂无存储用量数据' }}</p></section>
        <section class="card hero"><div class="hrow"><b>未来 30 天到期</b><span class="hint tot">只计件数 · 共 <b class="num">{{ forecast?.total ?? 0 }}</b> 件</span></div>
          <SiSpark v-if="forecast" :days="sparkDays" color="var(--si-m-review)" :height="60" aria-label="未来 30 天每天到期的任务件数" class="ret" />
          <div v-if="forecast" class="retax"><span>今天</span><span>{{ sparkDays[7]?.date }}</span><span>{{ sparkDays[14]?.date }}</span><span>{{ sparkDays[21]?.date }}</span><span>{{ sparkDays[29]?.date }}</span></div></section>
        <section class="card hero bk"><span class="si-mod-icon" style="--mc: var(--si-ok); --mc-soft: var(--si-ok-soft)"><DatabaseBackup :size="20" :stroke-width="1.75" /></span>
          <div class="grow"><b>最近一次备份 · {{ records?.latest ? formatDateTime(records.latest.finished_at ?? records.latest.started_at) : '尚无记录' }}</b>
            <div v-if="records?.latest" class="hint">{{ backupStatusLabel(records.latest.status) }}<template v-if="records.latest.size_bytes != null"> · {{ formatBytes(records.latest.size_bytes) }}</template><template v-if="records.free_bytes != null"> · 备份卷剩余 {{ formatBytes(records.free_bytes) }}</template></div></div>
          <el-button size="small" :loading="backupStarting || polling" @click="runBackup">{{ polling ? '备份进行中……' : '立即备份' }}</el-button></section>
        <SiNotice v-if="backupLow" type="warning" :closable="false" title="备份卷剩余空间不足三次备份" :description="`按最近一次备份大小估算只够再存 ${backupCopies} 份。请清理旧备份或扩容备份卷。`" class="gap" />
      </template>
      <SettingSection v-if="auth.can('sys.data')" title="备份" description="每天定时备份数据，超出份数的最旧备份自动删除。">
      <SiNotice v-if="backupError" type="error" :closable="false" :title="backupError" />
      <div v-loading="backupLoading">
        <el-form label-width="110px" @submit.prevent>
          <el-form-item label="备份时间">
            <el-time-picker v-model="backup.time" format="HH:mm" value-format="HH:mm" :clearable="false" />
          </el-form-item>
          <el-form-item label="保留份数">
            <el-input-number v-model="backup.keep" :min="1" :max="60" />
            <span class="hint inline">1–60 份，超出的最旧备份会被自动删除</span>
            <SaveState :status="backupSave.status.value" :message="backupSave.message.value" @retry="backupSave.retry()" />
          </el-form-item>
          <el-form-item label="备份目录">
            <span>{{ records?.dir ?? '—' }}</span>
          </el-form-item>
          <el-form-item label="剩余空间">
            <span>{{ records?.free_bytes == null ? '—（尚无成功备份的统计）' : formatBytes(records.free_bytes) }}</span>
            <span v-if="records?.free_measured_at" class="hint inline">（{{ formatDateTime(records.free_measured_at) }} 备份时统计）</span>
          </el-form-item>
          <el-form-item label="最近一次">
            <template v-if="records?.latest">
              <SiBadge :tone="BACKUP_STATUS_TAG[records.latest.status]">
                {{ backupStatusLabel(records.latest.status) }}
              </SiBadge>
              <span class="inline">{{ formatDateTime(records.latest.finished_at ?? records.latest.started_at) }}</span>
              <span v-if="records.latest.file_name" class="inline">{{ records.latest.file_name }}（{{ formatBytes(records.latest.size_bytes) }}）</span>
            </template>
            <span v-else class="hint">尚无备份记录</span>
          </el-form-item>
        </el-form>
        <div class="actions">
          <el-button :loading="backupStarting || polling" @click="runBackup">{{ polling ? '备份进行中……' : '立即备份' }}</el-button>
        </div>
      </div>
    </SettingSection>
      <SettingSection v-if="auth.can('sys.data')" title="备份记录" description="最近 20 条备份的结果。" stacked>
        <el-table :data="records?.items ?? []" size="small">
          <template #empty><EmptyState compact title="尚无备份记录" /></template>
          <el-table-column label="开始时间" width="160" class-name="num">
            <template #default="{ row }">{{ formatDateTime(row.started_at) }}</template>
          </el-table-column>
          <el-table-column label="方式" width="70">
            <template #default="{ row }">{{ backupTriggerLabel(row.trigger) }}</template>
          </el-table-column>
          <el-table-column label="状态" width="90">
            <template #default="{ row }">
              <SiBadge :tone="BACKUP_STATUS_TAG[row.status]">{{ backupStatusLabel(row.status) }}</SiBadge>
            </template>
          </el-table-column>
          <el-table-column label="文件名" min-width="180" show-overflow-tooltip>
            <template #default="{ row }">{{ row.file_name ?? '—' }}</template>
          </el-table-column>
          <el-table-column label="大小" width="100" class-name="num">
            <template #default="{ row }">{{ row.size_bytes === null ? '—' : formatBytes(row.size_bytes) }}</template>
          </el-table-column>
          <el-table-column label="说明" min-width="160">
            <template #default="{ row }">
              <span v-if="row.error_message" class="danger">{{ row.error_message }}</span>
              <span v-else>—</span>
            </template>
          </el-table-column>
        </el-table>
      </SettingSection>

      <SettingSection v-if="auth.can('sys.data')" title="数据保留" description="原件、审核结果和各类记录的保留期限。">
      <SiNotice v-if="retentionError" type="error" :closable="false" :title="retentionError" />
      <el-form label-width="110px" @submit.prevent>
        <el-form-item label="临时原件空闲期">
          <el-input-number v-model="retention.temp_idle_hours" aria-label="临时原件空闲小时" :min="1" :max="72" :step="1" :precision="0" :disabled="!retentionLoaded" @change="changeRetention('temp_idle_hours')" />
          <span class="hint inline">小时（1–72，默认 24）。仅影响本地保留任务在公司服务器上的加密工作副本。</span>
        </el-form-item>
        <el-form-item v-for="field in retentionFields" :key="field.key" :label="field.label">
          <el-select v-model="retention[field.key]" :disabled="!retentionLoaded" class="retention-select" :aria-label="field.label" @change="changeRetention(field.key)">
            <el-option v-if="!retentionOptions.includes(retention[field.key])" :value="retention[field.key]" :label="`${retention[field.key]} 天（旧版设置）`" />
            <el-option v-for="days in retentionOptions" :key="days" :value="days" :label="days === 0 ? '永久' : `${days} 天`" />
          </el-select>
          <span v-if="!retentionOptions.includes(retention[field.key])" class="hint inline">请改选一个档位</span>
        </el-form-item>
      </el-form>
      <SaveState :status="retentionSave.status.value" :message="retentionSave.message.value" @retry="retentionSave.retry()" />
      <div class="hint">
        原件到期后不能重新审核和追问，且联动清除该任务的外发正文；审核结果到期或任务删除后整个任务及外发正文清除，仅保留统计元数据。未完成任务按无活动时间清理。旧备份中的数据会保留至备份被轮换删除。
      </div>
    </SettingSection>



      <SettingSection v-if="canAudit" title="外发记录" description="仅展示外发元数据与拦截类别。正文加密留存，仅任务所有者本人可在保留期内于对应轮次查阅。" stacked>
      <div class="filters">
        <el-select aria-label="全部用户" v-model="filters.user_id" clearable filterable placeholder="全部用户" class="user-filter" @change="search">
          <el-option v-for="u in users" :key="u.id" :label="u.display_name" :value="u.id" />
        </el-select>
        <el-date-picker
          v-model="filters.range"
          type="daterange"
          value-format="YYYY-MM-DD"
          range-separator="至"
          start-placeholder="开始日期"
          end-placeholder="结束日期"
          class="date-filter"
          @change="search"
        />
        <el-select v-model="filters.purpose" clearable placeholder="全部用途" aria-label="外发用途" class="status-filter" @change="search">
          <el-option v-for="o in toOptions(LLM_PURPOSE)" :key="o.value" :label="o.label" :value="o.value" />
        </el-select>
        <el-select aria-label="全部状态" v-model="filters.status" clearable placeholder="全部状态" class="status-filter" @change="search">
          <el-option v-for="o in toOptions(OUTBOUND_STATUS)" :key="o.value" :label="o.label" :value="o.value" />
        </el-select>
      </div>
      <SiNotice v-if="logError" type="error" :closable="false" :title="logError" />
      <TableSkeleton v-if="!logLoaded" :columns="['170px', '110px', '1fr', '90px', '130px', '80px', '90px']" />
      <el-table v-else v-loading="logLoading" :data="logs" size="small" :max-height="tableMax" @row-click="openDetail">
        <template #empty><EmptyState compact title="没有符合条件的外发记录" description="可调整上方筛选条件。" /></template>
        <el-table-column label="时间" width="160" class-name="num">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="用户" width="110">
          <template #default="{ row }">{{ row.user_name ?? '—' }}</template>
        </el-table-column>
        <el-table-column label="任务" min-width="160" show-overflow-tooltip>
          <template #default="{ row }">{{ row.task_title ?? '—' }}</template>
        </el-table-column>
        <el-table-column label="用途" width="90">
          <template #default="{ row }">{{ llmPurposeLabel(row.purpose) }}</template>
        </el-table-column>
        <el-table-column prop="model_name" label="模型" width="130" />
        <el-table-column prop="chars" label="字数" width="80" class-name="num" />
        <el-table-column label="耗时" width="84" class-name="num">
          <template #default="{ row }">{{ row.duration_ms == null ? '—' : `${row.duration_ms} ms` }}</template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <SiBadge :tone="OUTBOUND_STATUS_TAG[row.status]">{{ outboundStatusLabel(row.status) }}</SiBadge>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination
        v-if="logTotal > logSize"
        v-model:current-page="logPage"
        class="pager"
        :page-size="logSize"
        :total="logTotal"
        layout="total, prev, pager, next"
        @current-change="loadLogs"
      />
      <div class="hint">点击一行查看外发元数据、关联号与拦截类别；常规审计接口不展示外发或返回正文。</div>
    </SettingSection>

      <SettingSection v-if="canAudit" title="审计日志" description="关键操作的记录，用于追溯。" stacked>
      <div class="filters">
        <el-select aria-label="全部用户" v-model="auditFilters.user_id" clearable filterable placeholder="全部用户" class="user-filter" @change="searchAudit">
          <el-option v-for="u in users" :key="u.id" :label="u.display_name" :value="u.id" />
        </el-select>
        <el-select aria-label="全部动作" v-model="auditFilters.action" clearable placeholder="全部动作" class="status-filter" @change="searchAudit">
          <el-option v-for="option in toOptions(AUDIT_ACTION)" :key="option.value" :label="option.label" :value="option.value" />
        </el-select>
        <el-date-picker v-model="auditFilters.range" type="daterange" value-format="YYYY-MM-DD" range-separator="至" start-placeholder="开始日期" end-placeholder="结束日期" class="date-filter" @change="searchAudit" />
      </div>
      <SiNotice v-if="auditError" type="error" :closable="false" :title="auditError" />
      <TableSkeleton v-if="!auditLoaded" :columns="['170px', '100px', '120px', '1fr', '1fr', '110px']" />
      <el-table v-else v-loading="auditLoading" :data="auditRows" class="audit-table" size="small" :max-height="tableMax">
        <template #empty><EmptyState compact title="没有符合条件的审计日志" description="可调整上方筛选条件。" /></template>
        <el-table-column label="时间" width="160" class-name="num"><template #default="{ row }">{{ formatDateTime(row.created_at) }}</template></el-table-column>
        <el-table-column label="用户" width="100"><template #default="{ row }">{{ row.user_name ?? '—' }}</template></el-table-column>
        <el-table-column label="动作" width="120"><template #default="{ row }">{{ auditActionLabel(row.action) }}</template></el-table-column>
        <el-table-column label="对象" min-width="150"><template #default="{ row }">{{ row.target_type ? auditTargetLabel(row.target_type) : '—' }} / {{ row.target_id ?? '—' }}</template></el-table-column>
        <el-table-column label="详情" min-width="180"><template #default="{ row }"><span class="audit-detail">{{ JSON.stringify(row.detail) }}</span></template></el-table-column>
        <el-table-column width="76"><template #default="{ row }"><el-button link @click="openAudit(row)">查看</el-button></template></el-table-column>
        <el-table-column label="IP" min-width="110"><template #default="{ row }">{{ row.ip ?? '—' }}</template></el-table-column>
      </el-table>
      <el-pagination v-if="auditTotal > 20" v-model:current-page="auditPage" class="pager" :page-size="20" :total="auditTotal" layout="total, prev, pager, next" @current-change="loadAudit" />
    </SettingSection>

      <SettingSection v-if="canAudit" title="远程协助记录" description="按会话记录局域网远程协助的发起人、受助终端、权限变更与结束原因，不含画面、键鼠输入或协商原文。" stacked>
        <SiNotice v-if="assistError" type="error" :closable="false" :title="assistError" />
        <TableSkeleton v-if="!assistLoaded" :columns="['155px', '130px', '150px', '120px', '110px', '1fr']" />
        <el-table v-else v-loading="assistLoading" :data="assistRows" size="small" :max-height="tableMax">
          <template #empty><EmptyState compact title="暂无远程协助记录" description="仅在管理员通过 Windows 桌面客户端发起局域网远程协助后产生记录。" /></template>
          <el-table-column label="发起时间" width="155" class-name="num">
            <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
          </el-table-column>
          <el-table-column label="管理员 / 终端" min-width="150">
            <template #default="{ row }">
              <div>{{ row.admin_display_name || row.admin_username || '—' }}</div>
              <div class="hint">{{ row.admin_device_name }}<template v-if="row.admin_ip"> · {{ row.admin_ip }}</template></div>
            </template>
          </el-table-column>
          <el-table-column label="受助人员 / 终端" min-width="150">
            <template #default="{ row }">
              <div>{{ row.target_display_name || row.target_username || '—' }}</div>
              <div class="hint">{{ row.target_device_name }}<template v-if="row.target_ip"> · {{ row.target_ip }}</template></div>
            </template>
          </el-table-column>
          <el-table-column label="原因" width="120">
            <template #default="{ row }">{{ ASSIST_REASON_LABELS[row.reason_category] ?? row.reason_category }}</template>
          </el-table-column>
          <el-table-column label="申请 / 批准权限" width="145">
            <template #default="{ row }">
              {{ ASSIST_MODE_LABELS[row.requested_mode] ?? row.requested_mode }} / {{ row.granted_mode ? (ASSIST_MODE_LABELS[row.granted_mode] ?? row.granted_mode) : '未批准' }}
            </template>
          </el-table-column>
          <el-table-column label="状态" width="88">
            <template #default="{ row }">
              <SiBadge :tone="row.status === 'active' ? 'success' : row.status === 'ended' ? 'neutral' : 'info'">
                {{ ASSIST_SESSION_STATUS_LABELS[row.status] ?? row.status }}
              </SiBadge>
            </template>
          </el-table-column>
          <el-table-column label="结束时间 / 原因" min-width="180">
            <template #default="{ row }">
              <div v-if="row.ended_at" class="num">{{ formatDateTime(row.ended_at) }}</div>
              <div class="hint">{{ assistEndReasonLabel(row.end_reason) }}</div>
            </template>
          </el-table-column>
        </el-table>
        <el-pagination
          v-if="assistTotal > 20"
          v-model:current-page="assistPage"
          class="pager"
          :page-size="20"
          :total="assistTotal"
          layout="total, prev, pager, next"
          @current-change="loadAssistAudit"
        />
      </SettingSection>
    </div>
    <el-drawer v-model="auditDrawer" title="审计日志详情" size="min(560px, 100vw)" @closed="selectedAudit = null">
      <template v-if="selectedAudit">
        <p>{{ formatDateTime(selectedAudit.created_at) }} · {{ auditActionLabel(selectedAudit.action) }} · {{ selectedAudit.user_name ?? '—' }}</p>
        <p>{{ selectedAudit.target_type ? auditTargetLabel(selectedAudit.target_type) : '—' }} / {{ selectedAudit.target_id ?? '—' }}</p>
        <pre class="plain">{{ JSON.stringify(selectedAudit.detail, null, 2) }}</pre>
      </template>
    </el-drawer>
    <el-drawer v-model="drawer" title="外发记录元数据" direction="rtl" size="560px">
      <SiNotice v-if="detailError" type="error" :closable="false" :title="detailError" />
      <div v-loading="detailLoading">
        <template v-if="detail">
          <el-descriptions border size="small" :column="1">
            <el-descriptions-item label="关联号"><span class="num">{{ detail.correlation_id }}</span></el-descriptions-item>
            <el-descriptions-item label="时间">{{ formatDateTime(detail.created_at) }}</el-descriptions-item>
            <el-descriptions-item label="用户">{{ detail.user_name ?? '—' }}</el-descriptions-item>
            <el-descriptions-item label="任务">{{ detail.task_title ?? '—' }}</el-descriptions-item>
            <el-descriptions-item label="用途 / 模型">{{ llmPurposeLabel(detail.purpose) }} / {{ detail.model_name }}</el-descriptions-item>
            <el-descriptions-item label="状态">{{ outboundStatusLabel(detail.status) }}</el-descriptions-item>
            <el-descriptions-item label="请求字数"><span class="num">{{ detail.chars }}</span></el-descriptions-item>
            <el-descriptions-item label="Token 用量"><span class="num">{{ detail.tokens_in }} / {{ detail.tokens_out }}</span></el-descriptions-item>
            <el-descriptions-item label="耗时"><span class="num">{{ detail.duration_ms == null ? '—' : `${detail.duration_ms} ms` }}</span></el-descriptions-item>
            <el-descriptions-item label="费用"><span class="num">{{ detail.cost == null ? '未收录价格' : `¥${detail.cost}` }}</span></el-descriptions-item>
          </el-descriptions>
          <SiNotice v-if="detail.block_reason" class="gap" type="warning" :closable="false" title="拦截原因（类别和位置）" :description="detail.block_reason" />
          <SiNotice v-if="detail.error_summary" class="gap" type="error" :closable="false" :title="detail.error_code ? `错误类型（${detail.error_code}）` : '错误类型'" :description="detail.error_summary" />
          <SiNotice v-if="detail.body_notice" class="gap" type="info" :closable="false" title="正文访问与留存说明" :description="detail.body_notice" />
        </template>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped>
h3 {
  margin: 20px 0 16px;
  font: var(--si-font-h2);
}
h3.first {
  margin-top: 0;
}
.inline {
  margin-left: 12px;
}
.danger {
  color: var(--el-color-danger);
}
.audit-table :deep(.el-table__row) { height: 44px; cursor: default; }
.audit-table :deep(.cell), .audit-detail { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.retention-select { width: 220px; }
.pager {
  margin-top: 12px;
  justify-content: flex-end;
}
.plain {
  margin: 0;
  padding: 8px 12px;
  background: var(--el-fill-color-light);
  white-space: pre-wrap;
  word-break: break-all;
  font-family: inherit;
  font-size: calc(13px * var(--si-fs));
  max-height: 320px;
  overflow: auto;
}
:deep(.el-table__row) {
  cursor: pointer;
}
.user-filter { width: 160px; }
.date-filter { width: 260px; }
.status-filter { width: 140px; }
.filters { flex-wrap: wrap; }
.actions { padding-top: 20px; border-top: 1px solid var(--el-border-color-lighter); }
.card { background: var(--si-surface-1); border: 1px solid var(--si-hair); border-radius: var(--si-radius-card); box-shadow: var(--si-shadow-1); }
.hero { margin-bottom: 16px; padding: 18px 22px; }
.hrow { display: flex; align-items: center; margin-bottom: 12px; }
.hrow b { color: var(--si-ink-1); font: var(--si-font-h4); }
.hrow .tot { margin-left: auto; color: var(--si-ink-2); }
.hrow .tot b { font: 600 14px var(--si-font-mono); }
.ret { display: flex; width: 100%; }
.retax { display: flex; justify-content: space-between; margin-top: 6px; color: var(--si-ink-4); font: 11.5px var(--si-font-mono); }
.bk { display: flex; align-items: center; gap: 16px; padding: 16px 20px; }
.bk b { color: var(--si-ink-1); font: var(--si-font-label); font-weight: 600; }
.grow { flex: 1; min-width: 0; }
</style>
