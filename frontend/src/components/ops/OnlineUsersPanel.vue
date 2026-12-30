<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Check, Eye, Globe, LockKeyhole, Monitor, MousePointer2, RefreshCw, Search, Send, ShieldCheck } from '@lucide/vue'
import { adminUsersApi, type ActiveClient, type UserRow } from '@/api/admin'
import {
  ASSIST_REASON_OPTIONS,
  assistApi,
  assistDisplayLabel,
  assistInvitation,
  sendAssistInvitation,
  type AssistDevice,
  type AssistExtra,
  type AssistMode,
  type AssistReasonCategory,
  type AssistSession,
} from '@/api/assist'
import { ApiError } from '@/api/http'
import EmptyState from '@/components/EmptyState.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import { platform } from '@/platform'
import AdminAssistSession from './AdminAssistSession.vue'
import { useAdminAssist } from './useAdminAssist'
import { useAuthStore } from '@/stores/auth'
import { formatDateTime } from '@/utils/time'
import { canAssist, deviceLabel, deviceState, matchingRows, personRow, type FilterKind } from './onlineTerminals'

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
const { desktopAssist, sessions, busy, showSession, endSession, dismissResult } =
  useAdminAssist(loadAssistDevices)
const choosing = ref(false)
const invalidReason = ref('')
const assistError = ref('')
const assistLoading = ref(false)
const clientFilter = ref<'all' | ActiveClient['kind']>('all')
const loginClients = computed(() => selected.value?.active_clients.filter(client =>
  clientFilter.value === 'all' || client.kind === clientFilter.value,
) ?? [])
const inviteTarget = ref<AssistDevice | null>(null)
const inviteSubmitting = ref(false)
const inviteForm = reactive<{
  requested_mode: AssistMode
  reason_category: AssistReasonCategory
  reason_note: string
  screen: string
  extras: AssistExtra[]
}>({
  requested_mode: 'view_only',
  reason_category: 'print_issue',
  reason_note: '',
  screen: '',
  extras: [],
})
const capabilities = computed(() => inviteTarget.value?.capabilities)
const displays = computed(() => capabilities.value?.displays ?? [])
const chosenScreens = ref<string[]>([])
const hasScope = computed(() => capabilities.value?.protocol === 2
  && capabilities.value.modes.includes(inviteForm.requested_mode)
  && (inviteForm.screen === 'all' ? displays.value.length > 1
    : inviteForm.screen === 'custom' ? chosenScreens.value.length > 0
      : displays.value.some(d => d.screen_id === inviteForm.screen)))

function chooseTarget(device: AssistDevice) {
  inviteTarget.value = device
  chosenScreens.value = []
  invalidReason.value = ''
  inviteForm.screen = device.capabilities?.displays.find(d => d.is_primary)?.screen_id ?? ''
  inviteForm.requested_mode = 'view_only'
  inviteForm.extras = []
}

function limitNote(event: Event) {
  const input = event.target as HTMLTextAreaElement
  input.value = Array.from(input.value).slice(0, 120).join('')
  inviteForm.reason_note = input.value
}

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

const rows = computed(() => {
  const fallback = assistLoading.value ? '读取中' : assistError.value ? '状态未知' : '未报到'
  return items.value.filter(u => u.status === 'active')
    .map(user => personRow(user, devicesByUser.value.get(user.id) ?? [], fallback))
})
const onlineCount = computed(() => rows.value.filter(r => r.user.is_online).length)
const assistablePeople = computed(() => rows.value.filter(r => r.available))
const assistableDeviceCount = computed(() => assistablePeople.value.reduce((sum, r) => sum + r.available, 0))
const assistKnown = computed(() => !assistListForbidden.value && !assistError.value && !assistLoading.value)
const filters = computed(() => [
  { key: 'online', label: '在线', count: onlineCount.value },
  { key: 'assistable', label: '可协助', count: assistKnown.value ? assistablePeople.value.length : '—' },
  { key: 'all', label: '全部', count: rows.value.length },
  { key: 'offline', label: '离线', count: rows.value.length - onlineCount.value },
] as const)
const visible = computed(() => matchingRows(rows.value, filter.value, query.value))
type VisibleRow = typeof visible.value[number]
const targets = computed(() => {
  const row = visible.value.find(r => r.user.id === selected.value?.id)
  return row?.terminals.flatMap(t => t.device ? [t.device] : []) ?? []
})
const canInvite = computed(() => isDesktopClient.value && localAssistReady.value && assistKnown.value
  && !busy.value && !loading.value && !error.value)

