<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { invoiceSync, type CompanyCoverageItem, type SyncIssueReason, type SyncPolicy, type SyncTemplate, type SyncView } from '@/api/invoiceSync'
import { ApiError } from '@/api/http'
import { formatDateTimeMinute, formatClock } from '@/utils/time'
import InvoiceOaAttachmentDrawer from '@/components/invoice/InvoiceOaAttachmentDrawer.vue'
import SettingSection from '@/components/SettingSection.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiCardSkeleton from '@/components/ui/SiCardSkeleton.vue'
import OaParameterHelp from './OaParameterHelp.vue'
import SiNotice from '@/components/ui/SiNotice.vue'

const data = ref<SyncView | null>(null)
const reading = ref(false)
const writing = ref('')
const editing = ref('')
const error = ref('')
const notice = ref('')
const feedbackFor = ref('')

const start = ref('')
const lifecycle = ref<'active' | 'legacy'>('active')
const endDate = ref('')
const limited = ref(false)
const from = ref<number | null>(null)
const until = ref<number | null>(null)
const hours = Array.from({ length: 24 }, (_, i) => i)

const props = defineProps<{ connectionPending?: boolean; revision?: number }>()
const emit = defineEmits<{ verify: [templateId: string]; setup: [key: 'connection' | 'sources'] }>()
const readError = ref('')
const seen = ref('')
const details = ref('')
const editRevision = ref('')

const drawerOpen = ref(false)
const drawerTemplate = ref<SyncTemplate | null>(null)

const modes = { drain: '表单与附件读取', backfill: '目录补扫', archive: '预归档查新', tracking: '在途复查', history: '历史补齐', incremental: '日常检查', paid: '已支付复查', unpaid: '待支付复查' }
const phases = { running: '进行中', queued: '排队中', stale: '心跳超时，待核对' }
const issueLabels: Record<SyncIssueReason, string> = {
  authorization: 'OA 授权或连接地址未放行，已自动暂停，请核对服务器连接后恢复',
  ocr: '等待服务器图片识别资源或非允许时段，将自动续跑',
  mapping: '表单字段显示名、支付标记或附件结构异常，请核对流程映射',
  network: '连接 OA 服务器超时或网络中断，将自动重试',
  download: '下载电子发票附件失败或长度校验不符，将自动重试',
  parse: '附件解析超时或处理异常，将自动重试',
  review: '部分单据或状态无法确认，请核对预归档目录、模板 ID 和 OA 流程状态，原有占用保留',
  retry: '本轮同步遇到临时异常，等待自动重试',
}
const windows = ['history', 'incremental'] as const

function scans(t: SyncTemplate) {
  return windows.map(mode => ({
    name: modes[mode],
    receipt: mode === 'history' ? t.history_receipt : t.incremental_receipt,
    slice: mode === 'history' ? t.history_slice : t.incremental_slice,
  }))
}

function changed(view: SyncView) {
  data.value = view
  seen.value = formatClock(new Date())
  readError.value = ''
  if (drawerTemplate.value) {
    const latest = view.templates.find(t => t.template_id === drawerTemplate.value?.template_id)
    if (latest) drawerTemplate.value = latest
  }
}

const confirming = ref(false)
const blocked = computed(() => readError.value || data.value?.blocked_reason || (props.connectionPending
  ? '请先保存或核对连接与来源，再开启或恢复同步。' : ''))
const resumeTarget = ref<SyncTemplate | null>(null)
const resumeOpen = ref(false)

function canResume(t: SyncTemplate) {
  return data.value?.live_allowed && !!data.value.revision && !blocked.value && !writing.value
    && !reading.value && !editing.value && t.enabled && t.paused && !!t.history_start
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
  void update(t, { paused: false }, '已恢复该流程同步，进度以服务器完成记录为准。')
}

const switchError = ref('')
let active = true
async function switchSync() {
  const view = data.value
  if (readError.value || !view?.revision || !confirming.value || writing.value || reading.value || editing.value) return
  if (!view.live_allowed && blocked.value) return
  confirming.value = false
  writing.value = 'switch'
  switchError.value = ''
  error.value = ''
  notice.value = ''
  try {
    const next = await invoiceSync.switchSync(!view.live_allowed, view.revision)
    if (active) changed(next)
  } catch (e) {
    if (active) {
      switchError.value = e instanceof ApiError && e.status === 403
        ? '当前账号没有管理发票与 OA 的权限，请核对授权。'
        : '未确认操作结果。请刷新状态，核对已保存的连接、来源和权限后再操作。'
    }
  } finally {
    if (active) writing.value = ''
  }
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
      data.value = null
      editing.value = ''
      details.value = ''
    }
    readError.value = data.value
      ? '刷新失败。下方是上次记录，不能确认当前状态，请刷新后操作。'
      : '未能读取同步状态，请检查网络与配置权限。'
  } finally {
    if (active && id === readId) reading.value = false
  }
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
  ++readId
  reading.value = false
  confirming.value = false
  resumeOpen.value = false
  void refresh()
})

