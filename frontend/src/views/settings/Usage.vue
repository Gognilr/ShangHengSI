<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Download, RefreshCw, Search } from '@lucide/vue'
import {
  usageApi,
  USAGE_MODULE_META,
  type UsageGranularity,
  type UsageModuleKey,
  type UsageRankBy,
  type UsageSortBy,
  type UsageSortOrder,
  type UsageSummary,
  type UsageUserRow,
  type UsageUserTrend,
} from '@/api/usage'
import { ApiError } from '@/api/http'
import EmptyState from '@/components/EmptyState.vue'
import SettingSection from '@/components/SettingSection.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiChart, { type SiChartOption } from '@/components/ui/SiChart.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import { formatDate, formatDateTimeMinute } from '@/utils/time'

const loading = ref(false)
const usersLoading = ref(false)
const exporting = ref(false)
const error = ref('')
const summary = ref<UsageSummary | null>(null)
const userRows = ref<UsageUserRow[]>([])
const userTotal = ref(0)
const page = ref(1)
const pageSize = 20

const themeTick = ref(0)
const trendLineMetric = ref<'active' | 'tokens' | 'cost'>('active')
const rankBy = ref<UsageRankBy>('tasks')
const subChartTab = ref<'share' | 'heatmap'>('share')

const filters = reactive<{
  granularity: UsageGranularity
  dateRange: [string, string] | null
  company_id: string
  department_id: string
}>({
  granularity: 'day',
  dateRange: null,
  company_id: '',
  department_id: '',
})

const userQuery = reactive<{
  q: string
  sort_by: UsageSortBy
  order: UsageSortOrder
}>({
  q: '',
  sort_by: 'total_tasks',
  order: 'desc',
})

const drawerOpen = ref(false)
const drawerLoading = ref(false)
const drawerError = ref('')
const userTrend = ref<UsageUserTrend | null>(null)

function cssVar(name: string): string {
  // 依赖 themeTick 触发浅深色/字号切换后的令牌重算
  void themeTick.value
  if (typeof window === 'undefined') return ''
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim()
}

function shiftDateStr(baseStr: string, deltaDays: number): string {
  const [y, m, d] = baseStr.split('-').map(Number)
  const dt = new Date(Date.UTC(y!, m! - 1, d! + deltaDays))
  return `${dt.getUTCFullYear()}-${String(dt.getUTCMonth() + 1).padStart(2, '0')}-${String(dt.getUTCDate()).padStart(2, '0')}`
}

function defaultRangeFor(gran: UsageGranularity): [string, string] {
  const today = formatDate(new Date())
  if (gran === 'day') return [shiftDateStr(today, -13), today]
  if (gran === 'week') return [shiftDateStr(today, -83), today]
  const [y, m] = today.split('-').map(Number)
  const start = new Date(Date.UTC(y!, m! - 12, 1))
  return [`${start.getUTCFullYear()}-${String(start.getUTCMonth() + 1).padStart(2, '0')}-01`, today]
}

const quickRanges = computed(() => {
  if (filters.granularity === 'day') {
    return [
      { label: '近 7 天', days: 6 },
      { label: '近 14 天', days: 13 },
      { label: '近 30 天', days: 29 },
    ]
  }
  if (filters.granularity === 'week') {
    return [
      { label: '近 8 周', days: 55 },
      { label: '近 12 周', days: 83 },
      { label: '近 24 周', days: 167 },
    ]
  }
  return [
    { label: '近 6 月', months: 6 },
    { label: '近 12 月', months: 12 },
  ]
})

function applyQuickRange(item: { days?: number; months?: number }) {
  const today = formatDate(new Date())
  if (item.days !== undefined) {
    filters.dateRange = [shiftDateStr(today, -item.days), today]
  } else if (item.months !== undefined) {
    const [y, m] = today.split('-').map(Number)
    const start = new Date(Date.UTC(y!, m! - item.months, 1))
    filters.dateRange = [
      `${start.getUTCFullYear()}-${String(start.getUTCMonth() + 1).padStart(2, '0')}-01`,
      today,
    ]
  }
  void reloadAll(true)
}

function onGranularityChange(next: UsageGranularity) {
  if (filters.granularity === next) return
  filters.granularity = next
  filters.dateRange = defaultRangeFor(next)
  void reloadAll(true)
}

const companyOptions = computed(() => summary.value?.org_options ?? [])
const departmentOptions = computed(() => {
  if (!filters.company_id) return []
  return companyOptions.value.find((c) => c.id === filters.company_id)?.departments ?? []
})

function onCompanyChange() {
  filters.department_id = ''
  void reloadAll(true)
}

function formatNum(n: number): string {
  return n.toLocaleString('zh-CN')
}