function orgLabel(row: UserRow): string {
  const org = row.organization
  if (!org) return '待分配'
  return `${org.company_name} / ${org.department_name}`
}

let directoryRequest = 0
let deviceRequest = 0

function invalidateTarget(reason: string) {
  if (!inviteTarget.value) return
  invalidReason.value = inviteTarget.value.device_name + '：' + reason
  inviteTarget.value = null
  inviteForm.screen = ''
  inviteForm.requested_mode = 'view_only'
  inviteForm.extras = []
}

function checkTarget() {
  const old = inviteTarget.value
  if (!old) return
  const devices = devicesByUser.value.get(old.user_id) ?? []
  const current = devices.find(d => d.device_session_id === old.device_session_id)
  if (!selected.value?.is_online) invalidateTarget('人员已离线')
  else if (!current) invalidateTarget(devices.some(d => d.device_name === old.device_name) ? '设备会话已变化，请重新选择' : '电脑已离线')
  else if (!canAssist(selected.value, current)) invalidateTarget(current.unavailable_reason || deviceLabel(selected.value, current))
  else if (current.ip !== old.ip || current.device_name !== old.device_name) invalidateTarget('电脑名称或 IP 已变化，请重新选择')
  else if (!targets.value.includes(current)) invalidateTarget('电脑已不在当前筛选范围内')
  else if (JSON.stringify(current.capabilities) !== JSON.stringify(old.capabilities))
    invalidateTarget('屏幕或权限已变化，请重新选择')
}

async function loadAssistDevices() {
  const request = ++deviceRequest
  assistLoading.value = true
  try {
    // 保留完整设备集，清空搜索无需等待另一次请求。
    const res = await assistApi.listDevices()
    if (request !== deviceRequest) return
    assistDevices.value = res.items
    assistListForbidden.value = false
    assistError.value = ''
    checkTarget()
  } catch (e) {
    if (request !== deviceRequest) return
    assistListForbidden.value = e instanceof ApiError && e.status === 403
    assistError.value = assistListForbidden.value ? '' : '读取协助状态失败，仍可查询登录终端。'
    assistDevices.value = []
    if (filter.value === 'assistable') filter.value = 'online'
    invalidateTarget(assistListForbidden.value ? '没有远程协助权限' : '未能确认电脑状态，请重试')
  } finally {
    if (request === deviceRequest) assistLoading.value = false
  }
}

async function loadDirectory() {
  const request = ++directoryRequest
  loading.value = true
  error.value = ''
  try {
    const res = await adminUsersApi.list()
    if (request !== directoryRequest) return
    items.value = res.items
    if (selected.value) {
      selected.value = res.items.find(u => u.id === selected.value?.id && u.status === 'active') ?? null
      checkTarget()
    }
  } catch (e) {
    if (request !== directoryRequest) return
    error.value = e instanceof ApiError ? `加载失败：${e.message}` : '加载在线人员失败，请稍后重试'
    invalidateTarget('未能确认人员状态，请刷新')
    items.value = []
    selected.value = null
  } finally {
    if (request === directoryRequest) loading.value = false
  }
}

function load() {
  return Promise.all([loadDirectory(), loadAssistDevices()])
}

function openSessions(user: UserRow) {
  choosing.value = false
  selected.value = user
  clientFilter.value = 'all'
  inviteTarget.value = null
  invalidReason.value = ''
  drawerOpen.value = true
}

function quickAssistFromRow(row: VisibleRow) {
  openSessions(row.user)
  if (!row.eligible || !canInvite.value) return
  choosing.value = true
  inviteForm.requested_mode = 'view_only'
  inviteForm.reason_category = 'print_issue'
  inviteForm.reason_note = ''
  inviteForm.screen = ''
  inviteForm.extras = []
  // 按全部电脑判断是否单机。即使搜索只剩一个结果，多机也须明确点选。
  if (row.computers === 1 && targets.value[0]) chooseTarget(targets.value[0])
}