function edit(t: SyncTemplate) {
  feedbackFor.value = t.template_id
  editRevision.value = data.value?.revision ?? ''
  editing.value = t.template_id
  start.value = t.history_start ?? ''
  lifecycle.value = t.history_end ? 'legacy' : 'active'
  endDate.value = t.history_end ?? ''
  from.value = t.ocr_start_hour
  until.value = t.ocr_end_hour
  limited.value = from.value !== null && until.value !== null
  error.value = ''
  notice.value = ''
}

async function showPolicy(templateIdOrCompany: string) {
  if (reading.value || readError.value || writing.value || editing.value) return
  const selected = data.value?.templates.find(
    t => t.template_id === templateIdOrCompany || t.company === templateIdOrCompany,
  )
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
    error.value = '设置已由其他操作变更。请核对后取消编辑并重新设置。'
    return
  }
  if (change.paused === false && !canResume(t)) return
  feedbackFor.value = t.template_id
  writing.value = t.template_id
  error.value = ''
  notice.value = ''
  try {
    const next = await invoiceSync.update(t.template_id, { ...change, revision: data.value.revision })
    if (active) {
      changed(next)
      editing.value = ''
      notice.value = done
    }
  } catch (e) {
    if (active) {
      error.value = e instanceof ApiError && e.status === 403
        ? '当前没有执行权限，请核对账号授权。'
        : e instanceof ApiError && e.status === 409
          ? '服务器记录已变更，或现有覆盖不允许此次修改。请取消编辑后刷新。'
          : e instanceof ApiError && e.code === 'OA_SYNC_END_BEFORE_START'
            ? '历史截止日不能早于历史起始日。'
            : '未确认变更成功。请检查日期、时段和权限，再刷新服务器状态。'
    }
  } finally {
    if (active) writing.value = ''
  }
}

async function save(t: SyncTemplate) {
  if (editing.value !== t.template_id) return
  if (limited.value && (from.value === null || until.value === null || from.value === until.value)) {
    error.value = '请为图片识别时段选择不同的起止整点。'
    return
  }
  if (!start.value) {
    error.value = '请先选择历史回溯起始日。'
    return
  }
  if (data.value?.today && start.value > data.value.today) {
    error.value = '历史起始日不能晚于今天。'
    return
  }
  if (lifecycle.value === 'legacy') {
    if (!endDate.value) {
      error.value = '旧流程请填写历史截止日（停用日期）。'
      return
    }
    if (endDate.value < start.value) {
      error.value = '历史截止日不能早于起始日。'
      return
    }
    if (data.value?.today && endDate.value > data.value.today) {
      error.value = '历史截止日不能晚于今天。'
      return
    }
  }
  const change: SyncPolicy = {
    ocr_start_hour: limited.value ? from.value : null,
    ocr_end_hour: limited.value ? until.value : null,
    history_end: lifecycle.value === 'legacy' ? endDate.value : null,
  }
  if (start.value && start.value !== t.history_start) {
    if (t.history_locked || t.covered_from) {
      error.value = '已有同步进度，不能改写起始日。'
      return
    }
    change.history_start = start.value
  }
  await update(t, change, '同步策略已保存。此操作不会自动恢复已暂停的同步。')
}

async function retryNow(t: SyncTemplate) {
  if (writing.value || reading.value || readError.value || !data.value) return
  feedbackFor.value = t.template_id
  writing.value = t.template_id
  error.value = ''
  notice.value = ''
  try {
    const next = await invoiceSync.retry(t.template_id)
    if (active) {
      changed(next)
      notice.value = '已清除重试等待并重新加入后台队列。'
    }
  } catch (e) {
    if (active) {
      error.value = e instanceof ApiError && e.message
        ? e.message
        : '未能发起立即重试，请刷新状态后再试。'
    }
  } finally {
    if (active) writing.value = ''
  }
}

