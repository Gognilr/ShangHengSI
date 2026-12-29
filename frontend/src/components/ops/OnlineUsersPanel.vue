<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Monitor, RefreshCw, Search } from '@lucide/vue'
import { adminUsersApi, type ActiveClient, type UserRow } from '@/api/admin'
import {
  ASSIST_DEVICE_STATUS_LABELS,
  ASSIST_MODE_LABELS,
  ASSIST_REASON_OPTIONS,
  ASSIST_SESSION_STATUS_LABELS,
  assistApi,
  assistEndReasonLabel,
  type AssistDevice,
  type AssistMode,
  type AssistReasonCategory,
  type AssistSession,
} from '@/api/assist'
import { ApiError } from '@/api/http'
import EmptyState from '@/components/EmptyState.vue'
import SettingSection from '@/components/SettingSection.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import { platform, type DesktopAssistStatus } from '@/platform'
import { useAuthStore } from '@/stores/auth'
import { formatDateTime, formatDateTimeMinute } from '@/utils/time'

type FilterKind = 'all' | 'online' | 'assistable' | 'offline' | 'web' | 'windows'

const auth = useAuthStore()
const loading = ref(false)
const error = ref('')
const items = ref<UserRow[]>([])
const assistDevices = ref<AssistDevice[]>([])
const assistListForbidden = ref(false)
const filter = ref<FilterKind>('online')
const query = ref('')

const drawerOpen = ref(false)
const selected = ref<UserRow | null>(null)
const kickingId = ref('')

// 管理员端远程协助运行态
const desktopAssist = ref<DesktopAssistStatus | null>(null)
const currentSession = ref<AssistSession | null>(null)
const lastEndedNotice = ref('')
const inviteDialogOpen = ref(false)
const inviteTarget = ref<AssistDevice | null>(null)
const inviteSubmitting = ref(false)
const endingSession = ref(false)
const inviteForm = reactive<{
  requested_mode: AssistMode
  reason_category: AssistReasonCategory
  reason_note: string
}>({
  requested_mode: 'view_only',
  reason_category: 'print_issue',
  reason_note: '',
})
const nowTick = ref(Date.now())
let tickTimer: ReturnType<typeof setInterval> | null = null
let pollTimer: ReturnType<typeof setInterval> | null = null
let stopAssistListener: (() => void) | null = null

const isDesktopClient = computed(() => platform.isDesktop)
const localAssistReady = computed(() => Boolean(desktopAssist.value?.supported && desktopAssist.value?.componentReady))

const devicesByUser = computed(() => {
  const map = new Map<string, AssistDevice[]>()
  for (const d of assistDevices.value) {
    const arr = map.get(d.user_id) ?? []
    arr.push(d)
    map.set(d.user_id, arr)
  }
  return map
})

const assistableDeviceCount = computed(() =>
  assistDevices.value.filter(d => d.can_assist && !d.is_self_device).length,
)

const activeUsers = computed(() => items.value.filter(u => u.status === 'active'))
const onlineCount = computed(() => activeUsers.value.filter(u => u.is_online).length)
const webCount = computed(() => activeUsers.value.filter(u => u.active_clients.some(c => c.kind === 'web')).length)
const windowsCount = computed(() => activeUsers.value.filter(u => u.active_clients.some(c => c.kind === 'windows')).length)

const filters = computed(() => [
  { key: 'online' as const, label: '在线', count: onlineCount.value },
  { key: 'assistable' as const, label: '可协助', count: assistableDeviceCount.value },
  { key: 'all' as const, label: '全部活跃', count: activeUsers.value.length },
  { key: 'offline' as const, label: '离线', count: activeUsers.value.length - onlineCount.value },
  { key: 'web' as const, label: 'Web 端', count: webCount.value },
  { key: 'windows' as const, label: 'Windows 客户端', count: windowsCount.value },
])

function userAssistDevices(userId: string): AssistDevice[] {
  return devicesByUser.value.get(userId) ?? []
}

function userHasAssistable(userId: string): boolean {
  return userAssistDevices(userId).some(d => d.can_assist && !d.is_self_device)
}