async function submitInvite() {
  const target = inviteTarget.value
  if (!target || !hasScope.value || !canInvite.value || inviteSubmitting.value) return
  inviteSubmitting.value = true
  invalidReason.value = ''
  try {
    await load()
    const request = deviceRequest
    const stillCurrent = () => drawerOpen.value && canInvite.value && inviteTarget.value === target && request === deviceRequest
    if (!stillCurrent()) return
    const refreshed = targets.value.find(d => d.device_session_id === target.device_session_id)
    if (!refreshed) return
    const { requested_mode, reason_category, reason_note, screen, extras } = inviteForm
    const screen_ids = screen === 'all' ? displays.value.map(d => d.screen_id)
      : screen === 'custom' ? chosenScreens.value : [screen]
    const snapshot = assistInvitation(refreshed, { requested_mode, reason_category, reason_note, screen_ids, extras })
    const created = await sendAssistInvitation(snapshot, platform.assist.confirmInvite, stillCurrent)
    drawerOpen.value = false
    showSession(created)
  } catch (e) {
    const msg = typeof e === 'string' ? e : e instanceof Error ? e.message : '发起远程协助失败，请重试'
    if (e instanceof ApiError && [403, 409].includes(e.status)) {
      invalidateTarget(msg)
      void loadAssistDevices()
    } else {
      invalidReason.value = msg
    }
  } finally {
    inviteSubmitting.value = false
  }
}