function openAttachments(t: SyncTemplate) {
  drawerTemplate.value = t
  drawerOpen.value = true
}

function manual(reason: SyncIssueReason) {
  return ['authorization', 'mapping', 'review'].includes(reason)
}

function enabled(t: SyncTemplate) {
  return !!(data.value?.live_allowed && t.enabled && !t.paused && t.history_start && !t.archived && !readError.value)
}

function historyPct(p: NonNullable<SyncTemplate['archive_progress']>) {
  return p.history_total ? Math.floor(100 * (p.history_total - (p.history_pending ?? 0)) / p.history_total) : 0
}

function status(t: SyncTemplate) {
  if (readError.value) return '上次记录'
  if (!t.enabled) return '连接或来源未启用'
  if (!t.history_start) return '待设起始日'
  if (!data.value?.live_allowed) return '未开启'
  if (t.issues?.some(i => manual(i.reason))) return t.paused ? '已暂停 · 请人工检查' : '请人工检查'
  if (t.paused) return '已暂停'
  if (data.value.blocked_reason && !t.tasks?.length) return '请核对配置'
  if (t.unresolved_attachments > 0) return '附件需人工核对'
  if (t.tasks?.some(j => j.status === 'stale')) return '任务心跳超时'
  if (t.issues?.length) return '等待自动重试'
  if (t.monitored && t.archive_progress?.next_page) return '正在扫描目录'
  if (t.monitored && t.archive_progress?.history_pending) return '历史目录自动核对中'
  if (t.monitored && t.archive_progress?.retry) return '等待自动重试'
  if (t.monitored && (t.archive_progress?.waiting || t.archive_progress?.attachments)) return '后台自动处理中'
  if (t.archived) return '历史已归档完成'
  if (t.tasks?.length) return t.tasks.map(task => modes[task.mode] + phases[task.status]).join(' · ')
  if (t.covered_to && data.value?.today && t.covered_to >= data.value.today) return '已补齐至今日'
  return t.next_retry_at ? '等待重试' : '同步推进中'
}

function badgeTone(t: SyncTemplate) {
  if (readError.value) return 'neutral'
  if (t.issues?.some(i => manual(i.reason)) || t.unresolved_attachments > 0 || t.tasks?.some(j => j.status === 'stale')) return 'warn'
  if (!enabled(t) && !t.archived) return 'neutral'
  if (t.issues?.length || (t.monitored && (t.archive_progress?.next_page || t.archive_progress?.waiting || t.archive_progress?.attachments))) return 'brand'
  if (t.archived || (t.covered_to && data.value?.today && t.covered_to >= data.value.today && !t.paused && data.value.live_allowed && t.enabled)) return 'ok'
  if (!readError.value && !t.paused && data.value?.live_allowed && t.enabled) return 'brand'
  return 'neutral'
}

function progressPct(fromDate: string | null, toDate: string | null, targetDate: string | null) {
  if (!fromDate || !toDate || !targetDate) return 0
  const s = Date.parse(fromDate)
  const e = Date.parse(toDate)
  const t = Date.parse(targetDate)
  if (!Number.isFinite(s) || !Number.isFinite(e) || !Number.isFinite(t)) return 0
  if (t <= s) return e >= t ? 100 : 0
  return Math.max(2, Math.min(100, Math.round(((e - s) / (t - s)) * 100)))
}

function flowProgress(t: SyncTemplate) {
  const target = t.history_end || data.value?.today || null
  if (!t.history_start || !t.covered_to || !target) return 0
  return progressPct(t.history_start, t.covered_to, target)
}

function recentText(t: SyncTemplate) {
  if (t.archived) return '已归档（不再高频增量扫描）'
  const row = t.incremental_receipt
  if (row) return `${formatDateTimeMinute(row.at)} · 近 3 天返回 ${row.returned} 单`
  if (t.last_incremental_at) return formatDateTimeMinute(t.last_incremental_at)
  return '尚未执行'
}

interface CompanyGroup {
  company: string
  summary: CompanyCoverageItem | null
  flows: SyncTemplate[]
}

const groups = computed<CompanyGroup[]>(() => {
  const list = data.value?.templates ?? []
  const byCompany = new Map<string, SyncTemplate[]>()
  for (const t of list) {
    const arr = byCompany.get(t.company) ?? []
    arr.push(t)
    byCompany.set(t.company, arr)
  }
  const summaryMap = new Map((data.value?.companies ?? []).map(c => [c.company, c]))
  return Array.from(byCompany.entries()).map(([company, flows]) => ({
    company,
    summary: summaryMap.get(company) ?? null,
    flows,
  }))
})