function userAssistSummary(row: UserRow): { tone: 'success' | 'warning' | 'info' | 'neutral'; label: string } {
  const devs = userAssistDevices(row.id)
  if (!devs.length) {
    if (!row.is_online) return { tone: 'neutral', label: '离线' }
    if (!row.active_clients.some(c => c.kind === 'windows')) return { tone: 'neutral', label: '仅网页端' }
    return { tone: 'neutral', label: '未报到' }
  }
  const available = devs.filter(d => d.can_assist && !d.is_self_device)
  if (available.length > 0) {
    return { tone: 'success', label: available.length > 1 ? `可协助 ×${available.length}` : '可协助' }
  }
  const first = devs[0]
  if (first.is_self_device) return { tone: 'neutral', label: '当前本机' }
  if (first.assist_status === 'busy') return { tone: 'info', label: '协助中' }
  if (first.assist_status === 'locked') return { tone: 'warning', label: '已锁屏' }
  if (first.assist_status === 'component_unavailable') return { tone: 'warning', label: '组件未就绪' }
  return { tone: 'neutral', label: ASSIST_DEVICE_STATUS_LABELS[first.assist_status] ?? '不可协助' }
}

const visible = computed(() => {
  const q = query.value.trim().toLowerCase()
  return activeUsers.value
    .filter(u => {
      if (filter.value === 'online' && !u.is_online) return false
      if (filter.value === 'assistable' && !userHasAssistable(u.id)) return false
      if (filter.value === 'offline' && u.is_online) return false
      if (filter.value === 'web' && !u.active_clients.some(c => c.kind === 'web')) return false
      if (filter.value === 'windows' && !u.active_clients.some(c => c.kind === 'windows')) return false
      if (q) {
        const matchUser = u.display_name.toLowerCase().includes(q) || u.username.toLowerCase().includes(q)
        const matchIp =
          u.active_clients.some(c => (c.ip ?? '').toLowerCase().includes(q))
          || userAssistDevices(u.id).some(d => (d.ip ?? '').toLowerCase().includes(q) || d.device_name.toLowerCase().includes(q))
        if (!matchUser && !matchIp) return false
      }
      return true
    })
    .sort((a, b) => Number(userHasAssistable(b.id)) - Number(userHasAssistable(a.id))
      || Number(b.is_online) - Number(a.is_online)
      || (Date.parse(b.last_active_at ?? '') || 0) - (Date.parse(a.last_active_at ?? '') || 0))
})

const sessionCountdownText = computed(() => {
  const s = currentSession.value
  if (!s) return ''
  const targetIso = s.status === 'pending'
    ? s.invite_expires_at
    : s.status === 'accepted'
      ? (s.connect_expires_at ?? s.max_expires_at)
      : s.max_expires_at
  if (!targetIso) return ''
  const diff = Math.max(0, Math.floor((Date.parse(targetIso) - nowTick.value) / 1000))
  const m = Math.floor(diff / 60)
  const sec = diff % 60
  return m > 0 ? `${m} 分 ${String(sec).padStart(2, '0')} 秒` : `${sec} 秒`
})

function orgLabel(row: UserRow): string {
  const org = row.organization
  if (!org) return '待分配'
  return `${org.company_name} / ${org.department_name}`
}

function clientSummary(clients: ActiveClient[]): { kind: 'web' | 'windows'; label: string }[] {
  const out: { kind: 'web' | 'windows'; label: string }[] = []
  const win = clients.filter(c => c.kind === 'windows')
  const web = clients.filter(c => c.kind === 'web')
  if (win.length) {
    const ver = win.find(c => c.client_version)?.client_version
    out.push({ kind: 'windows', label: ver ? `Windows v${ver}` : 'Windows 客户端' })
  }
  if (web.length) {
    out.push({ kind: 'web', label: web.length > 1 ? `Web ×${web.length}` : 'Web' })
  }
  return out
}

function relativeActive(iso: string | null): string {
  if (!iso) return '从未登录'
  const diffSec = Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / 1000))
  if (!Number.isFinite(diffSec)) return formatDateTimeMinute(iso)
  if (diffSec < 60) return '刚刚活跃'
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)} 分钟前`
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)} 小时前`
  return formatDateTimeMinute(iso)
}

