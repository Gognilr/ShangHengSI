<script setup lang="ts">
import SiNotice from '@/components/ui/SiNotice.vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ApiError } from '@/api/http'
import { reportApi } from '@/api/report'
import { assistantApi, isReviewSession, sessionLocation, type QueueFilter, type HistoryItem } from '@/api/assistant'
import { bidApi, bidState } from '@/api/bid'
import SiSegmented from '@/components/ui/SiSegmented.vue'
import TripTimeline, { type TimelineItem } from '@/components/TripTimeline.vue'
import type { BadgeTone } from '@/components/ui/SiBadge.vue'
import { isLocalTrip, rowTrip } from '@/utils/trip'
import { isPendingItem, reasonNames, usePendingStore } from '@/stores/pending'
import { useAuthStore } from '@/stores/auth'
import { homeFor, homeLabels } from '@/utils/permissions'
import { tasksApi } from '@/api/tasks'
import EmptyState from '@/components/EmptyState.vue'
import RowMore from '@/components/RowMore.vue'
import { ASSISTANT_STATUS, docTypeLabel, stanceLabel, statusLabel, statusTag } from '@/utils/labels'
import type { SaveResult } from '@/utils/save'
import { formatShort, formatDateTime } from '@/utils/time'
import { FileSearch, Search } from '@lucide/vue'