function formatTokens(n: number): string {
  if (n >= 1000000) return `${(n / 1000000).toFixed(2)}M`
  if (n >= 10000) return `${(n / 10000).toFixed(1)}万`
  return n.toLocaleString('zh-CN')
}

const momInfo = computed(() => {
  const kpi = summary.value?.kpi
  if (!kpi) return { text: '—', tone: 'neutral' as const }
  if (kpi.prev_total_tasks === 0) {
    return kpi.total_tasks > 0
      ? { text: '上期为 0', tone: 'brand' as const }
      : { text: '持平', tone: 'neutral' as const }
  }
  const pct = ((kpi.total_tasks - kpi.prev_total_tasks) / kpi.prev_total_tasks) * 100
  const sign = pct > 0 ? '+' : ''
  return {
    text: `较上期 ${sign}${pct.toFixed(1)}%`,
    tone: pct > 0 ? ('ok' as const) : pct < 0 ? ('warn' as const) : ('neutral' as const),
  }
})

const activeRateText = computed(() => {
  const kpi = summary.value?.kpi
  if (!kpi || kpi.total_users <= 0) return '0.0%'
  return `${((kpi.active_users / kpi.total_users) * 100).toFixed(1)}%`
})

const cacheHitText = computed(() => {
  const kpi = summary.value?.kpi
  if (!kpi || kpi.tokens_in <= 0) return '0.0%'
  return `${((kpi.tokens_cached / kpi.tokens_in) * 100).toFixed(1)}%`
})

const totalTokens = computed(() => {
  const kpi = summary.value?.kpi
  return kpi ? kpi.tokens_in + kpi.tokens_out : 0
})

async function loadSummary() {
  loading.value = true
  error.value = ''
  try {
    summary.value = await usageApi.summary({
      granularity: filters.granularity,
      from: filters.dateRange?.[0] || undefined,
      to: filters.dateRange?.[1] || undefined,
      company_id: filters.company_id || undefined,
      department_id: filters.department_id || undefined,
      rank_by: rankBy.value,
    })
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : '加载使用统计数据失败。'
  } finally {
    loading.value = false
  }
}

async function loadUsers(resetPage = false) {
  if (resetPage) page.value = 1
  usersLoading.value = true
  try {
    const res = await usageApi.users({
      from: filters.dateRange?.[0] || undefined,
      to: filters.dateRange?.[1] || undefined,
      company_id: filters.company_id || undefined,
      department_id: filters.department_id || undefined,
      q: userQuery.q.trim() || undefined,
      sort_by: userQuery.sort_by,
      order: userQuery.order,
      page: page.value,
      page_size: pageSize,
    })
    userRows.value = res.items
    userTotal.value = res.total
  } catch (e) {
    ElMessage.error(e instanceof ApiError ? e.message : '加载用户使用明细失败。')
  } finally {
    usersLoading.value = false
  }
}

async function reloadAll(resetPage = false) {
  await Promise.all([loadSummary(), loadUsers(resetPage)])
}

function onRankChange(next: UsageRankBy) {
  rankBy.value = next
  void loadSummary()
}

function onSortChange(payload: { prop?: string; order?: string | null }) {
  const valid: UsageSortBy[] = ['total_tasks', 'tokens_total', 'cost', 'llm_calls', 'last_active_at']
  if (!payload.prop || !valid.includes(payload.prop as UsageSortBy) || !payload.order) {
    userQuery.sort_by = 'total_tasks'
    userQuery.order = 'desc'
  } else {
    userQuery.sort_by = payload.prop as UsageSortBy
    userQuery.order = payload.order === 'ascending' ? 'asc' : 'desc'
  }
  void loadUsers(true)
}

function triggerBlobDownload(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}

async function exportCsv() {
  if (exporting.value) return
  exporting.value = true
  try {
    const { blob, filename } = await usageApi.exportCsv({
      from: filters.dateRange?.[0] || undefined,
      to: filters.dateRange?.[1] || undefined,
      company_id: filters.company_id || undefined,
      department_id: filters.department_id || undefined,
      q: userQuery.q.trim() || undefined,
      sort_by: userQuery.sort_by,
      order: userQuery.order,
    })
    triggerBlobDownload(blob, filename)
    ElMessage.success('已开始下载使用量统计 CSV')
  } catch (e) {
    ElMessage.error(e instanceof ApiError ? e.message : '导出 CSV 失败，请稍后重试。')
  } finally {
    exporting.value = false
  }
}

async function openUserTrend(userId: string) {
  drawerOpen.value = true
  drawerLoading.value = true
  drawerError.value = ''
  userTrend.value = null
  try {
    userTrend.value = await usageApi.userTrend(userId, {
      granularity: filters.granularity,
      from: filters.dateRange?.[0] || undefined,
      to: filters.dateRange?.[1] || undefined,
    })
  } catch (e) {
    drawerError.value = e instanceof ApiError ? e.message : '加载个人趋势失败。'
  } finally {
    drawerLoading.value = false
  }
}