async function loadAssistDevices() {
  assistListForbidden.value = false
  try {
    const trimmed = query.value.trim()
    const isExactIp = /^\d{1,3}(\.\d{1,3}){3}$/.test(trimmed)
    const res = await assistApi.listDevices(isExactIp ? { ip: trimmed } : undefined)
    assistDevices.value = res.items
  } catch (e) {
    if (e instanceof ApiError && e.status === 403) {
      assistListForbidden.value = true
      assistDevices.value = []
      return
    }
    assistDevices.value = []
  }
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const [res] = await Promise.all([adminUsersApi.list(), loadAssistDevices()])
    items.value = res.items
    if (selected.value) {
      selected.value = res.items.find(u => u.id === selected.value?.id) ?? null
    }
  } catch (e) {
    error.value = e instanceof ApiError ? `加载失败：${e.message}` : '加载在线人员失败，请稍后重试'
  } finally {
    loading.value = false
  }
}

function openSessions(row: UserRow) {
  selected.value = row
  drawerOpen.value = true
}

function openInviteDialog(device: AssistDevice) {
  if (!isDesktopClient.value) {
    ElMessage.warning('仅商衡 Windows 桌面客户端支持发起局域网远程协助')
    return
  }
  if (!localAssistReady.value) {
    ElMessage.warning(desktopAssist.value?.unavailableReason || '本机远程协助组件尚未就绪，暂不可发起协助')
    return
  }
  inviteTarget.value = device
  inviteForm.requested_mode = 'view_only'
  inviteForm.reason_category = 'print_issue'
  inviteForm.reason_note = ''
  inviteDialogOpen.value = true
}

function quickAssistFromRow(row: UserRow) {
  const devs = userAssistDevices(row.id).filter(d => d.can_assist && !d.is_self_device)
  if (devs.length === 1) {
    openInviteDialog(devs[0])
    return
  }
  // 多台电脑时强制在终端抽屉中明确手选
  openSessions(row)
}

async function submitInvite() {
  const target = inviteTarget.value
  if (!target || inviteSubmitting.value) return
  inviteSubmitting.value = true
  lastEndedNotice.value = ''
  try {
    // 第一步：向本机 Rust 原生端申请 30 秒一次性确认令牌（设备凭据绝不经过 WebView）
    const confirm = await platform.assist.confirmInvite({
      targetDeviceSessionId: target.device_session_id,
      requestedMode: inviteForm.requested_mode,
      reasonCategory: inviteForm.reason_category,
    })
    // 第二步：携带 Cookie + CSRF + confirm_token 向 SI-02A 发起邀请
    const session = await assistApi.createSession({
      target_device_session_id: target.device_session_id,
      requested_mode: inviteForm.requested_mode,
      reason_category: inviteForm.reason_category,
      reason_note: inviteForm.reason_note.trim() || null,
      confirm_token: confirm.confirmToken,
    })
    currentSession.value = session
    inviteDialogOpen.value = false
    drawerOpen.value = false
    ElMessage.success(`已向 ${target.display_name}（${target.device_name}）发送协助邀请，等待对方在 60 秒内确认`)
    startSessionPolling(session.id)
    void loadAssistDevices()
  } catch (e) {
    const msg = e instanceof ApiError ? e.message : (e instanceof Error ? e.message : '发起远程协助失败')
    ElMessage.error(msg)
  } finally {
    inviteSubmitting.value = false
  }
}