function companyProgress(g: CompanyGroup) {
  const today = data.value?.today ?? null
  if (g.summary?.covered_from && g.summary.covered_to && today) {
    return progressPct(g.summary.covered_from, g.summary.covered_to, today)
  }
  if (g.flows.length === 1) return flowProgress(g.flows[0])
  return 0
}
</script>

<template>
  <SettingSection title="后台同步进度" :description="(seen ? '上次刷新 ' + seen + ' · ' : '') + '每 30 秒自动刷新；同公司的新旧流程覆盖区间会自动拼接。'">
    <template #actions>
      <el-button :disabled="reading || !!writing || confirming || resumeOpen" @click="refresh">刷新状态</el-button>
    </template>

    <SiNotice v-if="readError" type="error" title="同步状态未更新" :description="readError" />
    <SiCardSkeleton v-if="reading && !data" :count="1" />

    <template v-else-if="data">
      <div class="sync-switch" data-oa-switch>
        <div>
          <h3>{{ readError ? '上次调度记录' : data.live_allowed ? '后台同步已开启' : '后台同步未开启' }}</h3>
          <p class="hint" role="status" v-if="!readError">
            {{ blocked || (data.live_allowed
              ? '系统按公司自动补齐历史报销单；在用流程每 5 分钟检查近 3 天新增单据，旧流程补齐截止日后自动归档。'
              : '开启后各流程默认暂停；按流程确认起始日（旧流程可填截止日）后再分别恢复。') }}
          </p>
        </div>
        <el-button :type="data.live_allowed ? 'default' : 'primary'" :loading="writing === 'switch'"
          :disabled="!!readError || reading || !data.revision || (!data.live_allowed && !!blocked) || !!writing || !!editing"
          @click="confirming = true">{{ data.live_allowed ? '暂停后台同步' : '开启后台同步' }}</el-button>
      </div>

      <div v-if="data.blocked_reason && !readError" class="config-links">
        <el-button text @click="emit('setup', 'connection')">核对服务器连接</el-button>
        <el-button text @click="emit('setup', 'sources')">核对公司与流程</el-button>
      </div>
      <SiNotice v-if="switchError" type="error" title="请核对后台同步状态" :description="switchError" />

      <el-dialog v-model="confirming" width="min(420px, calc(100vw - 32px))" align-center append-to-body
        :title="data.live_allowed ? '暂停全部来源的后台同步？' : '开启后台同步？'">
        <p v-if="data.live_allowed">等待当前批次结束后暂停全部流程。已收录单据和同步进度保留，恢复时需逐条确认。</p>
        <p v-else>请确认已完成现场核验并获准只读访问。此操作不会立即拉取单据，仍需按流程单独恢复。</p>
        <template #footer>
          <el-button @click="confirming = false">取消</el-button>
          <el-button type="primary" :disabled="!data.live_allowed && !!blocked" @click="switchSync">
            {{ data.live_allowed ? '确认暂停' : '确认开启' }}
          </el-button>
        </template>
      </el-dialog>

      <p v-if="!groups.length" class="hint">请先在「公司与流程」中添加报销单来源，再设置同步策略。</p>

      <div class="company-groups">
        <section v-for="g in groups" :key="g.company" class="company-card">
          <!-- 公司级合并总览头 -->
          <div class="company-head">
            <div class="company-title-row">
              <h3>{{ g.company }}</h3>
              <SiBadge v-if="g.summary?.complete" tone="ok">合并覆盖已至今日</SiBadge>
              <SiBadge v-else-if="g.summary && g.summary.failure_count > 0" tone="warn">待处理 {{ g.summary.failure_count }} 项</SiBadge>
              <SiBadge v-else-if="g.flows.length > 1" tone="neutral">共 {{ g.flows.length }} 个流程</SiBadge>
              <span v-if="g.flows.length > 1 && g.summary?.archived_count" class="meta">
                （{{ g.summary.archived_count }} 个旧流程已归档，区间自动拼接）
              </span>
            </div>
            <div v-if="g.summary?.covered_from && g.summary?.covered_to" class="progress-box">
              <div class="progress-meta">
                <span><OaParameterHelp label="办结单连续覆盖" hint="进度按公司已连续核对的办结单日期范围计算。达到 100% 后，后台仍会核对预归档目录中的历史事项。"/> <strong>{{ g.summary.covered_from }} 至 {{ g.summary.covered_to }}</strong></span>
                <strong>{{ companyProgress(g) }}%</strong>
              </div>
              <div class="bar-track" role="progressbar" :aria-valuenow="companyProgress(g)" aria-valuemin="0" aria-valuemax="100">
                <div class="bar-fill" :class="{ ok: g.summary.complete, warn: !g.summary.complete && g.summary.failure_count > 0 }"
                  :style="{ width: companyProgress(g) + '%' }" />
              </div>
              <p v-if="g.summary.gap_between_flows" class="gap-tip">
                提示：该公司的新旧流程覆盖区间存在日期断档，请检查各流程的起始日与截止日是否连续衔接。
              </p>
            </div>
          </div>

          <!-- 组内各流程明细 -->
          <article v-for="t in g.flows" :key="t.template_id" class="flow-row">
            <header class="flow-head">
              <div class="flow-title">
                <strong>{{ t.flow_name || (g.flows.length > 1 ? t.template_code : '费用报销流程') }}</strong>
                <span v-if="t.connection_name || t.template_code" class="meta">
                  {{ [t.connection_name, t.template_code].filter(Boolean).join(' · ') }}
                </span>
                <SiBadge :tone="badgeTone(t)">{{ status(t) }}</SiBadge>
                <SiBadge v-if="t.history_end && !t.archived" tone="neutral">旧流程 · 截止 {{ t.history_end }}</SiBadge>
              </div>
              <div v-if="editing !== t.template_id" class="controls">
                <el-button v-if="t.unresolved_attachments > 0" type="warning" plain size="small"
                  @click="openAttachments(t)">处理附件 ({{ t.unresolved_attachments }})</el-button>
                <el-button v-else text size="small" @click="openAttachments(t)">附件核对记录</el-button>
                <el-button text size="small" :aria-expanded="details === t.template_id"
                  @click="details = details === t.template_id ? '' : t.template_id">
                  {{ details === t.template_id ? '收起详情' : '扫描详情' }}
                </el-button>
                <el-button text size="small" :disabled="!!writing || !!editing || !!readError"
                  @click="emit('verify', t.template_id)">选单验证</el-button>
                <el-button size="small" :disabled="!!writing || !!editing || !!readError || reading"
                  @click="edit(t)">同步策略</el-button>
                <el-button v-if="!t.paused && !t.archived" size="small"
                  :disabled="!!writing || !!editing || !!readError || reading"
                  @click="update(t, { paused: true }, '该流程已暂停；已收录记录保留。')">暂停</el-button>
                <el-button v-else-if="t.paused" size="small" type="primary" plain :disabled="!canResume(t)"
                  @click="askResume(t)">恢复同步</el-button>
              </div>
            </header>

            <dl class="metrics">
              <div>
                <dt>负责区间</dt>
                <dd>{{ t.history_start ? `${t.history_start} → ${t.history_end ? t.history_end + '（旧流程）' : '持续至今'}` : '待设起始日' }}</dd>
              </div>
              <div>
                <dt>本流程已连续覆盖</dt>
                <dd>{{ t.covered_from && t.covered_to ? `${t.covered_from} 至 ${t.covered_to}` : '尚无连续覆盖' }}</dd>
              </div>
              <div>
                <dt>已收录单据 / 发票</dt>
                <dd>{{ t.order_count ?? 0 }} 单 · {{ t.invoice_count ?? 0 }} 张（去重）</dd>
              </div>
              <div>
                <dt>最近日常检查</dt>
                <dd>{{ recentText(t) }}</dd>
              </div>
            </dl>

            <section v-if="t.monitored && t.archive_progress" class="monitor">
              <div class="archive-summary">
                <strong><OaParameterHelp label="在途监控" hint="正在审批只统计已确认在途的单据。首页待处理按首次发现的位置统计，可能包含旧单。附件待读取按报销单计，后台会自动续读。"/></strong>
                <span>正在审批 <b>{{ t.archive_progress.active ?? '—' }}</b> 单</span>
                <span>首页待处理 <b>{{ t.archive_progress.first_pending ?? '—' }}</b> 条</span>
                <span>附件待读取 <b>{{ t.archive_progress.attachments }}</b> 单</span>
                <span class="meta">最近完成查新 {{ t.last_archive_at ? formatDateTimeMinute(t.last_archive_at) : '尚未完成' }}</span>
              </div>
              <span v-if="t.archive_progress.next_page" class="meta">目录待查第 {{ t.archive_progress.next_page }} 页，登记总数可能增加。</span>
              <div v-if="t.archive_progress.history_pending" class="progress-box">
                <div class="progress-meta">
                  <strong><OaParameterHelp label="历史目录自动核对" hint="统计首次在第 2 页及以后发现的记录，包括旧模板和已办结流程。进度按已处理数占已登记数计算，和上方办结单的日期覆盖分开统计。核对完成后自动收起。"/></strong>
                  <span>已处理 {{ (t.archive_progress.history_total ?? 0) - t.archive_progress.history_pending }} / {{ t.archive_progress.history_total }} 条 · {{ historyPct(t.archive_progress) }}%</span>
                </div>
                <div class="bar-track" role="progressbar" aria-label="历史目录自动核对进度" :aria-valuenow="historyPct(t.archive_progress)">
                  <div class="bar-fill" :style="{ width: historyPct(t.archive_progress) + '%' }"></div>
                </div>
                <span class="meta">剩余 {{ t.archive_progress.history_pending }} 条，{{ enabled(t) ? '后台分批处理，无需逐条操作。' : '当前未运行，请查看同步状态。' }}</span>
              </div>
              <div v-if="t.archive_progress.retry" class="archive-summary">
                <strong><OaParameterHelp label="自动重试" hint="重试数已包含在首页或历史待处理数中。到达重试时间后系统自动排队。立即重试会提前重试该流程的异常任务，通常无需点击。"/></strong>
                <span>{{ t.archive_progress.retry }} 条{{ enabled(t) ? '等待系统重试' : '待恢复后重试' }}</span>
                <span v-if="enabled(t) && t.archive_progress.retry_at" class="meta">最早重试 {{ formatDateTimeMinute(t.archive_progress.retry_at) }}</span>
                <el-button v-if="enabled(t) && !t.issues?.length" text size="small"
                  :disabled="!!writing || reading || !!editing || !!readError" @click="retryNow(t)">立即重试</el-button>
              </div>
            </section>

            <template v-for="human in [false, true]" :key="String(human)">
              <strong v-if="human && (t.unresolved_attachments > 0 || t.issues?.some(i => manual(i.reason)))" class="manual-title">
                <OaParameterHelp label="需要人工处理" hint="请核实未识别或部分识别的附件、流程归属、字段映射或连接授权。按提示处理后再检查覆盖范围。历史目录排队和临时重试无需逐条处理。"/>
              </strong>
              <SiNotice v-for="issue in (t.issues ?? []).filter(i => manual(i.reason) === human)" :key="issue.mode" :type="manual(issue.reason) ? 'warning' : 'info'"
                :title="modes[issue.mode] + (manual(issue.reason) ? '需核对' : enabled(t) ? '等待自动重试' : '待恢复')"
                :description="issueLabels[issue.reason] + (!human && enabled(t) && t.next_retry_at ? '。流程最早重试时间为 ' + formatDateTimeMinute(t.next_retry_at) : '')">
                <template v-if="issue.reason !== 'authorization' && !t.paused && data.live_allowed && t.enabled" #actions>
                  <el-button type="primary" size="small" :loading="writing === t.template_id"
                    :disabled="!!writing || !!editing || !!readError" @click="retryNow(t)">立即重试</el-button>
                </template>
              </SiNotice>
            </template>

            <!-- 待核对附件缺口提醒 -->
            <SiNotice v-if="t.unresolved_attachments > 0" type="warning"
              :title="`${t.unresolved_attachments} 份报销单附件待核对`"
              :description="`${t.gap_from ? `自 ${t.gap_from} 起存在核验缺口，` : ''}处理完成前后续扫描记录不计入连续覆盖${t.discovered_to ? `（已探测至 ${t.discovered_to}）` : ''}。`">
              <template #actions>
                <el-button size="small" @click="openAttachments(t)">查看并处理</el-button>
              </template>
            </SiNotice>

            <!-- 展开的底层扫描回执与分片 -->
            <div v-if="details === t.template_id" class="scan-detail">
              <template v-for="scan in scans(t)" :key="scan.name">
                <p v-if="scan.slice" class="meta">
                  {{ scan.name }}在途分片：{{ scan.slice.start }} 至 {{ scan.slice.end }}（已处理 {{ scan.slice.processed }} / {{ scan.slice.total }} 单）
                </p>
                <p class="meta">
                  上次{{ scan.name }}回执：<template v-if="scan.receipt">{{ scan.receipt.start }} 至 {{ scan.receipt.end }} · 返回 {{ scan.receipt.returned }} 单 · {{ formatDateTimeMinute(scan.receipt.at) }}</template><template v-else>暂无回执</template>
                </p>
              </template>
              <p class="meta">
                <template v-if="t.monitored">
                  <template v-if="t.archive_progress && (t.last_archive_at || t.archive_progress.next_page)">
                    {{ t.archive_progress.next_page ? '本轮' : '上轮' }}目录读取 {{ t.archive_progress.read }} 条 ·
                    新登记 {{ t.archive_progress.added }} 条 · 每页最多 100 条<br>
                  </template>
                  最近补扫 {{ t.last_backfill_at ? formatDateTimeMinute(t.last_backfill_at) : '尚未执行' }} ·
                  在途复查 {{ t.last_tracking_at ? formatDateTimeMinute(t.last_tracking_at) : '尚未完成' }}<br>
                </template>
                上次窗口成功：{{ formatDateTimeMinute(t.last_success_at) }} · 历史图片识别时段：{{ t.ocr_start_hour != null && t.ocr_end_hour != null ? `${t.ocr_start_hour} 时至 ${t.ocr_end_hour} 时` : '不限时段' }}
              </p>
            </div>

            <!-- 同步策略表单 -->
            <div v-if="editing === t.template_id" ref="policy" class="policy-form">
              <el-form label-position="left" label-width="140px" :disabled="!!writing" @submit.prevent>
                <el-form-item label="流程类型">
                  <el-radio-group v-model="lifecycle">
                    <el-radio value="active">在用流程（持续同步至今日）</el-radio>
                    <el-radio value="legacy">已停用旧流程（设截止日，补齐后自动归档）</el-radio>
                  </el-radio-group>
                </el-form-item>
                <el-form-item label="历史回溯起始日">
                  <el-date-picker v-model="start" type="date" value-format="YYYY-MM-DD"
                    :disabled="t.history_locked || !!t.covered_from" placeholder="选择起始日期" />
                </el-form-item>
                <p v-if="t.history_locked || t.covered_from" class="meta">已有同步进度，不能改写历史起始日。</p>
                <el-form-item v-if="lifecycle === 'legacy'" label="历史截止日">
                  <el-date-picker v-model="endDate" type="date" value-format="YYYY-MM-DD" placeholder="选择旧流程停用日期" />
                </el-form-item>
                <el-form-item label="限制图片识别时段">
                  <el-switch v-model="limited" aria-label="限制历史图片文字识别时段" />
                </el-form-item>
                <template v-if="limited">
                  <el-form-item label="开始整点">
                    <el-select v-model="from" placeholder="请选择">
                      <el-option v-for="h in hours" :key="h" :value="h" :label="h + ' 时'" />
                    </el-select>
                  </el-form-item>
                  <el-form-item label="结束整点">
                    <el-select v-model="until" placeholder="请选择">
                      <el-option v-for="h in hours" :key="h" :value="h" :label="h + ' 时'" />
                    </el-select>
                  </el-form-item>
                </template>
                <div class="policy-actions">
                  <el-button type="primary" :disabled="reading || !!readError" @click="save(t)">保存策略</el-button>
                  <el-button @click="editing = ''; error = ''">取消</el-button>
                </div>
              </el-form>
            </div>

            <SiNotice v-if="error && feedbackFor === t.template_id" type="error" title="操作未完成" :description="error" />
            <p v-if="notice && feedbackFor === t.template_id" class="hint" role="status">{{ notice }}</p>
          </article>
        </section>
      </div>

      <el-dialog v-model="resumeOpen" title="恢复 OA 同步？" width="min(420px, calc(100vw - 32px))"
        align-center append-to-body @closed="resumeTarget = null">
        <template v-if="resumeTarget">
          <p class="resume-note">仅从 OA 只读拉取报销单和电子发票附件，不会修改原单据。</p>
          <dl class="resume-scope">
            <dt>公司</dt><dd>{{ resumeTarget.company }}</dd>
            <dt>流程</dt><dd>{{ resumeTarget.flow_name || resumeTarget.template_code || '费用报销流程' }}</dd>
            <dt>回溯区间</dt>
            <dd>{{ resumeTarget.history_start }} → {{ resumeTarget.history_end || '持续至今' }}</dd>
          </dl>
        </template>
        <template #footer>
          <el-button @click="resumeOpen = false">取消</el-button>
          <el-button type="primary" :disabled="!resumeTarget || !canResume(resumeTarget)" @click="confirmResume">恢复同步</el-button>
        </template>
      </el-dialog>

      <InvoiceOaAttachmentDrawer v-model="drawerOpen" :template="drawerTemplate" @updated="changed" />
    </template>
  </SettingSection>