function handleTopChartClick(params: { dataIndex?: number }) {
  const list = [...(summary.value?.top_users ?? [])].reverse()
  const idx = params.dataIndex
  if (idx !== undefined && list[idx]) {
    void openUserTrend(list[idx]!.user_id)
  }
}

function baseTooltip() {
  return {
    backgroundColor: cssVar('--si-surface-pop'),
    borderColor: cssVar('--si-hair-strong'),
    borderWidth: 1,
    textStyle: { color: cssVar('--si-ink-1'), fontSize: 13 },
  }
}

function buildTrendOption(
  seriesList: UsageSummary['series'],
  lineMetric: 'active' | 'tokens' | 'cost' | 'none',
): SiChartOption {
  const ink2 = cssVar('--si-ink-2')
  const ink3 = cssVar('--si-ink-3')
  const hair = cssVar('--si-hair')
  const brand = cssVar('--si-brand')
  const ai = cssVar('--si-ai')

  const labels = seriesList.map((p) =>
    filters.granularity === 'day' && p.bucket.length === 10 ? p.bucket.slice(5) : p.bucket,
  )

  const barSeries = USAGE_MODULE_META.map((m) => ({
    name: m.label,
    type: 'bar' as const,
    stack: 'tasks',
    barMaxWidth: 28,
    itemStyle: { color: cssVar(m.cssVar) },
    data: seriesList.map((p) => p.by_module[m.key]),
  }))

  const lineName =
    lineMetric === 'tokens' ? 'Token 消耗' : lineMetric === 'cost' ? '估算费用(元)' : '活跃人数'
  const lineColor = lineMetric === 'tokens' ? ai : brand

  const extraSeries =
    lineMetric === 'none'
      ? []
      : [
          {
            name: lineName,
            type: 'line' as const,
            yAxisIndex: 1,
            smooth: true,
            symbolSize: 6,
            lineStyle: { width: 2, color: lineColor },
            itemStyle: { color: lineColor },
            data: seriesList.map((p) =>
              lineMetric === 'tokens'
                ? p.tokens_total
                : lineMetric === 'cost'
                  ? Number(p.cost)
                  : p.active_users,
            ),
          },
        ]

  return {
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      ...baseTooltip(),
    },
    legend: {
      top: 0,
      textStyle: { color: ink2, fontSize: 12 },
      itemWidth: 12,
      itemHeight: 8,
    },
    grid: {
      top: 40,
      right: lineMetric === 'none' ? 16 : 56,
      bottom: 28,
      left: 44,
    },
    xAxis: {
      type: 'category',
      data: labels,
      axisLine: { lineStyle: { color: hair } },
      axisLabel: { color: ink3, fontSize: 12 },
    },
    yAxis:
      lineMetric === 'none'
        ? {
            type: 'value',
            minInterval: 1,
            splitLine: { lineStyle: { color: hair, type: 'dashed' } },
            axisLabel: { color: ink3, fontSize: 12 },
          }
        : [
            {
              type: 'value',
              name: '件数',
              minInterval: 1,
              nameTextStyle: { color: ink3, fontSize: 12 },
              splitLine: { lineStyle: { color: hair, type: 'dashed' } },
              axisLabel: { color: ink3, fontSize: 12 },
            },
            {
              type: 'value',
              name: lineMetric === 'cost' ? '元' : lineMetric === 'tokens' ? 'Token' : '人数',
              minInterval: lineMetric === 'cost' ? undefined : 1,
              nameTextStyle: { color: ink3, fontSize: 12 },
              splitLine: { show: false },
              axisLabel: {
                color: ink3,
                fontSize: 12,
                formatter: (v: number) =>
                  lineMetric === 'tokens' ? formatTokens(v) : lineMetric === 'cost' ? `¥${v}` : `${v}`,
              },
            },
          ],
    series: [...barSeries, ...extraSeries],
  }
}

const mainTrendOption = computed<SiChartOption>(() =>
  buildTrendOption(summary.value?.series ?? [], trendLineMetric.value),
)

const userTrendOption = computed<SiChartOption>(() =>
  buildTrendOption(userTrend.value?.series ?? [], 'tokens'),
)

