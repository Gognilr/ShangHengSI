<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { RefreshCw, Search } from '@lucide/vue'
import { adminUsersApi, type ActiveClient, type UserRow } from '@/api/admin'
import { ApiError } from '@/api/http'
import EmptyState from '@/components/EmptyState.vue'
import SettingSection from '@/components/SettingSection.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import { useAuthStore } from '@/stores/auth'
import { formatDateTime, formatDateTimeMinute } from '@/utils/time'

type FilterKind = 'all' | 'online' | 'offline' | 'web' | 'windows'

const auth = useAuthStore()
const loading = ref(false)
const error = ref('')
const items = ref<UserRow[]>([])
const filter = ref<FilterKind>('online')
const query = ref('')

const drawerOpen = ref(false)
const selected = ref<UserRow | null>(null)
const kickingId = ref('')

const activeUsers = computed(() => items.value.filter(u => u.status === 'active'))
const onlineCount = computed(() => activeUsers.value.filter(u => u.is_online).length)
const webCount = computed(() => activeUsers.value.filter(u => u.active_clients.some(c => c.kind === 'web')).length)
const windowsCount = computed(() => activeUsers.value.filter(u => u.active_clients.some(c => c.kind === 'windows')).length)

const filters = computed(() => [
  { key: 'online' as const, label: '在线', count: onlineCount.value },
  { key: 'all' as const, label: '全部活跃', count: activeUsers.value.length },
  { key: 'offline' as const, label: '离线', count: activeUsers.value.length - onlineCount.value },
  { key: 'web' as const, label: 'Web 端', count: webCount.value },
  { key: 'windows' as const, label: 'Windows 客户端', count: windowsCount.value },
])

const visible = computed(() => {
  const q = query.value.trim().toLowerCase()
  return activeUsers.value
    .filter(u => {
      if (filter.value === 'online' && !u.is_online) return false
      if (filter.value === 'offline' && u.is_online) return false
      if (filter.value === 'web' && !u.active_clients.some(c => c.kind === 'web')) return false
      if (filter.value === 'windows' && !u.active_clients.some(c => c.kind === 'windows')) return false
      if (q && !u.display_name.toLowerCase().includes(q) && !u.username.toLowerCase().includes(q)) return false
      return true
    })
    .sort((a, b) => Number(b.is_online) - Number(a.is_online)
      || (Date.parse(b.last_active_at ?? '') || 0) - (Date.parse(a.last_active_at ?? '') || 0))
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

async function load() {
  loading.value = true
  error.value = ''
  try {
    const res = await adminUsersApi.list()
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

onMounted(() => void load())
</script>

<template>
  <div class="online-panel">
    <SettingSection title="在线人员监控" description="基于页面可见时的实时心跳（近 2 分钟内有活动判定为在线），自动区分 Web 浏览器与 Windows 客户端。" stacked>
      <template #actions>
        <el-button :loading="loading" @click="load">
          <RefreshCw :size="14" class="btn-icon" />刷新
        </el-button>
      </template>

      <SiNotice v-if="error" type="warning" :closable="false" :title="error" />

      <dl class="summary-cards">
        <div class="summary-card">
          <dt>当前在线</dt>
          <dd class="num">{{ onlineCount }} <span class="sub">/ {{ activeUsers.length }}</span></dd>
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
        <el-input v-model="query" placeholder="搜索姓名或用户名" clearable class="search-box">
          <template #prefix><Search :size="14" /></template>
        </el-input>
      </div>

      <EmptyState
        v-if="!loading && !visible.length"
        title="当前筛选下暂无人员"
        description="可切换筛选条件或点击右上角刷新查看最新在线状态。"
      />

      <el-table v-else :data="visible" v-loading="loading" stripe>
        <el-table-column label="人员" min-width="160">
          <template #default="{ row }">
            <div class="person">
              <span class="name">{{ row.display_name }}</span>
              <span class="username">{{ row.username }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="公司 / 部门" min-width="180">
          <template #default="{ row }">
            <span class="muted">{{ orgLabel(row) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="在线状态与终端" min-width="230">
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
        <el-table-column label="最近活跃" width="150">
          <template #default="{ row }">
            <span class="muted num">{{ relativeActive(row.last_active_at) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="110" align="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openSessions(row)">
              {{ row.active_clients.length ? `终端 (${row.active_clients.length})` : '详情' }}
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </SettingSection>

    <el-drawer
      v-model="drawerOpen"
      :title="selected ? `在线终端 · ${selected.display_name}` : '在线终端'"
      size="min(480px, 92vw)"
      append-to-body
    >
      <template v-if="selected">
        <p class="drawer-meta">账号：{{ selected.username }} · {{ orgLabel(selected) }}</p>
        <p class="drawer-meta">最近活跃：{{ selected.last_active_at ? formatDateTime(selected.last_active_at) : '从未登录' }}</p>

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
              <p class="client-line">IP：{{ c.ip || '未知' }}</p>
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
  </div>
</template>

<style scoped>
.online-panel { display: grid; gap: 16px; min-width: 0; }
.btn-icon { margin-right: 4px; }
.summary-cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin: 0 0 14px; }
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
.search-box { width: 220px; }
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
</style>