const router = useRouter(), route = useRoute(), auth = useAuthStore()
const emptyAction = computed(() => {
  const path = homeFor(auth.can)
  return [`去${homeLabels[path]}`, path] as const
})
const items = ref<HistoryItem[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const loading = ref(true)
const updatedAt = ref('')
const retryPage = ref(1)
const error = ref('')
const exporting = ref('')

async function exportReport(row: HistoryItem) {
  if (exporting.value) return
  exporting.value = row.id
  try {
    // 会话与旧审核任务一样：导出最新一轮的报告；仅本地校验的旧任务导出本地报告；标书初审导出问题清单
    const result: SaveResult = row.kind === 'bid' ? await reportApi.bid(row.id)
      : row.status === 'completed_local' && row.kind === 'review' ? await reportApi.local(row.id)
      : row.latest_run_id ? await reportApi.run(row.latest_run_id) : 'cancelled'
    if (result === 'downloaded') ElMessage.info('已发起下载，请在下载记录中确认。')
  } catch (e) {
    ElMessage.error(e instanceof ApiError ? e.status === 404 ? '任务不存在或已被删除' : e.message : '导出失败，请稍后重试')
  } finally { exporting.value = '' }
}
const canExport = (row: HistoryItem) => auth.can('use.export') && (row.kind === 'bid' ? row.stage === 'checked'
  : auth.can('use.review') && !row.reviewing && (!!row.latest_run_id || (row.kind === 'review' && row.status === 'completed_local')))
const hasRun = (row: HistoryItem) => row.kind === 'bid' ? row.stage === 'checked' : row.kind === 'review' ? row.status === 'reviewed' : row.run_count > 0

// 类型分段（V34-B-07）：标书初审只有有权限的账号才有
type Kind = 'all' | 'review' | 'bid' | 'chat' | 'meeting' | 'translate'
const kindOptions = computed<{ value: Kind; label: string }[]>(() => [
  { value: 'all', label: '全部' },
  ...(auth.can('use.review') ? [{ value: 'review' as const, label: '文件审核' }] : []),
  ...(auth.can('use.bid') ? [{ value: 'bid' as const, label: '标书初审' }] : []),
  ...(auth.can('use.assistant') ? [{ value: 'chat' as const, label: '对话' }] : []),
  ...(auth.can('use.meeting') ? [{ value: 'meeting' as const, label: '会议纪要' }] : []),
  { value: 'translate', label: '翻译' },
])
const kind = computed<Kind>({
  get: () => kindOptions.value.find(option => option.value === route.query.type)?.value ?? 'all',
  set: value => { void router.replace({ query: { ...route.query, type: value === 'all' ? undefined : value } }) },
})

const pending = usePendingStore()
const queue = computed<QueueFilter | undefined>(() => {
  const key = route.query.queue
  return key === 'pending' || key === 'waiting' || key === 'exception' ? key : undefined
})
const queueNames = { pending: '全部待办', waiting: '待确认', exception: '异常' }
const q = ref('')
// 日期范围：YYYY-MM-DD（按 Asia/Shanghai 日界，由后端换算）
const range = ref<[string, string] | null>(null)

const filtered = computed(() => !!queue.value || !!q.value.trim() || !!range.value || kind.value !== 'all')
const filterKey = computed(() => JSON.stringify([pending.scope, queue.value, kind.value, q.value.trim(), range.value]))
let displayedFilters = ''
let requestVersion = 0
let debounce: ReturnType<typeof setTimeout> | undefined

async function load(requestedPage = page.value) {
  clearTimeout(debounce)
  const version = ++requestVersion
  const filters = {
    queue: queue.value,
    q: q.value.trim() || undefined,
    from: range.value?.[0],
    to: range.value?.[1],
    type: kind.value === 'all' ? undefined : kind.value,
  }
  loading.value = true
  error.value = ''
  try {
    let res = await assistantApi.history({ ...filters, page: requestedPage })
    if (version !== requestVersion) return
    // 删除后回到最后一页，回退仍沿用该请求的筛选条件
    const lastPage = Math.max(1, Math.ceil(res.total / res.page_size))
    if (!res.items.length && requestedPage > lastPage) {
      requestedPage = lastPage
      if (res.total) res = await assistantApi.history({ ...filters, page: requestedPage })
      if (version !== requestVersion) return
    }
    // 服务端未应用队列筛选时，不把普通历史误当成待办。
    if (filters.queue && !res.items.every(item => isPendingItem(item) && (filters.queue === 'pending' || filters.queue === item.queue))) {
      retryPage.value = requestedPage
      error.value = '未能核实所选待办条件，请重试'
      return
    }
    page.value = requestedPage
    items.value = res.items
    total.value = res.total
    pageSize.value = res.page_size
    displayedFilters = filterKey.value
    updatedAt.value = formatDateTime(new Date())
  } catch (e) {
    if (version !== requestVersion) return
    retryPage.value = requestedPage
    error.value = e instanceof ApiError ? e.message : '暂时无法连接服务器'
  } finally {
    if (version === requestVersion) loading.value = false
  }
}

function resetFilters() {
  clearTimeout(debounce)
  ++requestVersion
  if (displayedFilters !== filterKey.value) {
    page.value = 1
    items.value = []
    total.value = 0
    updatedAt.value = ''
  }
  error.value = ''
  loading.value = true
}
function search() {
  resetFilters()
  void load()
}
watch([kind, queue], search)
watch(() => pending.scope, () => {
  resetFilters()
  if (auth.user) void load()
}, { flush: 'sync' })
// 输入变化时立即让旧请求失效；停顿 300ms 再查，回车、清除、选日期立即查
function typing() {
  resetFilters()
  debounce = setTimeout(() => void load(), 300)
}
function changePage(next: number) {
  if (!loading.value && next !== page.value) void load(next)
}
onBeforeUnmount(() => { clearTimeout(debounce); ++requestVersion })

/** 名称第二行小字：类型 · 文件类型 · 立场（V34-A-05，原三列并入名称） */
function subline(row: HistoryItem) {
  if (row.kind === 'bid') return ['标书初审', row.category, `${row.file_count} 个文件`].filter(Boolean).join(' · ')
  const parts = [row.kind === 'review' ? '审核任务' : row.purpose === 'meeting' ? '会议纪要' : row.purpose === 'translate' ? '翻译' : (row.queue_module === 'review' || isReviewSession(row)) && auth.can('use.review') ? '文件审核' : '会话']
  if (row.doc_type) parts.push(docTypeLabel(row.doc_type))
  if (row.kind === 'review' || row.run_count) parts.push(`${stanceLabel(row.stance)}立场`)
  return parts.join(' · ')
}
/** 状态：圆点 + 文字（V34-A-05） */
function statusView(row: HistoryItem): { text: string; tone: string } {
  if (row.kind === 'bid') {
    const s = bidState({ stage: row.stage as 'preparing', status: row.status })
    return { text: s.label, tone: { run: 'busy', warn: 'warning', ok: 'success', idle: 'info' }[s.tone] }
  }
  if (row.reviewing) return { text: '审核中', tone: 'busy' }
  if (row.purpose === 'translate') {
    if (['queued', 'streaming'].includes(row.translation_status ?? '')) return { text: '翻译中', tone: 'busy' }
    if (row.status === 'awaiting_confirm' && row.translation_engine === 'cloud' && auth.can('use.translate')) return { text: '待确认脱敏', tone: 'warning' }
    if (row.translation_status === 'done') return { text: '翻译完成', tone: 'success' }
    if (row.translation_status === 'stopped') return { text: '已停止', tone: 'info' }
    if (row.translation_status === 'failed') return { text: '翻译失败', tone: 'danger' }
    if (row.status === 'awaiting_confirm') return { text: row.translation_engine === 'local' ? '待开始翻译' : '待选择翻译方式', tone: 'info' }
  }
  if (row.purpose === 'meeting' || row.purpose === 'translate') {
    // 会议、翻译是会话，状态取会话字典（active 等），不用任务状态字典
    const st: string = row.status
    return { text: ASSISTANT_STATUS[st] ?? statusLabel(row.status), tone: st === 'parse_failed' || st === 'failed' ? 'danger' : st === 'awaiting_confirm' ? 'warning' : st === 'parsing' ? 'busy' : 'info' }
  }
  if (row.kind === 'session') {
    if (!auth.can('use.review') || !isReviewSession(row)) return { text: '对话', tone: 'info' }
    if (row.run_count) return { text: `已审核 ${row.run_count} 轮`, tone: 'primary' }
    const state: string = row.status
    return { text: state === 'active' ? '待开始审核' : statusLabel(row.status), tone: statusTag(row.status).type }
  }
  return { text: statusLabel(row.status), tone: statusTag(row.status).type }
}

function open(row: HistoryItem) {
  // 工作台会话回到工作台（发起过审核的直接看审核视图）；旧审核任务用原页面打开，未完成的由结果页转到对应步骤（V32-B-01）
  if (row.kind === 'bid') { void router.push(`/bid/${row.id}`); return }
  if (row.kind === 'session') { void router.push(sessionLocation(row, auth.can('use.review'))); return }
  void router.push(row.status === 'draft' ? { name: 'review-new', query: { task: row.id } } : { name: 'review-result', params: { taskId: row.id } })
}

async function remove(row: HistoryItem) {
  const session = row.kind === 'session', bid = row.kind === 'bid'
  try {
    await ElMessageBox.confirm(
      bid ? `将删除“${row.title}”的全部原件、密码与记录，无法恢复。` : session ? `将删除“${row.title}”及其文件、消息、对照表和审核结果，无法恢复。` : `确定彻底删除“${row.title}”吗？原件、脱敏记录和审核结果都会被删除，无法恢复。`,
      bid ? '删除初审项目' : session ? '删除会话' : '删除审核任务',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await (bid ? bidApi.remove(row.id) : session ? assistantApi.remove(row.id) : tasksApi.remove(row.id))
    pending.refresh(true)
    ElMessage.success('已删除')
    items.value = items.value.filter(item => item.id !== row.id)
    await load()
  } catch (e) {
    ElMessage.error(e instanceof ApiError ? e.message : '删除失败，请重试')
  }
}

function expiring(value: string | null) { if (!value) return false; const remaining = new Date(value).getTime() - Date.now(); return remaining >= 0 && remaining <= 7 * 86400000 }

/** 每行（澄明二版 6.18）：迷你往返线说进度，徽标只写结论；模块色决定时间线上的圆点 */
type Row = TimelineItem & { row: HistoryItem }
function modOf(row: HistoryItem): TimelineItem['mod'] {
  return row.kind === 'bid' ? 'bid' : row.purpose === 'meeting' ? 'meet' : row.purpose === 'translate' ? 'trans'
    : row.kind === 'review' || ((row.queue_module === 'review' || isReviewSession(row)) && auth.can('use.review')) ? 'review' : 'chat'
}
function badgeOf(row: HistoryItem): { text: string; tone: BadgeTone; dot?: boolean } | null {
  if (queue.value && row.queue_reason) return { text: reasonNames[row.queue_reason], tone: row.queue === 'exception' ? 'danger' : 'warn' }
  if (hasRun(row) && row.high_count > 0) return { text: `严重 ${row.high_count}`, tone: 'danger', dot: true }
  if (hasRun(row) && row.pending_count > 0) return { text: `待处理 ${row.pending_count}`, tone: 'warn' }
  const trip = rowTrip(row)
  if (trip.state === 'done' && isLocalTrip(trip)) return { text: '仅内网处理', tone: 'brand' }
  const s = statusView(row)
  if (s.tone === 'danger') return { text: s.text, tone: 'danger' }
  if (s.tone === 'warning') return { text: s.text, tone: 'warn' }
  return row.kind === 'bid' && s.tone === 'success' ? { text: s.text, tone: 'neutral' } : null
}
const rows = computed<Row[]>(() => items.value.map(row => ({
  key: row.id, title: row.title, sub: subline(row), trip: rowTrip(row), time: row.last_activity_at, mod: modOf(row), badge: badgeOf(row), row,
  retain: row.task_expires_at ? formatShort(row.task_expires_at, false) : undefined, retainSoon: expiring(row.task_expires_at),
})))
onMounted(load)
</script>

<template>
  <div class="page history-page">
    <header class="head"><h1 class="entry-title">历史记录</h1><p class="entry-lede">你做过的审核、标书、会议、翻译和对话都在这里，只有你自己能看到。<span v-if="updatedAt && !loading && !error">共 {{ total }} 条。</span></p></header>
    <div class="history-filters si-sticky-controls" role="group" aria-label="筛选历史记录">
      <div v-if="queue" class="queue-filter">
        当前筛选：{{ queueNames[queue] }}
        <el-button link type="primary" @click="router.replace({ query: { ...route.query, queue: undefined } })">取消待办筛选</el-button>
      </div>
      <div class="filters">
        <SiSegmented v-model="kind" :options="kindOptions" ariaLabel="类型" />
        <el-input v-model="q" aria-label="按文件名搜索" clearable placeholder="按文件名搜索" class="q" @input="typing" @keyup.enter="search" @clear="search"><template #prefix><Search :size="16" :stroke-width="1.75" /></template></el-input>
        <el-date-picker
          v-model="range"
          type="daterange"
          value-format="YYYY-MM-DD"
          range-separator="至"
          start-placeholder="开始日期"
          end-placeholder="结束日期"
          aria-label="历史记录日期"
          @change="search"
        />
      </div>
    </div>

    <SiNotice v-if="error" type="error" :title="`第 ${retryPage} 页读取失败：${error}`" class="gap">
      <span v-if="items.length">仍显示第 {{ page }} 页，上次更新 {{ updatedAt }}。</span>
      <el-button link type="primary" @click="load(retryPage)">重试</el-button>
    </SiNotice>

    <div v-if="loading && !items.length" class="tl-skel si-wait" aria-busy="true"><i v-for="n in 5" :key="n" /></div>
    <template v-else-if="updatedAt && !error && !items.length">
      <EmptyState v-if="filtered" :icon="FileSearch" title="没有符合筛选条件的记录" description="请调整类型、文件名或日期范围后再试。" />
      <EmptyState v-else :icon="FileSearch" title="没有历史记录" description="使用已开通的功能后，记录会出现在这里。"><el-button @click="router.push(emptyAction[1]!)">{{ emptyAction[0] }}</el-button></EmptyState>
    </template>
    <div v-else-if="items.length" :aria-busy="loading" class="tl-wrap">
      <p v-if="loading" role="status" class="si-wait">正在读取历史记录，仍显示上次结果…</p>
      <!-- 队列主因可与已完成的上一轮不同；仅队列视图隐藏旧轮进度，普通历史仍展示。 -->
      <TripTimeline :class="{ 'queue-history': queue }" :items="rows" @open="it => open(it.row)">
        <template #actions="{ item }">
          <RowMore v-if="!loading && !error">
            <el-dropdown-item v-if="canExport(item.row)" :disabled="!!exporting" @click="exportReport(item.row)">{{ item.row.kind === 'bid' ? '导出问题清单' : '导出最新一轮报告' }}</el-dropdown-item>
            <el-dropdown-item class="danger-item" @click="remove(item.row)">删除</el-dropdown-item>
          </RowMore>
        </template>
      </TripTimeline>
    </div>

    <div class="pager"><el-pagination
      :current-page="page"
      layout="prev, pager, next"
      :page-size="pageSize"
      :total="total"
      hide-on-single-page
      @update:current-page="changePage"
    /></div>
  </div>
</template>

<style scoped>
.queue-filter { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; margin-bottom: 4px; font: var(--si-font-label); color: var(--si-ink-2); }
.queue-history :deep(.ti-trip) { display: none; }
.history-page { max-width: 1120px; }
.history-filters { margin-bottom: 16px; }
.filters { align-items: center; flex-wrap: wrap; margin-bottom: 0; }
.q { flex: 1 1 160px; min-width: 0; max-width: 240px; }
.filters :deep(.el-date-editor) { width: 260px; max-width: 100%; margin-inline-start: auto; }
.pager { display: flex; margin-top: 20px; justify-content: flex-end; }
.tl-wrap { min-height: 120px; }
.tl-skel { display: flex; flex-direction: column; gap: 8px; padding-left: 128px; }
.tl-skel i { display: block; height: 60px; border-radius: var(--si-radius-card); background: var(--si-hover-bg); }
</style>