const topUsersOption = computed<SiChartOption>(() => {
  const ink2 = cssVar('--si-ink-2')
  const ink3 = cssVar('--si-ink-3')
  const hair = cssVar('--si-hair')
  const color = rankBy.value === 'tokens' ? cssVar('--si-ai') : cssVar('--si-brand')
  const rows = [...(summary.value?.top_users ?? [])].reverse()

  return {
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      ...baseTooltip(),
      formatter: (params: unknown) => {
        const list = Array.isArray(params) ? params : [params]
        const first = list[0] as { dataIndex?: number } | undefined
        const u = first?.dataIndex !== undefined ? rows[first.dataIndex] : undefined
        if (!u) return ''
        const org = [u.company_name, u.department_name].filter(Boolean).join(' / ')
        return [
          `<strong>${u.display_name}</strong> (${u.username})`,
          org ? `归属：${org}` : '',
          `任务量：${formatNum(u.total_tasks)} 件`,
          `Token：${formatNum(u.tokens_total)}`,
          `估算费用：¥${u.cost}`,
        ]
          .filter(Boolean)
          .join('<br/>')
      },
    },
    grid: { top: 8, right: 56, bottom: 24, left: 90 },
    xAxis: {
      type: 'value',
      minInterval: rankBy.value === 'cost' ? undefined : 1,
      splitLine: { lineStyle: { color: hair, type: 'dashed' } },
      axisLabel: {
        color: ink3,
        fontSize: 12,
        formatter: (v: number) =>
          rankBy.value === 'tokens' ? formatTokens(v) : rankBy.value === 'cost' ? `¥${v}` : `${v}`,
      },
    },
    yAxis: {
      type: 'category',
      data: rows.map((u) => (u.display_name.length > 6 ? `${u.display_name.slice(0, 6)}…` : u.display_name)),
      axisLine: { lineStyle: { color: hair } },
      axisLabel: { color: ink2, fontSize: 12 },
    },
    series: [
      {
        type: 'bar',
        barMaxWidth: 18,
        itemStyle: { color, borderRadius: [0, 4, 4, 0] },
        label: {
          show: true,
          position: 'right',
          color: ink2,
          fontSize: 12,
          formatter: (p: { value?: unknown }) => {
            const val = Number(p.value ?? 0)
            if (rankBy.value === 'tokens') return formatTokens(val)
            if (rankBy.value === 'cost') return `¥${val.toFixed(4)}`
            return String(val)
          },
        },
        data: rows.map((u) =>
          rankBy.value === 'tokens' ? u.tokens_total : rankBy.value === 'cost' ? Number(u.cost) : u.total_tasks,
        ),
      },
    ],
  }
})

const moduleShareOption = computed<SiChartOption>(() => {
  const ink2 = cssVar('--si-ink-2')
  const surface = cssVar('--si-surface-1')
  const shares = summary.value?.module_share ?? []
  const metaMap = Object.fromEntries(USAGE_MODULE_META.map((m) => [m.key, m]))
  const data = shares
    .filter((s) => s.count > 0)
    .map((s) => {
      const meta = metaMap[s.module]
      return {
        name: meta?.label ?? s.module,
        value: s.count,
        itemStyle: { color: cssVar(meta?.cssVar ?? '--si-brand') },
      }
    })

  return {
    tooltip: {
      trigger: 'item',
      ...baseTooltip(),
      formatter: '{b}：{c} 件（{d}%）',
    },
    legend: {
      bottom: 0,
      textStyle: { color: ink2, fontSize: 12 },
      itemWidth: 12,
      itemHeight: 8,
    },
    series: [
      {
        type: 'pie',
        radius: ['46%', '72%'],
        center: ['50%', '43%'],
        itemStyle: { borderColor: surface, borderWidth: 2 },
        label: {
          show: true,
          color: ink2,
          fontSize: 12,
          formatter: '{b}\n{d}%',
        },
        data,
      },
    ],
  }
})

const heatmapOption = computed<SiChartOption>(() => {
  const ink3 = cssVar('--si-ink-3')
  const hair = cssVar('--si-hair')
  const days = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
  const hours = Array.from({ length: 24 }, (_, h) => `${h}`)
  const matrix = summary.value?.heatmap ?? []
  const points: [number, number, number][] = []
  let maxVal = 1
  for (let d = 0; d < 7; d++) {
    for (let h = 0; h < 24; h++) {
      const v = matrix[d]?.[h] ?? 0
      if (v > maxVal) maxVal = v
      points.push([h, 6 - d, v])
    }
  }

  return {
    tooltip: {
      position: 'top',
      ...baseTooltip(),
      formatter: (params: unknown) => {
        const p = params as { value?: [number, number, number] }
        if (!p.value) return ''
        const [h, revD, v] = p.value
        return `${days[6 - revD]} ${String(h).padStart(2, '0')}:00–${String(h).padStart(2, '0')}:59<br/>任务频次：${v} 件`
      },
    },
    grid: { top: 10, right: 16, bottom: 52, left: 44 },
    xAxis: {
      type: 'category',
      data: hours,
      axisLine: { lineStyle: { color: hair } },
      axisLabel: { color: ink3, fontSize: 11, interval: 1 },
    },
    yAxis: {
      type: 'category',
      data: [...days].reverse(),
      axisLine: { lineStyle: { color: hair } },
      axisLabel: { color: ink3, fontSize: 12 },
    },
    visualMap: {
      min: 0,
      max: maxVal,
      calculable: false,
      orient: 'horizontal',
      left: 'center',
      bottom: 0,
      itemWidth: 12,
      itemHeight: 110,
      textStyle: { color: ink3, fontSize: 11 },
      inRange: {
        color: [
          cssVar('--si-surface-2'),
          cssVar('--si-blue-tint'),
          cssVar('--si-brand-2'),
          cssVar('--si-brand'),
        ],
      },
    },
    series: [
      {
        type: 'heatmap',
        data: points,
        itemStyle: { borderColor: cssVar('--si-surface-1'), borderWidth: 1 },
      },
    ],
  }
})