</template>

<style scoped>
.sync-switch { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; padding: 12px 16px; border-radius: var(--si-radius-md); background: var(--si-surface-2); }
.sync-switch h3 { margin: 0; font: var(--si-font-h4); color: var(--si-ink-1); }
.sync-switch .hint { margin: 4px 0 0; }
.config-links { display: flex; gap: 8px; flex-wrap: wrap; }
.company-groups { display: grid; gap: 16px; }
.company-card { border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); overflow: hidden; background: var(--si-surface-1); }
.company-head { padding: 14px 16px; background: var(--si-card-2); border-bottom: 1px solid var(--si-hair); display: grid; gap: 10px; }
.company-title-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.company-title-row h3 { margin: 0; font: var(--si-font-h3); color: var(--si-ink-1); }
.progress-box { display: grid; gap: 6px; }
.progress-meta { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; font: var(--si-font-meta); color: var(--si-ink-2); font-variant-numeric: tabular-nums; }
.bar-track { height: 8px; border-radius: 999px; background: var(--si-hair); overflow: hidden; }
.bar-fill { height: 100%; border-radius: 999px; background: var(--si-brand-2); transition: width 320ms var(--ease-out); }
.bar-fill.ok { background: var(--si-ok); }
.bar-fill.warn { background: var(--si-warn); }
.gap-tip { margin: 0; font: var(--si-font-meta); color: var(--si-warn-ink); }
.flow-row { padding: 14px 16px; border-top: 1px solid var(--si-hair-faint); display: grid; gap: 10px; }
.flow-row:first-of-type { border-top: 0; }
.flow-head { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px 12px; }
.flow-title { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; min-width: 0; }
.flow-title strong { font: var(--si-font-body); font-weight: 600; color: var(--si-ink-1); }
.controls { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.controls :deep(.el-button) { margin: 0; }
.metrics { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px 14px; margin: 0; font-variant-numeric: tabular-nums; }
.metrics > div { padding: 8px 10px; border-radius: var(--si-radius-control); background: var(--si-card-2); min-width: 0; }
.metrics dt { font: var(--si-font-meta); color: var(--si-ink-3); }
.metrics dd { margin: 4px 0 0; font: var(--si-font-body); color: var(--si-ink-1); overflow-wrap: anywhere; }
@container (max-width: 780px) { .metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@container (max-width: 460px) { .metrics { grid-template-columns: 1fr; } }
.manual-title { display: inline-flex; align-items: center; }
.monitor { display: grid; gap: 12px; border-top: 1px solid var(--si-hair); padding-top: 12px; font-variant-numeric: tabular-nums; }
.monitor strong { display: inline-flex; align-items: center; }
.monitor .progress-box { padding: 10px 12px; background: var(--si-card-2); border-radius: var(--si-radius-control); }
.monitor .bar-track { height: 5px; }
.archive-summary { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; font: var(--si-font-body); }
.scan-detail { padding: 10px 12px; border-radius: var(--si-radius-control); background: var(--si-card-2); display: grid; gap: 4px; }
.policy-form { padding: 12px; border-radius: var(--si-radius-control); background: var(--si-card-2); border: 1px solid var(--si-hair); }
.policy-actions { display: flex; gap: 8px; margin-top: 8px; }
.hint, .meta { font: var(--si-font-meta); color: var(--si-ink-3); margin: 0; }
.el-select { max-width: 220px; }
.resume-note { margin: 0; }
.resume-scope { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 8px 16px; margin: 16px 0 4px; padding: 14px; border-radius: var(--si-radius-md); background: var(--si-surface-2); }
.resume-scope dt { color: var(--si-ink-3); }
.resume-scope dd { margin: 0; font: var(--si-font-h4); color: var(--si-ink-1); overflow-wrap: anywhere; }
</style>