function stopSessionPolling() {
  if (pollTimer !== null) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

function startSessionPolling(sessionId: string) {
  stopSessionPolling()
  pollTimer = setInterval(async () => {
    try {
      const latest = await assistApi.getSession(sessionId)
      if (latest.status === 'ended') {
        lastEndedNotice.value = `与 ${latest.target_display_name || '员工'}（${latest.target_device_name}）的协助已结束：${assistEndReasonLabel(latest.end_reason)}`
        currentSession.value = null
        stopSessionPolling()
        void loadAssistDevices()
      } else {
        currentSession.value = latest
      }
    } catch {
      // 网络短暂波动不立即清空，等待下次轮询
    }
  }, 2000)
}

async function cancelOrEndCurrentSession() {
  const s = currentSession.value
  if (!s || endingSession.value) return
  endingSession.value = true
  const reason = s.status === 'pending' ? 'admin_cancelled' : 'admin_ended'
  try {
    await assistApi.endSession(s.id, reason)
    if (isDesktopClient.value) {
      await platform.assist.endSession(s.id, reason).catch(() => {})
    }
    lastEndedNotice.value = s.status === 'pending' ? '已撤回远程协助邀请' : '已结束远程协助会话'
    currentSession.value = null
    stopSessionPolling()
    void loadAssistDevices()
  } catch (e) {
    ElMessage.error(e instanceof ApiError ? e.message : '结束协助失败')
  } finally {
    endingSession.value = false
  }
}

async function kickClient(row: UserRow, client: ActiveClient) {
  const label = client.kind === 'windows'
    ? `${client.device_name || 'Windows 客户端'}${client.client_version ? ` (v${client.client_version})` : ''}`
    : `Web 浏览器 (${client.ip || '未知 IP'})`
  try {
    await ElMessageBox.confirm(
      `确认将「${row.display_name}」的终端「${label}」强制下线？${client.kind === 'windows' ? '将同步撤销该桌面端的持久登录凭据。' : ''}`,
      '终端下线',
      { type: 'warning', confirmButtonText: '确认下线', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  kickingId.value = client.session_id
  try {
    await adminUsersApi.kickSession(row.id, client.session_id)
    ElMessage.success('已将该终端下线')
    await load()
  } catch (e) {
    ElMessage.error(e instanceof ApiError ? e.message : '操作失败，请稍后重试')
  } finally {
    kickingId.value = ''
  }
}

onMounted(async () => {
  void load()
  desktopAssist.value = await platform.assist.getStatus()
  if (desktopAssist.value?.activeSession?.role === 'admin') {
    startSessionPolling(desktopAssist.value.activeSession.sessionId)
  }
  stopAssistListener = platform.assist.onStateChanged(st => {
    desktopAssist.value = st
    if (st.activeSession?.role === 'admin') {
      startSessionPolling(st.activeSession.sessionId)
    } else if (!st.activeSession && currentSession.value) {
      void assistApi.getSession(currentSession.value.id).then(latest => {
        if (latest.status === 'ended') {
          lastEndedNotice.value = `协助已结束：${assistEndReasonLabel(latest.end_reason)}`
          currentSession.value = null
          stopSessionPolling()
          void loadAssistDevices()
        }
      }).catch(() => {})
    }
  })
  tickTimer = setInterval(() => {
    nowTick.value = Date.now()
  }, 1000)
})

onBeforeUnmount(() => {
  stopSessionPolling()
  stopAssistListener?.()
  if (tickTimer !== null) clearInterval(tickTimer)
})
</script>

<template>
  <div class="online-panel">
    <SettingSection title="在线人员监控" description="基于页面可见时的实时心跳（近 2 分钟内有活动判定为在线），自动区分 Web 浏览器与 Windows 客户端；仅系统管理员可在 Windows 桌面端发起局域网远程协助。" stacked>
      <template #actions>
        <el-button :loading="loading" @click="load">
          <RefreshCw :size="14" class="btn-icon" />刷新
        </el-button>
      </template>

      <SiNotice v-if="error" type="warning" :closable="false" :title="error" />

      <SiNotice
        v-if="!assistListForbidden && !isDesktopClient"
        type="info"
        :closable="false"
        title="当前在浏览器中查看在线人员"
        description="远程协助仅支持在商衡 Windows 桌面客户端中由内置系统管理员发起，浏览器不提供远控调用路径。"
      />

      <SiNotice
        v-else-if="!assistListForbidden && desktopAssist && !desktopAssist.componentReady"
        type="warning"
        :closable="false"
        title="本机远程协助组件尚未就绪"
        :description="desktopAssist.unavailableReason || '当前桌面客户端未包含已构建的协助组件，仅停用远程协助，不影响商衡主站正常使用。'"
      />

      <!-- 管理员进行中的协助状态条 -->
      <div v-if="currentSession" class="assist-bar" role="status">
        <div class="assist-bar-main">
          <SiBadge :tone="currentSession.status === 'active' ? 'success' : 'info'">
            {{ ASSIST_SESSION_STATUS_LABELS[currentSession.status] }}
          </SiBadge>
          <span class="assist-bar-text">
            目标：<strong>{{ currentSession.target_display_name || currentSession.target_username }}</strong>
            （{{ currentSession.target_device_name }}<template v-if="currentSession.target_ip"> · {{ currentSession.target_ip }}</template>）
            · 权限：{{ ASSIST_MODE_LABELS[currentSession.granted_mode || currentSession.requested_mode] }}
            <template v-if="currentSession.screen_label"> · 屏幕：{{ currentSession.screen_label }}</template>
            <template v-if="sessionCountdownText"> · 剩余 <span class="num">{{ sessionCountdownText }}</span></template>
          </span>
        </div>
        <el-button
          size="small"
          type="danger"
          plain
          :loading="endingSession"
          @click="cancelOrEndCurrentSession"
        >
          {{ currentSession.status === 'pending' ? '撤回邀请' : '结束协助' }}
        </el-button>
      </div>

      <SiNotice
        v-else-if="lastEndedNotice"
        type="info"
        closable
        :title="lastEndedNotice"
        @close="lastEndedNotice = ''"
      />

      <dl class="summary-cards">
        <div class="summary-card">
          <dt>当前在线</dt>
          <dd class="num">{{ onlineCount }} <span class="sub">/ {{ activeUsers.length }}</span></dd>
        </div>
        <div class="summary-card">
          <dt>可协助终端</dt>
          <dd class="num">{{ assistableDeviceCount }}</dd>
        </div>
        <div class="summary-card">
          <dt>Windows 客户端在线</dt>
          <dd class="num">{{ windowsCount }}</dd>
        </div>
        <div class="summary-card">
          <dt>Web 端在线</dt>
          <dd class="num">{{ webCount }}</dd>
        </div>
        <div class="summary-card">
          <dt>当前离线</dt>
          <dd class="num">{{ activeUsers.length - onlineCount }}</dd>
        </div>
      </dl>

      <div class="toolbar">
        <div class="capsules" role="tablist" aria-label="在线状态筛选">
          <button
            v-for="f in filters"
            :key="f.key"
            type="button"
            class="capsule"
            :class="{ active: filter === f.key }"
            :aria-selected="filter === f.key"
            @click="filter = f.key"
          >
            <span>{{ f.label }}</span>
            <span class="capsule-count num">{{ f.count }}</span>
          </button>
        </div>
        <el-input v-model="query" placeholder="搜索姓名、用户名或内网 IP" clearable class="search-box" @change="loadAssistDevices">
          <template #prefix><Search :size="14" /></template>
        </el-input>
      </div>

      <EmptyState
        v-if="!loading && !visible.length"
        title="当前筛选下暂无人员"
        description="可切换筛选条件或点击右上角刷新查看最新在线状态。"
      />

      <el-table v-else :data="visible" v-loading="loading" stripe>
        <el-table-column label="人员" min-width="130">
          <template #default="{ row }">
            <div class="person">
              <span class="name">{{ row.display_name }}</span>
              <span class="username">{{ row.username }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="公司 / 部门" min-width="140">
          <template #default="{ row }">
            <span class="muted">{{ orgLabel(row) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="在线状态与终端" min-width="180">
          <template #default="{ row }">
            <div class="presence-cell">
              <span class="dot" :class="row.is_online ? 'is-on' : 'is-off'" aria-hidden="true" />
              <span class="state-text">{{ row.is_online ? '在线' : '离线' }}</span>
              <template v-if="row.is_online">
                <SiBadge
                  v-for="tag in clientSummary(row.active_clients)"
                  :key="tag.kind"
                  :tone="tag.kind === 'windows' ? 'info' : 'neutral'"
                >{{ tag.label }}</SiBadge>
              </template>
            </div>
          </template>
        </el-table-column>
        <el-table-column v-if="!assistListForbidden" label="桌面协助" width="112">
          <template #default="{ row }">
            <SiBadge :tone="userAssistSummary(row).tone">{{ userAssistSummary(row).label }}</SiBadge>
          </template>
        </el-table-column>
        <el-table-column label="最近活跃" width="110">
          <template #default="{ row }">
            <span class="muted num">{{ relativeActive(row.last_active_at) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="145" align="right" fixed="right">
          <template #default="{ row }">
            <el-button
              v-if="!assistListForbidden && userHasAssistable(row.id) && isDesktopClient"
              link
              type="primary"
              :disabled="!localAssistReady || Boolean(currentSession)"
              @click="quickAssistFromRow(row)"
            >
              <Monitor :size="14" class="btn-icon" />协助
            </el-button>
            <el-button link type="primary" @click="openSessions(row)">
              {{ row.active_clients.length ? `终端 (${row.active_clients.length})` : '详情' }}
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </SettingSection>

    <el-drawer
      v-model="drawerOpen"
      :title="selected ? `在线终端与协助 · ${selected.display_name}` : '在线终端'"
      size="min(520px, 92vw)"
      append-to-body
    >
      <template v-if="selected">
        <p class="drawer-meta">账号：{{ selected.username }} · {{ orgLabel(selected) }}</p>
        <p class="drawer-meta">最近活跃：{{ selected.last_active_at ? formatDateTime(selected.last_active_at) : '从未登录' }}</p>

        <template v-if="!assistListForbidden">
          <h4 class="drawer-sub">可协助 Windows 终端（{{ userAssistDevices(selected.id).length }}）</h4>
          <EmptyState
            v-if="!userAssistDevices(selected.id).length"
            compact
            title="暂无已报到的 Windows 协助终端"
            description="目标需登录商衡 Windows 桌面客户端，未登录或仅使用浏览器时无法发起协助。"
          />
          <ul v-else class="client-list">
            <li v-for="d in userAssistDevices(selected.id)" :key="d.device_session_id" class="client-item">
              <div class="client-info">
                <div class="client-head">
                  <SiBadge :tone="d.can_assist && !d.is_self_device ? 'success' : 'neutral'">
                    {{ d.is_self_device ? '当前本机' : ASSIST_DEVICE_STATUS_LABELS[d.assist_status] }}
                  </SiBadge>
                  <span v-if="d.client_version" class="client-ver num">v{{ d.client_version }}</span>
                </div>
                <p class="client-line">电脑：{{ d.device_name }}</p>
                <p class="client-line">内网 IP：<span class="num">{{ d.ip || '未知' }}</span></p>
                <p v-if="d.reported_at" class="client-line">最近报到：{{ formatDateTime(d.reported_at) }}</p>
                <p v-if="d.unavailable_reason && !d.can_assist" class="client-reason">{{ d.unavailable_reason }}</p>
              </div>
              <el-button
                size="small"
                type="primary"
                plain
                :disabled="!isDesktopClient || !localAssistReady || !d.can_assist || d.is_self_device || Boolean(currentSession)"
                @click="openInviteDialog(d)"
              >发起协助</el-button>
            </li>
          </ul>
        </template>

        <h4 class="drawer-sub">当前活跃终端（{{ selected.active_clients.length }}）</h4>
        <EmptyState
          v-if="!selected.active_clients.length"
          title="当前无在线终端"
          description="近 2 分钟内未收到该账号的页面心跳。"
        />
        <ul v-else class="client-list">
          <li v-for="c in selected.active_clients" :key="c.session_id" class="client-item">
            <div class="client-info">
              <div class="client-head">
                <SiBadge :tone="c.kind === 'windows' ? 'info' : 'neutral'">
                  {{ c.kind === 'windows' ? 'Windows 客户端' : 'Web 浏览器' }}
                </SiBadge>
                <span v-if="c.client_version" class="client-ver num">v{{ c.client_version }}</span>
              </div>
              <p v-if="c.device_name" class="client-line">设备：{{ c.device_name }}</p>
              <p class="client-line">IP：<span class="num">{{ c.ip || '未知' }}</span></p>
              <p class="client-line">最近心跳：{{ formatDateTime(c.last_heartbeat_at) }}</p>
            </div>
            <el-button
              size="small"
              type="danger"
              plain
              :loading="kickingId === c.session_id"
              :disabled="selected.id === auth.user?.id && selected.active_clients.length === 1"
              @click="kickClient(selected, c)"
            >下线</el-button>
          </li>
        </ul>
      </template>
    </el-drawer>

    <el-dialog
      v-model="inviteDialogOpen"
      title="发起局域网远程协助"
      width="480px"
      append-to-body
      :close-on-click-modal="!inviteSubmitting"
    >
      <template v-if="inviteTarget">
        <el-descriptions border size="small" :column="1" class="invite-desc">
          <el-descriptions-item label="受助人员">{{ inviteTarget.display_name }}（{{ inviteTarget.username }}）</el-descriptions-item>
          <el-descriptions-item label="目标电脑">{{ inviteTarget.device_name }}</el-descriptions-item>
          <el-descriptions-item label="内网 IP"><span class="num">{{ inviteTarget.ip || '未知' }}</span></el-descriptions-item>
        </el-descriptions>

        <el-form label-width="92px" class="invite-form" @submit.prevent>
          <el-form-item label="协助原因">
            <el-select v-model="inviteForm.reason_category" style="width: 100%">
              <el-option v-for="o in ASSIST_REASON_OPTIONS" :key="o.value" :label="o.label" :value="o.value" />
            </el-select>
          </el-form-item>
          <el-form-item label="申请权限">
            <el-radio-group v-model="inviteForm.requested_mode">
              <el-radio value="view_only">仅查看屏幕（默认）</el-radio>
              <el-radio value="control">查看屏幕并申请键鼠控制</el-radio>
            </el-radio-group>
          </el-form-item>
          <el-form-item label="补充说明">
            <el-input
              v-model="inviteForm.reason_note"
              maxlength="120"
              show-word-limit
              placeholder="可选，将在对方本机确认弹窗中展示"
            />
          </el-form-item>
        </el-form>

        <p class="invite-hint">
          发出后对方本机将弹出原生确认窗口，60 秒未回应自动拒绝；协助最长 30 分钟，对方可随时收回控制或结束协助。
        </p>
      </template>
      <template #footer>
        <el-button :disabled="inviteSubmitting" @click="inviteDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="inviteSubmitting" @click="submitInvite">发送协助邀请</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.online-panel { display: grid; gap: 16px; min-width: 0; }
.btn-icon { margin-right: 4px; }
.assist-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 14px;
  margin-bottom: 12px;
  border: 1px solid var(--si-brand-line);
  border-radius: var(--si-radius-md);
  background: var(--si-blue-tint);
  color: var(--si-ink-1);
}
.assist-bar-main { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; min-width: 0; }
.assist-bar-text { font: var(--si-font-body); color: var(--si-ink-1); }
.summary-cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 12px; margin: 0 0 14px; }
.summary-card { padding: 12px 14px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-card-2); }
.summary-card dt { color: var(--si-ink-3); font: var(--si-font-caption); }
.summary-card dd { margin: 6px 0 0; color: var(--si-ink-1); font: var(--si-font-h2); }
.summary-card .sub { color: var(--si-ink-3); font: var(--si-font-body); }
.toolbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 12px; }
.capsules { display: flex; flex-wrap: wrap; gap: 6px; }
.capsule { display: inline-flex; align-items: center; gap: 6px; height: 32px; padding: 0 12px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-control); background: var(--si-surface-1); color: var(--si-ink-2); font: var(--si-font-label); cursor: pointer; transition: background-color var(--si-d2) var(--si-ease-out), border-color var(--si-d2) var(--si-ease-out), color var(--si-d2) var(--si-ease-out); }
.capsule:hover { background: var(--si-hover-bg); color: var(--si-ink-1); }
.capsule.active { background: var(--si-blue-tint); border-color: var(--si-brand-line); color: var(--si-blue-ink); font-weight: 600; }
.capsule-count { color: var(--si-ink-3); font: var(--si-font-meta); }
.capsule.active .capsule-count { color: var(--si-blue-ink); }
.search-box { width: 240px; }
.person { display: flex; flex-direction: column; gap: 2px; }
.name { color: var(--si-ink-1); font-weight: 500; }
.username { color: var(--si-ink-3); font: var(--si-font-meta); }
.muted { color: var(--si-ink-3); }
.presence-cell { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.dot { width: 8px; height: 8px; border-radius: 50%; flex: none; }
.dot.is-on { background: var(--si-ok); }
.dot.is-off { background: var(--si-ink-4); }
.state-text { color: var(--si-ink-2); font: var(--si-font-label); }
.drawer-meta { margin: 0 0 6px; color: var(--si-ink-3); font: var(--si-font-meta); }
.drawer-sub { margin: 16px 0 10px; color: var(--si-ink-1); font: var(--si-font-h3); }
.client-list { list-style: none; padding: 0; margin: 0; display: grid; gap: 10px; }
.client-item { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 12px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-card-2); }
.client-info { display: grid; gap: 4px; min-width: 0; }
.client-head { display: flex; align-items: center; gap: 8px; }
.client-ver { color: var(--si-ink-3); font: var(--si-font-meta); }
.client-line { margin: 0; color: var(--si-ink-2); font: var(--si-font-meta); overflow-wrap: anywhere; }
.client-reason { margin: 2px 0 0; color: var(--si-ink-3); font: var(--si-font-meta); }
.invite-desc { margin-bottom: 16px; }
.invite-form { margin-bottom: 8px; }
.invite-hint { margin: 0; color: var(--si-ink-3); font: var(--si-font-meta); line-height: 1.55; }
</style>