function moduleCount(row: UsageUserRow, key: UsageModuleKey): number {
  return row.by_module[key] ?? 0
}

function orgLabel(row: { company_name: string | null; department_name: string | null }): string {
  const parts = [row.company_name, row.department_name].filter(Boolean)
  return parts.length ? parts.join(' / ') : '未分配'
}

onMounted(() => {
  filters.dateRange = defaultRangeFor('day')
  void reloadAll(false)
})
</script>

<template>
  <SettingSection
    title="使用统计"
    description="按北京时间统计各业务模块任务量、活跃人数、Token 消耗与估算费用；不含任何任务标题、文档名或原文。"
    stacked
  >
    <template #actions>
      <div class="head-btns">
        <el-button :loading="loading || usersLoading" @click="reloadAll(false)">
          <RefreshCw :size="15" :stroke-width="1.75" class="btn-ico" />
          刷新
        </el-button>
        <el-button type="primary" :loading="exporting" @click="exportCsv">
          <Download :size="15" :stroke-width="1.75" class="btn-ico" />
          导出 CSV
        </el-button>
      </div>
    </template>

    <div class="toolbar">
      <div class="seg" role="tablist" aria-label="统计粒度">
        <button
          v-for="item in ([
            { value: 'day', label: '按日' },
            { value: 'week', label: '按周' },
            { value: 'month', label: '按月' },
          ] as const)"
          :key="item.value"
          type="button"
          role="tab"
          class="seg-btn"
          :class="{ active: filters.granularity === item.value }"
          :aria-selected="filters.granularity === item.value"
          @click="onGranularityChange(item.value)"
        >
          {{ item.label }}
        </button>
      </div>

      <div class="quick-list">
        <el-button
          v-for="item in quickRanges"
          :key="item.label"
          size="small"
          plain
          @click="applyQuickRange(item)"
        >
          {{ item.label }}
        </el-button>
      </div>

      <el-date-picker
        v-model="filters.dateRange"
        type="daterange"
        value-format="YYYY-MM-DD"
        range-separator="至"
        start-placeholder="开始日期"
        end-placeholder="结束日期"
        :clearable="false"
        class="f-date"
        @change="reloadAll(true)"
      />

      <el-select
        v-model="filters.company_id"
        placeholder="全部公司"
        clearable
        class="f-org"
        @change="onCompanyChange"
      >
        <el-option v-for="c in companyOptions" :key="c.id" :label="c.name" :value="c.id" />
      </el-select>

      <el-select
        v-model="filters.department_id"
        placeholder="全部部门"
        clearable
        :disabled="!filters.company_id"
        class="f-org"
        @change="reloadAll(true)"
      >
        <el-option v-for="d in departmentOptions" :key="d.id" :label="d.name" :value="d.id" />
      </el-select>
    </div>

    <SiNotice v-if="error" type="warning" :title="error" :closable="false" class="mt-16" />

    <!-- 4 格 KPI 概览 -->
    <div v-if="summary" class="kpi-grid">
      <div class="kpi-card">
        <span class="kpi-label">总任务量</span>
        <div class="kpi-val-row">
          <span class="kpi-val num">{{ formatNum(summary.kpi.total_tasks) }}</span>
          <SiBadge :tone="momInfo.tone">{{ momInfo.text }}</SiBadge>
        </div>
        <span class="kpi-sub">含文件、标书、对话、纪要、翻译与发票</span>
      </div>
      <div class="kpi-card">
        <span class="kpi-label">活跃用户</span>
        <div class="kpi-val-row">
          <span class="kpi-val num">{{ formatNum(summary.kpi.active_users) }}</span>
          <span class="kpi-denom num">/ {{ formatNum(summary.kpi.total_users) }}</span>
        </div>
        <span class="kpi-sub">活跃率 {{ activeRateText }}（周期内有业务操作）</span>
      </div>
      <div class="kpi-card">
        <span class="kpi-label">Token 消耗</span>
        <div class="kpi-val-row">
          <span class="kpi-val num">{{ formatTokens(totalTokens) }}</span>
          <SiBadge tone="ai">缓存命中 {{ cacheHitText }}</SiBadge>
        </div>
        <span class="kpi-sub num">
          输入 {{ formatTokens(summary.kpi.tokens_in) }} · 输出 {{ formatTokens(summary.kpi.tokens_out) }}
        </span>
      </div>
      <div class="kpi-card">
        <span class="kpi-label">估算费用</span>
        <div class="kpi-val-row">
          <span class="kpi-val num">¥{{ summary.kpi.total_cost }}</span>
        </div>
        <span class="kpi-sub num">
          模型调用 {{ formatNum(summary.kpi.llm_calls) }} 次
          <template v-if="summary.kpi.error_or_blocked_calls > 0">
            · 异常/拦截 {{ formatNum(summary.kpi.error_or_blocked_calls) }} 次
          </template>
        </span>
      </div>
    </div>

    <!-- 主趋势图 -->
    <div v-if="summary" class="chart-card">
      <div class="chart-head">
        <div>
          <h3>业务趋势与资源消耗</h3>
          <p>堆叠柱状为各模块件数，折线为{{ trendLineMetric === 'tokens' ? 'Token 总量' : trendLineMetric === 'cost' ? '估算费用' : '活跃人数' }}</p>
        </div>
        <div class="seg" role="tablist" aria-label="折线指标">
          <button
            v-for="item in ([
              { value: 'active', label: '活跃人数' },
              { value: 'tokens', label: 'Token' },
              { value: 'cost', label: '费用' },
            ] as const)"
            :key="item.value"
            type="button"
            role="tab"
            class="seg-btn"
            :class="{ active: trendLineMetric === item.value }"
            :aria-selected="trendLineMetric === item.value"
            @click="trendLineMetric = item.value"
          >
            {{ item.label }}
          </button>
        </div>
      </div>
      <SiChart
        :option="mainTrendOption"
        height="320px"
        aria-label="各模块使用趋势柱线图"
        @theme-change="themeTick++"
      />
    </div>

    <!-- 双列副图 -->
    <div v-if="summary" class="sub-grid">
      <div class="chart-card">
        <div class="chart-head">
          <div>
            <h3>Top 10 用户排行</h3>
            <p>点击条形可查看个人趋势</p>
          </div>
          <div class="seg" role="tablist" aria-label="排行维度">
            <button
              v-for="item in ([
                { value: 'tasks', label: '任务量' },
                { value: 'tokens', label: 'Token' },
                { value: 'cost', label: '费用' },
              ] as const)"
              :key="item.value"
              type="button"
              role="tab"
              class="seg-btn"
              :class="{ active: rankBy === item.value }"
              :aria-selected="rankBy === item.value"
              @click="onRankChange(item.value)"
            >
              {{ item.label }}
            </button>
          </div>
        </div>
        <EmptyState
          v-if="!summary.top_users.length"
          title="当前周期暂无排行数据"
          description="调整时间范围或组织筛选后再查看。"
        />
        <SiChart
          v-else
          :option="topUsersOption"
          height="300px"
          aria-label="前十名用户排行条形图"
          @chart-click="handleTopChartClick"
          @theme-change="themeTick++"
        />
      </div>

      <div class="chart-card">
        <div class="chart-head">
          <div>
            <h3>{{ subChartTab === 'share' ? '业务模块占比' : '活跃时段热力图' }}</h3>
            <p>{{ subChartTab === 'share' ? '所选周期内各模块累计占比' : '按北京时间统计周一至周日各小时频次' }}</p>
          </div>
          <div class="seg" role="tablist" aria-label="副图切换">
            <button
              type="button"
              role="tab"
              class="seg-btn"
              :class="{ active: subChartTab === 'share' }"
              :aria-selected="subChartTab === 'share'"
              @click="subChartTab = 'share'"
            >
              模块占比
            </button>
            <button
              type="button"
              role="tab"
              class="seg-btn"
              :class="{ active: subChartTab === 'heatmap' }"
              :aria-selected="subChartTab === 'heatmap'"
              @click="subChartTab = 'heatmap'"
            >
              活跃热力
            </button>
          </div>
        </div>
        <EmptyState
          v-if="subChartTab === 'share' && summary.kpi.total_tasks === 0"
          title="当前周期暂无模块占比数据"
          description="暂无业务任务记录。"
        />
        <SiChart
          v-else-if="subChartTab === 'share'"
          :option="moduleShareOption"
          height="300px"
          aria-label="业务模块占比环形图"
          @theme-change="themeTick++"
        />
        <SiChart
          v-else
          :option="heatmapOption"
          height="300px"
          aria-label="一周二十四小时活跃热力图"
          @theme-change="themeTick++"
        />
      </div>
    </div>
  </SettingSection>

  <SettingSection
    title="用户使用量汇总明细"
    description="点击任意用户行可展开右侧抽屉查看其周期内趋势与模块拆解。"
    stacked
  >
    <template #actions>
      <div class="table-actions">
        <el-input
          v-model="userQuery.q"
          placeholder="搜索姓名或用户名"
          clearable
          class="f-search"
          @keyup.enter="loadUsers(true)"
          @clear="loadUsers(true)"
        >
          <template #prefix><Search :size="15" :stroke-width="1.75" /></template>
        </el-input>
        <el-button @click="loadUsers(true)">查询</el-button>
      </div>
    </template>

    <el-table
      v-loading="usersLoading"
      :data="userRows"
      row-key="user_id"
      class="usage-table"
      :default-sort="{ prop: 'total_tasks', order: 'descending' }"
      @sort-change="onSortChange"
      @row-click="(row: UsageUserRow) => openUserTrend(row.user_id)"
    >
      <el-table-column label="用户" min-width="150" fixed>
        <template #default="{ row }">
          <div class="user-cell">
            <span class="user-name">{{ row.display_name }}</span>
            <span class="user-sub">{{ row.username }}</span>
          </div>
        </template>
      </el-table-column>
      <el-table-column label="公司 / 部门" min-width="150">
        <template #default="{ row }">{{ orgLabel(row) }}</template>
      </el-table-column>
      <el-table-column prop="total_tasks" label="总任务量" sortable="custom" align="right" width="108">
        <template #default="{ row }"><span class="num strong">{{ formatNum(row.total_tasks) }}</span></template>
      </el-table-column>
      <el-table-column v-for="m in USAGE_MODULE_META" :key="m.key" :label="m.label" align="right" width="90">
        <template #default="{ row }"><span class="num">{{ moduleCount(row, m.key) }}</span></template>
      </el-table-column>
      <el-table-column prop="llm_calls" label="模型调用" sortable="custom" align="right" width="104">
        <template #default="{ row }"><span class="num">{{ formatNum(row.llm_calls) }}</span></template>
      </el-table-column>
      <el-table-column prop="tokens_total" label="Token 合计" sortable="custom" align="right" width="116">
        <template #default="{ row }"><span class="num">{{ formatTokens(row.tokens_total) }}</span></template>
      </el-table-column>
      <el-table-column prop="cost" label="估算费用" sortable="custom" align="right" width="112">
        <template #default="{ row }"><span class="num">¥{{ row.cost }}</span></template>
      </el-table-column>
      <el-table-column prop="last_active_at" label="最近活跃" sortable="custom" width="150">
        <template #default="{ row }"><span class="num meta">{{ formatDateTimeMinute(row.last_active_at) }}</span></template>
      </el-table-column>
    </el-table>

    <div v-if="userTotal > pageSize" class="pager">
      <el-pagination
        v-model:current-page="page"
        :page-size="pageSize"
        :total="userTotal"
        layout="total, prev, pager, next"
        background
        @current-change="loadUsers(false)"
      />
    </div>
  </SettingSection>

  <el-drawer
    v-model="drawerOpen"
    :title="userTrend ? `${userTrend.user.display_name} 的使用趋势` : '个人使用趋势'"
    size="560px"
    destroy-on-close
  >
    <div v-if="drawerLoading" class="drawer-state">正在加载个人趋势数据…</div>
    <SiNotice v-else-if="drawerError" type="warning" :title="drawerError" :closable="false" />
    <div v-else-if="userTrend" class="drawer-body">
      <div class="drawer-meta">
        <span class="meta-line">账号：{{ userTrend.user.username }}</span>
        <span class="meta-line">归属：{{ orgLabel(userTrend.user) }}</span>
        <span class="meta-line num">区间：{{ userTrend.date_from }} 至 {{ userTrend.date_to }}</span>
      </div>

      <div class="drawer-kpis">
        <div class="mini-kpi">
          <span>总任务量</span>
          <strong class="num">{{ formatNum(userTrend.totals.total_tasks) }}</strong>
        </div>
        <div class="mini-kpi">
          <span>模型调用</span>
          <strong class="num">{{ formatNum(userTrend.totals.llm_calls) }}</strong>
        </div>
        <div class="mini-kpi">
          <span>Token 合计</span>
          <strong class="num">{{ formatTokens(userTrend.totals.tokens_total) }}</strong>
        </div>
        <div class="mini-kpi">
          <span>估算费用</span>
          <strong class="num">¥{{ userTrend.totals.cost }}</strong>
        </div>
      </div>

      <div class="module-chips">
        <div v-for="m in USAGE_MODULE_META" :key="m.key" class="mod-chip">
          <i class="mod-dot" :style="{ background: `var(${m.cssVar})` }" aria-hidden="true" />
          <span>{{ m.label }}</span>
          <strong class="num">{{ moduleCount(userTrend.totals, m.key) }}</strong>
        </div>
      </div>

      <div class="drawer-chart-box">
        <h4>周期趋势（模块件数 & Token 消耗）</h4>
        <SiChart
          :option="userTrendOption"
          height="280px"
          aria-label="个人使用趋势柱线图"
          @theme-change="themeTick++"
        />
      </div>
    </div>
  </el-drawer>