async function reinvite(ended: AssistSession) {
  dismissResult(ended.id)
  await load()
  if (error.value || assistError.value || assistListForbidden.value) return
  const row = visible.value.find(r => r.user.id === ended.target_user_id)
  if (!row || !row.eligible || !canInvite.value) {
    ElMessage.warning('当前无法重新邀请，请在在线人员中核对电脑状态。')
    return
  }
  quickAssistFromRow(row)
  // 原目标消失时，不因剩下一台电脑就替用户改选。
  if (inviteTarget.value?.device_session_id !== ended.target_device_session_id) inviteTarget.value = null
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

onMounted(load)

onBeforeUnmount(() => {
  ++directoryRequest
  ++deviceRequest
  inviteTarget.value = null
})
</script>

<template>
  <section class="online-panel">
    <header class="heading">
      <h2>在线人员</h2>
      <span v-if="!loading && !error">{{ onlineCount }} 人在线<template v-if="assistKnown">，{{ assistablePeople.length }} 人可协助（共 {{ assistableDeviceCount }} 台电脑）</template></span>
      <button class="action refresh" :disabled="loading" @click="load"><RefreshCw :size="14" />刷新</button>
    </header>
    <div class="toolbar">
      <el-input v-model="query" aria-label="搜索人员和终端" placeholder="搜索姓名、账号、部门、电脑名或 IP" clearable class="search-box">
        <template #prefix><Search :size="16" /></template>
      </el-input>
      <div class="filters" role="group" aria-label="在线状态筛选">
        <template v-for="f in filters" :key="f.key">
          <button v-if="f.key !== 'assistable' || !assistListForbidden" :aria-pressed="filter === f.key"
            :disabled="f.key === 'assistable' && !assistKnown" @click="filter = f.key">
            {{ f.label }} <span v-if="!error && !loading">{{ f.count }}</span>
          </button>
        </template>
      </div>
    </div>
    <div class="notices">
      <SiNotice v-if="error" type="error" :title="error" />
      <SiNotice v-if="assistError" type="warning" :title="assistError">
        <template #actions><el-button :disabled="assistLoading" @click="loadAssistDevices">重试协助状态</el-button></template>
      </SiNotice>
      <SiNotice v-if="!assistListForbidden && !isDesktopClient" title="当前在浏览器中查看在线人员"
        description="仅系统管理员可在商衡 Windows 桌面客户端发起远程协助。" />
      <SiNotice v-else-if="!assistListForbidden && desktopAssist && !localAssistReady" type="warning"
        title="本机远程协助组件尚未就绪" :description="desktopAssist.unavailableReason || '仍可查询登录终端。'" />
      <template v-for="[id, item] in sessions" :key="id">
        <AdminAssistSession v-if="item.session" :session="item.session" :ending="item.ending" :error="item.error"
          @end="endSession(id)" @dismiss="dismissResult(id)" @reinvite="reinvite" />
        <SiNotice v-else-if="item.error" type="warning" :title="item.error" />
      </template>
    </div>
    <div v-if="loading && !items.length" class="si-wait" role="status">正在读取在线人员…</div>
    <EmptyState v-else-if="!error && !visible.length" title="当前筛选下暂无人员" description="可切换筛选条件或点击右上角刷新查看最新在线状态。" />
    <div v-else-if="!error" :class="{ directory: assistListForbidden }" class="people">
      <div class="person-row labels">
        <span>人员 / 部门</span>
        <div class="terminal"><span>终端</span><span>内网 IP</span><span v-if="!assistListForbidden">协助状态</span></div>
        <span>操作</span>
      </div>
      <div v-for="(row, index) of visible" :key="row.user.id" class="person-row">
        <button class="person" :aria-label="'查看 ' + row.user.display_name + ' 的登录终端'" :title="row.user.username + ' · ' + orgLabel(row.user)" @click="openSessions(row.user)">
          <span class="avatar" :class="'color-' + index % 6" aria-hidden="true">{{ row.user.display_name.slice(0, 1) }}</span>
          <span><strong>{{ row.user.display_name }}</strong><small>{{ row.user.organization?.department_name || '待分配' }}</small></span>
        </button>
        <div class="terminals">
          <div v-for="t in row.terminals" :key="t.key" class="terminal">
            <span class="machine"><component :is="t.web ? Globe : Monitor" :size="14" />{{ t.name }}</span>
            <span class="ip">{{ t.ip || '—' }}</span>
            <span v-if="!assistListForbidden" class="status" :data-state="deviceState(row.user, t.device)"
              :title="t.device?.unavailable_reason || t.label">
              <LockKeyhole v-if="deviceState(row.user, t.device) === 'locked'" :size="11" />{{ t.label }}
            </span>
          </div>
          <div v-if="!row.terminals.length" class="terminal">
            <span>—</span><span>—</span><span v-if="!assistListForbidden" class="status">{{ row.user.is_online ? '未报到' : '离线' }}</span>
          </div>
        </div>
        <button v-if="row.eligible && isDesktopClient" class="action primary" :disabled="!canInvite" @click="quickAssistFromRow(row)">
          {{ row.computers > 1 ? '选择电脑' : '发起协助' }}
        </button>
        <button v-else class="action" @click="openSessions(row.user)">查看详情</button>
      </div>
    </div>
    <footer v-if="!assistListForbidden && isDesktopClient"><ShieldCheck :size="15" />发起邀请后，需要对方在电脑上确认。</footer>

    <el-drawer v-if="drawerOpen || !choosing" v-model="drawerOpen" :title="choosing ? '发起远程协助' : '在线终端'"
      :modal-class="choosing ? 'assist-shade' : ''"
      class="online-drawer" size="min(450px, 96vw)" append-to-body
      :close-on-click-modal="!inviteSubmitting" :close-on-press-escape="!inviteSubmitting" :show-close="!inviteSubmitting">
      <SiNotice v-if="!selected" type="warning" :title="error || '人员已离线或账号已停用，请关闭后刷新。'" />
      <template v-else>
        <div class="identity">
          <span class="avatar" aria-hidden="true">{{ selected.display_name.slice(0, 1) }}</span>
          <strong>{{ selected.display_name }}</strong>{{ selected.organization?.department_name || '待分配' }}　{{ selected.username }}
        </div>
        <SiNotice v-if="invalidReason" type="warning" :title="invalidReason" />
        <SiNotice v-if="assistError" type="warning" :title="assistError">
          <template #actions><el-button :disabled="assistLoading" @click="loadAssistDevices">重试协助状态</el-button></template>
        </SiNotice>
        <template v-if="choosing">
          <div v-if="!assistListForbidden" class="choices" role="radiogroup" aria-label="选择目标电脑">
            <strong>选择目标电脑</strong>
            <label v-for="d in targets" :key="d.device_session_id" class="choice" :title="d.unavailable_reason || d.device_name">
              <span class="device-icon"><Monitor :size="19" /></span>
              <span class="device"><strong>{{ d.device_name }}</strong><small>{{ d.ip || '未知 IP' }}</small></span>
              <input v-if="canAssist(selected, d)" name="target" type="radio" :checked="inviteTarget?.device_session_id === d.device_session_id"
                :disabled="!canInvite || inviteSubmitting" @change="chooseTarget(d)" />
              <Check v-if="inviteTarget?.device_session_id === d.device_session_id" :size="12" class="check" />
              <span v-if="!canAssist(selected, d)" class="status" :data-state="deviceState(selected, d)">
                <LockKeyhole v-if="deviceState(selected, d) === 'locked'" :size="11" />{{ deviceLabel(selected, d) }}
              </span>
            </label>
          </div>
          <fieldset class="invite-form" :disabled="inviteSubmitting || assistListForbidden">
            <label for="assist-reason">协助原因</label>
            <select id="assist-reason" v-model="inviteForm.reason_category">
              <option v-for="o in ASSIST_REASON_OPTIONS" :key="o.value" :value="o.value">{{ o.label }}</option>
            </select>
            <strong>申请权限</strong>
            <div class="modes">
              <label v-for="mode in (['view_only','control'] as const)" :key="mode" class="choice">
                <component :is="mode === 'view_only' ? Eye : MousePointer2" :size="16" />
                {{ mode === 'view_only' ? '仅查看屏幕' : '查看和操作' }}
                <input v-model="inviteForm.requested_mode" type="radio" name="mode" :value="mode"
                  :disabled="mode === 'control' && !capabilities?.modes.includes(mode)" @change="inviteForm.extras = []" />
                <Check v-if="inviteForm.requested_mode === mode" :size="12" class="check" />
              </label>
            </div>
            <p>{{ inviteForm.requested_mode === 'view_only' ? '你可以看到对方共享的屏幕，不能操作鼠标和键盘。' : '对方接受后，你可以操作鼠标和键盘。对方可随时收回控制。' }}</p>
            <div v-if="inviteForm.requested_mode === 'control'" class="scope-row">
              <strong>双向复制粘贴 <span>按需申请</span></strong>
              <label><input v-model="inviteForm.extras" type="checkbox" value="clipboard" :disabled="!capabilities?.extras.includes('clipboard')" />文字和图片</label>
              <label><input v-model="inviteForm.extras" type="checkbox" value="files" :disabled="!capabilities?.extras.includes('files')" />文件和文件夹</label>
            </div>
            <div class="scope-row">
              <strong>申请共享屏幕</strong>
              <span v-if="displays.length === 1">{{ assistDisplayLabel(displays[0]) }}</span>
              <select v-else v-model="inviteForm.screen" aria-label="申请共享屏幕" :disabled="!displays.length">
                <option v-if="!displays.length" value="">{{ inviteTarget ? '暂无可用屏幕' : '主显示器' }}</option>
                <option v-if="displays.length > 1" value="all">全部显示器（{{ displays.length }} 台）</option>
                <option v-if="displays.length > 2" value="custom">选择多个显示器</option>
                <option v-for="d in displays" :key="d.screen_id" :value="d.screen_id">{{ assistDisplayLabel(d) }}</option>
              </select>
              <template v-if="inviteForm.screen === 'custom'">
                <label v-for="d in displays" :key="d.screen_id">
                  <input v-model="chosenScreens" type="checkbox" :value="d.screen_id" />{{ assistDisplayLabel(d) }}
                </label>
              </template>
              <span v-else-if="inviteForm.screen === 'all'">{{ displays.map(assistDisplayLabel).join('、') }}</span>
            </div>
            <SiNotice v-if="inviteTarget && !hasScope" type="warning" title="无法确认共享范围，请刷新或更新双方协助组件。" />
            <strong>其他权限 <span>按需申请</span></strong>
            <div class="extras">
              <label><input v-model="inviteForm.extras" type="checkbox" value="system_audio" :disabled="!capabilities?.extras.includes('system_audio')" />收听系统声音</label>
              <template v-if="inviteForm.requested_mode === 'control'">
                <label><input v-model="inviteForm.extras" type="checkbox" value="microphone" :disabled="!capabilities?.extras.includes('microphone')" />传送我的麦克风</label>
                <label><input v-model="inviteForm.extras" type="checkbox" value="display_settings" :disabled="!capabilities?.extras.includes('display_settings')" />临时调整分辨率和缩放</label>
              </template>
            </div>
            <label for="assist-note">补充说明 <span>选填</span><span>{{ Array.from(inviteForm.reason_note).length }} / 120</span></label>
            <textarea id="assist-note" :value="inviteForm.reason_note" rows="2" @input="limitNote" />
          </fieldset>
        </template>
        <template v-else>
          <p class="drawer-meta">{{ orgLabel(selected) }}</p>
          <p class="drawer-meta">最近活跃：{{ selected.last_active_at ? formatDateTime(selected.last_active_at) : '从未登录' }}</p>
          <template v-if="targets.length">
            <h4 class="drawer-sub">Windows 协助终端（{{ targets.length }}）</h4>
            <ul class="client-list">
              <li v-for="d in targets" :key="d.device_session_id" class="client-item">
                <div class="client-info">
                  <strong>{{ d.device_name }} · {{ deviceLabel(selected, d) }}</strong>
                  <p class="client-line">内网 IP：{{ d.ip || '未知' }} <span v-if="d.client_version"> · v{{ d.client_version }}</span></p>
                  <p v-if="d.reported_at" class="client-line">最近报到：{{ formatDateTime(d.reported_at) }}</p>
                  <p v-if="d.unavailable_reason" class="client-reason">{{ d.unavailable_reason }}</p>
                </div>
              </li>
            </ul>
          </template>
          <h4 class="drawer-sub">当前活跃终端（{{ selected.active_clients.length }}）</h4>
          <div v-if="selected.active_clients.length" class="filters" role="group" aria-label="登录终端类型">
            <button v-for="kind in (['all','windows','web'] as const)" :key="kind" :aria-pressed="clientFilter === kind" @click="clientFilter = kind">
              {{ kind === 'all' ? '全部' : kind === 'windows' ? 'Windows 客户端' : 'Web 端' }}
            </button>
          </div>
          <EmptyState v-if="!loginClients.length" compact title="当前无匹配的在线终端" description="仅显示近 2 分钟内收到页面心跳的登录终端。" />
          <ul v-else class="client-list">
            <li v-for="c in loginClients" :key="c.session_id" class="client-item">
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
      </template>
      <template v-if="choosing" #footer>
        <button class="action" :disabled="inviteSubmitting" @click="drawerOpen = false">取消</button>
        <button class="action send" :disabled="!hasScope || !canInvite || inviteSubmitting" @click="submitInvite">
          <Send :size="15" />{{ inviteSubmitting ? '正在发送…' : '发送邀请' }}
        </button>
      </template>
    </el-drawer>
  </section>
</template>

<style scoped>
.online-panel {
  container-type: inline-size;
  border: 1px solid var(--si-hair);
  border-radius: var(--si-radius-card);
  color: var(--si-ink-1);
  background: var(--si-surface-1);
  font: var(--si-font-body);
  font-variant-numeric: tabular-nums;
}
.heading, .toolbar, .identity, footer, .machine, .person, .choice, .device-icon, .action, .filters, .status, .avatar {
  display: flex;
  align-items: center;
}
.heading, .toolbar { padding: 22px 22px 0; gap: 10px; flex-wrap: wrap; justify-content: space-between; }
.heading h2 { margin: 0; font: var(--si-font-title); font-size: calc(22px * var(--si-fs)); }
.heading span, footer, .identity, small, .invite-form p, .invite-form span {
  color: var(--si-ink-3);
  font: var(--si-font-meta);
}
.action, .person, .filters button { background: transparent; color: inherit; border: 0; font: inherit; padding: 0; cursor: pointer; }
.action {
  border-radius: var(--si-radius-sm);
  border: 1px solid var(--si-hair);
  min-height: 34px;
  padding: 0 12px;
  gap: 6px;
  font: var(--si-font-label-sm);
  font-weight: 600;
  white-space: nowrap;
  justify-content: center;
  justify-self: end;
}
.refresh { margin-left: auto; }
.primary { color: var(--si-blue-ink); border-color: var(--si-brand-line); background: var(--si-blue-tint); }
.action:hover:enabled { color: var(--si-blue-ink); border-color: var(--si-brand); }
.action:disabled, .filters button:disabled { opacity: .55; cursor: default; }
.toolbar { padding-block: 18px 16px; }
.search-box { width: min(370px, 100%); flex: 1 1 260px; max-width: 370px; }
.search-box :deep(input::placeholder) { color: var(--si-ink-3); }
.search-box :deep(.el-input__wrapper) { min-height: 41px; box-sizing: border-box; }
.filters { margin: 0; flex-wrap: wrap; padding: 3px; gap: 2px; background: var(--si-bg-canvas); border-radius: var(--si-radius-control); }
.filters button { padding: 6px 13px; border-radius: var(--si-radius-sm); color: var(--si-ink-3); font: var(--si-font-meta); }
.filters button[aria-pressed="true"] { color: var(--si-blue-ink); background: var(--si-surface-1); box-shadow: var(--si-shadow-1); font-weight: 600; }
.filters span { margin-left: 3px; }
.notices > *, .si-wait { margin: 0 22px 12px; }
.person-row {
  display: grid;
  grid-template-columns: minmax(0, 22.7fr) minmax(0, 65fr) minmax(calc(88px * var(--si-fs)), 12.3fr);
  align-items: center;
  min-height: 66px;
  padding: 11px 22px;
  box-sizing: border-box;
  border-top: 1px solid var(--si-hair-faint);
  overflow-wrap: anywhere;
}
.person-row:has(.terminal + .terminal) { padding-block: 12px; }
.person-row:not(.labels):hover { background: var(--si-hover-bg); }
.labels { min-height: 41px; padding-block: 10px; background: var(--si-card-2); color: var(--si-ink-3); font: var(--si-font-meta); }
.labels > :last-child { justify-self: end; }
.person { gap: 9px; text-align: left; white-space: normal; padding-right: 8px; }
.person:hover strong { text-decoration: underline; }
.person strong, .identity strong { color: var(--si-ink-1); font: var(--si-font-h4); }
small { display: block; }
.avatar {
  flex: none;
  justify-content: center;
  width: 34px;
  height: 34px;
  border-radius: 50%;
  color: var(--si-blue-ink);
  background: var(--si-blue-tint);
  font: var(--si-font-h4);
}
.color-1, .color-5 { background: var(--si-k-org-bg); color: var(--si-k-org-ink); }
.color-2 { background: var(--si-k-person-bg); color: var(--si-k-person-ink); }
.color-3 { background: var(--si-warn-soft); color: var(--si-warn-ink); }
.color-4 { background: var(--si-bg-canvas); color: var(--si-ink-2); }
.terminals { display: grid; gap: 4px; }
.terminal { display: grid; grid-template-columns: 44% 32% 24%; align-items: center; }
.directory .terminal { grid-template-columns: 56% 44%; }
.terminal > span { min-width: 0; margin-right: 8px; }
.machine { gap: 7px; }
.machine svg { flex: none; color: var(--si-ink-3); }
.ip { color: var(--si-ink-3); }
.status {
  overflow-wrap: anywhere;
  gap: 5px;
  padding: 5px 8px;
  font: var(--si-font-badge);
  justify-self: start;
  border-radius: var(--si-radius-tag);
  color: var(--si-ink-2);
  background: var(--si-bg-canvas);
}
.status[data-state="available"] { color: var(--si-blue-ink); background: var(--si-blue-tint); }
.status[data-state="available"]::before { content: ''; width: 7px; height: 7px; background: currentColor; border-radius: 50%; }
.status[data-state="locked"], .status[data-state="component_unavailable"] { color: var(--si-warn-ink); background: var(--si-warn-soft); }
.status[data-state="busy"] { color: var(--si-k-org-ink); background: var(--si-k-org-bg); }
footer { padding: 10px 22px; border-top: 1px solid var(--si-hair-faint); gap: 8px; }
@container (max-width: 740px) {
  .person-row, .heading, .toolbar, footer { padding-inline: 14px; }
  .person-row { grid-template-columns: minmax(0, 1fr) minmax(0, 3.3fr) calc(80px * var(--si-fs)); }
  .terminal { grid-template-columns: 39% 34% 27%; }
  .filters button { padding-inline: 9px; }
}
@container (max-width: 595px) {
  .labels { display: none; }
  .person-row { grid-template-columns: minmax(0, 1fr) auto; row-gap: 8px; }
  .terminals { grid-area: 2 / 1 / auto / -1; }
  .search-box { max-width: none; }
}
:global(.el-overlay.assist-shade) { background-color: color-mix(in srgb, var(--si-mask) 72%, transparent); }
:global(.online-drawer.el-drawer.rtl) { border-radius: 0; --el-drawer-padding-primary: 24px; }
:global(.online-drawer .el-drawer__header) { padding: 19px 24px; border-bottom: 1px solid var(--si-hair-faint); margin: 0; }
:global(.online-drawer .el-drawer__body) { padding: 18px 24px; overflow-wrap: anywhere; }
:global(.online-drawer .el-drawer__footer) { display: flex; justify-content: flex-end; gap: 9px; padding: 16px 24px 20px; border-top: 1px solid var(--si-hair-faint); }
.identity { gap: 9px; margin-bottom: 16px; flex-wrap: wrap; }
.choices, .invite-form { display: grid; gap: 8px; font: var(--si-font-body); color: var(--si-ink-1); }
.choice {
  box-sizing: border-box;
  position: relative;
  gap: 12px;
  border: 1px solid var(--si-hair);
  border-radius: var(--si-radius-control);
  padding: 9px 13px;
  cursor: pointer;
}
.choice:has(.status) { cursor: default; background: var(--si-card-2); border-color: var(--si-hair-faint); color: var(--si-ink-3); }
.choice:has(.status) strong { font-weight: 400; }
.device-icon { width: 36px; height: 36px; justify-content: center; flex: none; border-radius: var(--si-radius-sm); background: var(--si-bg-canvas); color: var(--si-ink-3); }
.device { flex: 1; min-width: 0; }
.choice input { margin: 0 0 0 auto; appearance: none; flex: none; width: 17px; height: 17px; border: 1px solid var(--si-hair-strong); border-radius: 50%; cursor: pointer; }
.choice input:checked { border-color: var(--si-brand); background: var(--si-brand); }
.choice:has(input:checked) .device-icon { color: var(--si-blue-ink); background: var(--si-blue-tint); }
.choice:has(input:checked) { border-color: var(--si-brand); background: var(--si-zone-l); color: var(--si-blue-ink); font-weight: 600; }
.invite-form { padding: 0; border: none; margin: 0; min-width: 0; }
.invite-form > label, .invite-form > strong { margin-top: 10px; display: flex; gap: 5px; font-weight: 600; }
.invite-form > label span:last-child { margin-left: auto; }
.invite-form select, .invite-form textarea {
  box-sizing: border-box;
  padding: 7px 12px;
  border-radius: var(--si-radius-sm);
  border: 1px solid var(--si-hair);
  font: inherit;
  color: inherit;
  background: var(--si-field);
  min-height: 38px;
  min-width: 0;
}
.invite-form textarea { min-height: 68px; resize: vertical; }
.invite-form p { margin: 0; }
.modes { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 9px; }
.modes .choice { min-height: 47px; gap: 7px; font: var(--si-font-label-sm); }
.scope-row, .extras { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 14px; }
.scope-row { margin-top: 8px; min-height: 24px; }
.scope-row strong { margin-right: auto; }
.scope-row select { width: auto; min-width: 124px; max-width: 100%; }
.scope-row label, .extras label { display: flex; align-items: center; gap: 6px; font: var(--si-font-meta); }
.scope-row input, .extras input { margin: 0; width: 16px; height: 16px; accent-color: var(--si-brand); }
.invite-form label:has(input:disabled) { color: var(--si-ink-3); cursor: default; }
.invite-form label:has(input:disabled) input { cursor: default; }
.modes .choice:has(input:disabled) { background: var(--si-card-2); border-color: var(--si-hair-faint); }
.check { position: absolute; right: 16px; color: var(--si-white); pointer-events: none; }
.online-drawer .action { color: var(--si-ink-1); padding: 0 16px; min-height: 40px; font: var(--si-font-h4); }
.online-drawer .send, .online-drawer .send:enabled:hover { color: var(--si-white); background: var(--si-brand); border-color: var(--si-brand); }
.online-drawer .send:enabled:hover { background: var(--si-blue-press); }
.choice:has(input:focus-visible), .invite-form :is(select, textarea):focus { outline: 1px solid var(--si-focus); box-shadow: var(--si-ring); }
.drawer-meta { margin: 0 0 6px; color: var(--si-ink-3); font: var(--si-font-meta); }
.drawer-sub + .filters { margin-bottom: 10px; }
.drawer-sub { margin: 16px 0 10px; color: var(--si-ink-1); font: var(--si-font-h3); }
.client-list { list-style: none; padding: 0; margin: 0; display: grid; gap: 10px; }
.client-item { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 12px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-card-2); }
.client-info { overflow-wrap: anywhere; display: grid; gap: 4px; min-width: 0; }
.client-head { display: flex; align-items: center; gap: 8px; }
.client-ver { color: var(--si-ink-3); font: var(--si-font-meta); }
.client-line { margin: 0; color: var(--si-ink-2); font: var(--si-font-meta); overflow-wrap: anywhere; }
.client-reason { margin: 2px 0 0; color: var(--si-ink-3); font: var(--si-font-meta); }
</style>