</template>

<style scoped>
.head-btns {
  display: flex;
  align-items: center;
  gap: 8px;
}
.btn-ico {
  margin-right: 5px;
}
.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
.seg {
  display: inline-flex;
  padding: 2px;
  border-radius: var(--si-radius-control);
  background: var(--si-sunken);
  border: 1px solid var(--si-hair);
}
.seg-btn {
  height: 28px;
  padding: 0 12px;
  border: 0;
  border-radius: var(--si-radius-sm);
  background: transparent;
  color: var(--si-ink-3);
  font: var(--si-font-label-sm);
  cursor: pointer;
  transition: background-color var(--si-d2) var(--si-ease-out), color var(--si-d2) var(--si-ease-out);
}
.seg-btn:hover {
  color: var(--si-ink-1);
}
.seg-btn.active {
  background: var(--si-surface-1);
  color: var(--si-ink-1);
  font-weight: 600;
  box-shadow: var(--si-shadow-1);
}
.quick-list {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.quick-list :deep(.el-button + .el-button) {
  margin-left: 0;
}
.f-date {
  width: 248px;
}
.f-org {
  width: 146px;
}
.mt-16 {
  margin-top: 16px;
}
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
  margin-top: 18px;
}
.kpi-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 16px 18px;
  border-radius: var(--si-radius-md);
  border: 1px solid var(--si-hair);
  background: var(--si-card-2);
}
.kpi-label {
  font: var(--si-font-label-sm);
  color: var(--si-ink-3);
}
.kpi-val-row {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
}
.kpi-val {
  font: var(--si-font-stat);
  color: var(--si-ink-1);
  font-variant-numeric: tabular-nums;
}
.kpi-denom {
  font: var(--si-font-body);
  color: var(--si-ink-3);
}
.kpi-sub {
  font: var(--si-font-meta);
  color: var(--si-ink-3);
}
.chart-card {
  margin-top: 16px;
  padding: 18px;
  border-radius: var(--si-radius-md);
  border: 1px solid var(--si-hair);
  background: var(--si-surface-1);
}
.chart-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}
.chart-head h3 {
  margin: 0;
  font: var(--si-font-h4);
  color: var(--si-ink-1);
}
.chart-head p {
  margin: 2px 0 0;
  font: var(--si-font-meta);
  color: var(--si-ink-3);
}
.sub-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}
.table-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.f-search {
  width: 220px;
}
.usage-table {
  width: 100%;
  cursor: pointer;
}
.user-cell {
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.user-name {
  font: var(--si-font-label);
  color: var(--si-ink-1);
}
.user-sub {
  font: var(--si-font-meta);
  color: var(--si-ink-3);
}
.num {
  font-variant-numeric: tabular-nums;
}
.strong {
  font-weight: 600;
  color: var(--si-ink-1);
}
.meta {
  color: var(--si-ink-3);
}
.pager {
  display: flex;
  justify-content: flex-end;
  margin-top: 16px;
}
.drawer-state {
  padding: 36px 0;
  text-align: center;
  color: var(--si-ink-3);
  font: var(--si-font-body);
}
.drawer-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.drawer-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  padding: 12px 14px;
  border-radius: var(--si-radius-md);
  background: var(--si-card-2);
  border: 1px solid var(--si-hair);
}
.meta-line {
  font: var(--si-font-meta);
  color: var(--si-ink-2);
}
.drawer-kpis {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.mini-kpi {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 12px 14px;
  border-radius: var(--si-radius-md);
  border: 1px solid var(--si-hair);
  background: var(--si-surface-1);
}
.mini-kpi span {
  font: var(--si-font-meta);
  color: var(--si-ink-3);
}
.mini-kpi strong {
  font: var(--si-font-h2);
  color: var(--si-ink-1);
}
.module-chips {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}
.mod-chip {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 10px;
  border-radius: var(--si-radius-sm);
  border: 1px solid var(--si-hair);
  background: var(--si-card-2);
  font: var(--si-font-label-sm);
  color: var(--si-ink-2);
}
.mod-chip strong {
  margin-left: auto;
  color: var(--si-ink-1);
}
.mod-dot {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
}
.drawer-chart-box {
  padding: 14px;
  border-radius: var(--si-radius-md);
  border: 1px solid var(--si-hair);
  background: var(--si-surface-1);
}
.drawer-chart-box h4 {
  margin: 0 0 10px;
  font: var(--si-font-h4);
  color: var(--si-ink-1);
}
@media (max-width: 1100px) {
  .kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .sub-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
@media (max-width: 680px) {
  .kpi-grid,
  .module-chips {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
