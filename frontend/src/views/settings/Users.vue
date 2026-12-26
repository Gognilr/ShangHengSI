<script setup lang="ts">
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import { ElMessage, ElMessageBox, type FormInstance, type FormRules } from 'element-plus'
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { accountDirectoryApi, adminRolesApi, adminUsersApi, type AccountCompany, type ActiveClient, type RoleRow, type UserPatchBody, type UserRow } from '@/api/admin'
import AccountDirectory from '@/components/settings/AccountDirectory.vue'
import EmptyState from '@/components/EmptyState.vue'
import RowMore from '@/components/RowMore.vue'
import { ApiError } from '@/api/http'
import { useAuthStore } from '@/stores/auth'
import { userStatusLabel } from '@/utils/labels'
import { formatDateTime, formatDateTimeMinute } from '@/utils/time'
import { ArrowLeft, Plus, Search } from '@lucide/vue'

type Scope = { companyId: string; departmentId?: string }
type Filters = Scope & { query: string; pending: boolean }
type Drawer = '' | 'detail' | 'create' | 'edit' | 'assign'
type PresenceFilter = 'all' | 'online' | 'offline' | 'web' | 'windows'
const auth = useAuthStore()
const route = useRoute()
const items = ref<UserRow[]>([])
const companies = ref<AccountCompany[]>([])
const roles = ref<RoleRow[]>([])
const activeTab = ref('people')
const canAssign = computed(() => companies.value.some(c => c.enabled && c.departments.some(d => d.enabled)))
const query = ref('')
const searchInput = ref<{ focus: () => void }>()
const pageRef = ref<HTMLElement>()
const companyFilter = ref('')
const deptFilter = ref('')
const pendingOnly = ref(false)
const presenceFilter = ref<PresenceFilter>(route.query.online === '1' ? 'online' : 'all')
const onlineCount = computed(() => items.value.filter(row => row.is_online).length)
const pending = computed(() => items.value.filter(row => !row.organization).length)
const companyInScope = computed(() => companies.value.find(c => c.id === companyFilter.value))
const departments = computed(() => companyInScope.value?.departments ?? [])
const departmentInScope = computed(() => departments.value.find(d => d.id === deptFilter.value))
const matchesPresence = (row: UserRow) => {
  if (presenceFilter.value === 'online') return row.is_online
  if (presenceFilter.value === 'offline') return !row.is_online
  if (presenceFilter.value === 'web') return row.active_clients.some(c => c.kind === 'web')
  if (presenceFilter.value === 'windows') return row.active_clients.some(c => c.kind === 'windows')
  return true
}
const matchesScope = (row: UserRow) => pendingOnly.value ? !row.organization :
  (!companyFilter.value || row.organization?.company_id === companyFilter.value) &&
  (!deptFilter.value || row.organization?.department_id === deptFilter.value)
const visible = computed(() => {
  const q = query.value.trim().toLowerCase()
  return items.value.filter(row => matchesScope(row) && matchesPresence(row) &&
    (!q || row.display_name.toLowerCase().includes(q) || row.username.toLowerCase().includes(q)))
})
const moved = ref<{ name: string; action: string; label: string; scope: Scope } | null>(null)
const directoryReturn = ref<Filters | null>(null)

watch(() => route.query.online, val => {
  if (val === '1') {
    activeTab.value = 'people'
    presenceFilter.value = 'online'
  }
})

function clearFilters() {
  query.value = companyFilter.value = deptFilter.value = ''
  pendingOnly.value = false
  presenceFilter.value = 'all'
}

function clientBadges(row: UserRow): { key: string; label: string; kind: 'web' | 'windows' }[] {
  const badges: { key: string; label: string; kind: 'web' | 'windows' }[] = []
  if (row.active_clients.some(c => c.kind === 'web')) {
    badges.push({ key: 'web', label: 'Web', kind: 'web' })
  }
  const win = row.active_clients.find(c => c.kind === 'windows')
  if (win) {
    badges.push({
      key: 'windows',
      label: win.client_version ? `Windows v${win.client_version}` : 'Windows',
      kind: 'windows',
    })
  }
  return badges
}

function relativeActive(value: string | null): string {
  if (!value) return '未记录'
  const hasZone = /(Z|[+-]\d{2}:?\d{2})$/i.test(value)
  const d = new Date(hasZone ? value : value + 'Z')
  if (Number.isNaN(d.getTime())) return '未记录'
  const diffSec = Math.max(0, Math.floor((Date.now() - d.getTime()) / 1000))
  if (diffSec < 60) return '刚刚活跃'
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)} 分钟前`
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)} 小时前`
  if (diffSec < 86400 * 30) return `${Math.floor(diffSec / 86400)} 天前`
  return formatDateTimeMinute(value)
}

function setScope(target: Scope) {
  query.value = ''
  pendingOnly.value = false
  companyFilter.value = target.companyId
  deptFilter.value = target.departmentId ?? ''
}

function viewMembers(target: Scope) {
  directoryReturn.value = { companyId: companyFilter.value, departmentId: deptFilter.value, query: query.value, pending: pendingOnly.value }
  moved.value = null
  setScope(target)
  activeTab.value = 'people'
  void nextTick(() => searchInput.value?.focus())
}

function returnToDirectory() {
  activeTab.value = 'directory'
  void nextTick(() => pageRef.value?.querySelector<HTMLElement>('#tab-directory')?.focus())
}

watch(activeTab, (tab) => {
  if (tab !== 'directory') return
  moved.value = null
  const restore = directoryReturn.value
  if (!restore) return
  setScope(restore)
  normalizeScope()
  query.value = restore.query
  pendingOnly.value = restore.pending
  directoryReturn.value = null
})

function assignmentLabel(row: UserRow) {
  const org = row.organization
  return org ? org.company_name + ' / ' + org.department_name + (org.enabled ? '' : '（已停用）') : '待分配'
}
const loading = ref(false)
const loaded = ref(false)
const error = ref('')
const rolesById = computed(() => new Map(roles.value.map(role => [role.id, role])))
const roleName = (id: number) => rolesById.value.get(id)?.name ?? '已删除的角色'
function prominentRole(ids: number[]) {
  // 多角色只收起次要标签；现有管理角色不能在列表中被普通角色遮住。
  const first = ids.find(id => rolesById.value.get(id)?.builtin === 'sys_admin') ??
    ids.find(id => rolesById.value.get(id)?.builtin === 'biz_admin') ?? ids[0]
  return first === undefined ? '' : roleName(first)
}
const defaultRole = computed(() => roles.value.find(r => r.builtin === 'user')?.id)

function normalizeScope() {
  if (companyFilter.value && !companyInScope.value) {
    companyFilter.value = ''
    deptFilter.value = ''
  } else if (deptFilter.value && !departmentInScope.value) {
    deptFilter.value = ''
  }
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const [users, roleList, directory] = await Promise.all([adminUsersApi.list(), adminRolesApi.list(), accountDirectoryApi.list()])
    companies.value = directory
    items.value = users.items
    roles.value = roleList.items
    normalizeScope()
    if (editing.value) {
      const updated = items.value.find(row => row.id === editing.value?.id)
      if (updated) editing.value = updated
    }
  } catch (e) {
    error.value = e instanceof ApiError ? '加载失败：' + e.message : '加载失败，请重新加载'
  } finally {
    loading.value = false
    loaded.value = true
  }
}
onMounted(load)

const isSelf = (row: UserRow) => row.id === auth.user?.id
function errText(e: unknown, fallback: string): string {
  return e instanceof ApiError ? e.message : fallback
}

const formRef = ref<FormInstance>()
const drawer = ref<Drawer>('')
const drawerOpen = ref(false)
const editing = ref<UserRow | null>(null)
const submitting = ref(false)
const form = reactive({ username: '', display_name: '', password: '', company: '', department: '', role_ids: [] as number[] })
const chosenCompany = computed(() => companies.value.find(c => c.id === form.company))
const chosenDepartment = computed(() => chosenCompany.value?.departments.find(d => d.id === form.department))
const editingOrg = computed(() => editing.value?.organization)
const requiresOrg = computed(() => drawer.value === 'create' || drawer.value === 'assign' || !!editingOrg.value || !!form.company)
const changedOrg = computed(() => (editingOrg.value?.department_id ?? '') !== form.department ||
  (editingOrg.value?.company_id ?? '') !== form.company)
const formError = ref('')
const conflict = ref(false)
const prefilled = ref(false)
let drawerTrigger: HTMLElement | null = null
const drawerTitle = computed(() => {
  if (drawer.value === 'create') return '新增账号'
  const title = drawer.value === 'detail' ? '账号详情' : drawer.value === 'assign' ? '分配归属' : '编辑账号'
  return editing.value ? title + ' · ' + editing.value.display_name : title
})
const freshRow = computed(() => items.value.find(row => row.id === editing.value?.id))

function organizationChanged() {
  prefilled.value = false
  if (!conflict.value) formError.value = ''
}
function companyChanged() {
  form.department = ''
  formRef.value?.clearValidate('department')
  organizationChanged()
}
function validateDepartment(_rule: unknown, value: string, callback: (e?: Error) => void) {
  if (requiresOrg.value && !value) return callback(new Error('请选择所属部门'))
  if (changedOrg.value && (!chosenCompany.value?.enabled || !chosenDepartment.value?.enabled)) {
    return callback(new Error('请选择启用的公司和部门'))
  }
  callback()
}

function validatePassword(_rule: unknown, value: string, callback: (e?: Error) => void) {
  if (value.length < 8) return callback(new Error('密码至少 8 位'))
  if (value.length > 128) return callback(new Error('密码不能超过 128 位'))
  if (!/[A-Za-z]/.test(value) || !/\d/.test(value)) return callback(new Error('密码须同时包含字母和数字'))
  callback()
}

const rules: FormRules = {
  username: [
    { required: true, message: '请输入用户名', trigger: 'blur' },
    { max: 50, message: '用户名不能超过 50 个字符', trigger: 'blur' },
    { pattern: /^[A-Za-z0-9_.@-]+$/, message: '用户名只能包含字母、数字和 _ . @ -', trigger: 'blur' },
  ],
  display_name: [
    { required: true, whitespace: true, message: '请输入显示名', trigger: 'blur' },
    { max: 50, message: '显示名不能超过 50 个字符', trigger: 'blur' },
  ],
  company: [{ validator: (_rule, value, done) => done(requiresOrg.value && !value ? new Error('请选择所属公司') : undefined), trigger: 'change' }],
  department: [{ validator: validateDepartment, trigger: 'change' }],
  password: [{ required: true, validator: validatePassword, trigger: 'blur' }],
  role_ids: [{ type: 'array', required: true, min: 1, message: '至少选一个角色', trigger: 'change' }],
}

function openDrawer(mode: Exclude<Drawer, ''>) {
  if (!drawerOpen.value) {
    drawerTrigger = document.activeElement instanceof HTMLElement ? document.activeElement : null
  }
  formError.value = ''
  conflict.value = false
  moved.value = null
  drawer.value = mode
  drawerOpen.value = true
  void nextTick(() => formRef.value?.clearValidate())
}

function openCreate() {
  const company = !pendingOnly.value && companyInScope.value?.enabled ? companyInScope.value : undefined
  const department = company && departmentInScope.value?.enabled ? departmentInScope.value : undefined
  Object.assign(form, { username: '', display_name: '', password: '', company: company?.id ?? '',
    department: department?.id ?? '', role_ids: defaultRole.value ? [defaultRole.value] : [] })
  prefilled.value = !!company
  editing.value = null
  openDrawer('create')
}

function openUser(row: UserRow, mode: 'detail' | 'edit' | 'assign') {
  Object.assign(form, { username: row.username, display_name: row.display_name, password: '', role_ids: [...row.role_ids],
    company: row.organization?.company_id ?? '', department: row.organization?.department_id ?? '' })
  prefilled.value = false
  editing.value = row
  openDrawer(mode)
}

function onDrawerClosed() {
  form.password = ''
  drawer.value = ''
  editing.value = null
  if (drawerTrigger?.isConnected) drawerTrigger.focus()
  else searchInput.value?.focus()
  drawerTrigger = null
}

function resumeAfterConflict() {
  if (error.value || !freshRow.value || !editing.value) return
  // 只重设归属的并发比较基线；其他字段保留打开时的基线，未改字段仍不发送。
  editing.value = { ...editing.value, organization: freshRow.value.organization }
  conflict.value = false
  formError.value = ''
  formRef.value?.clearValidate(['company', 'department'])
}

function movedNotice(row: UserRow, transfer: boolean) {
  const org = row.organization
  if (!org || matchesScope(row)) return
  moved.value = { name: row.display_name, action: transfer ? '已调至' : '已分配至', label: assignmentLabel(row),
    scope: { companyId: org.company_id, departmentId: org.department_id } }
}

function goToDestination() {
  if (moved.value) setScope(moved.value.scope)
  moved.value = null
  void nextTick(() => searchInput.value?.focus())
}

async function submit() {
  if (submitting.value || conflict.value || !formRef.value) return
  submitting.value = true
  formError.value = ''
  try {
    if (!await formRef.value.validate().catch(() => false)) {
      formRef.value.$el?.querySelector('.is-error input')?.focus()
      return
    }
    const choice = { company_id: form.company, department_id: form.department }
    if (drawer.value === 'create') {
      await adminUsersApi.create({
        organization: choice, username: form.username.trim(), display_name: form.display_name.trim(),
        password: form.password, role_ids: form.role_ids,
      })
      ElMessage.success('账号已创建，首次登录须修改密码')
    } else if (editing.value && (drawer.value === 'edit' || drawer.value === 'assign')) {
      const row = editing.value
      const body: UserPatchBody = {}
      if (changedOrg.value) body.organization = { ...choice, previous_department_id: row.organization?.department_id ?? null }
      if (drawer.value === 'edit') {
        if (form.display_name.trim() !== row.display_name) body.display_name = form.display_name.trim()
        const roleIds = [...form.role_ids].sort((a, b) => a - b)
        if (!isSelf(row) && roleIds.join() !== [...row.role_ids].sort((a, b) => a - b).join()) body.role_ids = roleIds
      }
      if (Object.keys(body).length) {
        const updated = await adminUsersApi.update(row.id, body)
        if (body.organization) movedNotice(updated, !!row.organization)
        ElMessage.success(body.organization && !body.role_ids ? '归属已保存，原角色和权限不变' : '账号已保存')
      }
    }
    await load()
    drawerOpen.value = false
  } catch (e) {
    if (e instanceof ApiError && ['ORG_CHANGED', 'ORG_DISABLED', 'ORG_MISMATCH'].includes(e.code)) {
      conflict.value = e.code === 'ORG_CHANGED'
      formError.value = conflict.value ? '别人已修改该账号的归属。请核对最新归属，再继续保存。' : e.message
      await load()
    } else {
      formError.value = errText(e, '保存失败，请稍后重试')
    }
  } finally {
    submitting.value = false
  }
}

// ---- 停用 / 启用 ----
async function toggleStatus(row: UserRow) {
  const disabling = row.status === 'active'
  try {
    if (disabling) {
      await ElMessageBox.confirm(
        `停用后「${row.display_name}」将立即退出登录且无法再登录，已有的审核数据保留。`,
        '停用账号',
        { type: 'warning', confirmButtonText: '停用', cancelButtonText: '取消' },
      )
    }
  } catch {
    return
  }
  try {
    await adminUsersApi.update(row.id, { status: disabling ? 'disabled' : 'active' })
    ElMessage.success(disabling ? '账号已停用' : '账号已启用')
    await load()
  } catch (e) {
    ElMessage.error(errText(e, '操作失败，请稍后重试'))
  }
}

// ---- 强制下线（V31-U5F 7.2）与单会话踢出（V3261213-02） ----
const kickingId = ref('')
async function kickClient(row: UserRow, client: ActiveClient) {
  const kindLabel = client.kind === 'windows' ? `Windows 客户端${client.device_name ? '（' + client.device_name + '）' : ''}` : 'Web 浏览器'
  try {
    await ElMessageBox.confirm(
      `下线后「${row.display_name}」在 ${kindLabel} 上的登录将立即失效，客户端需重新登录。`,
      '下线此终端',
      { type: 'warning', confirmButtonText: '确认下线', cancelButtonText: '取消' },
    )
  } catch { return }
  kickingId.value = client.session_id
  try {
    await adminUsersApi.kickSession(row.id, client.session_id)
    ElMessage.success('已下线该终端')
    await load()
  } catch (e) {
    ElMessage.error(errText(e, '下线失败，请稍后重试'))
  } finally {
    kickingId.value = ''
  }
}

async function forceLogout(row: UserRow) {
  try {
    await ElMessageBox.confirm(`「${row.display_name}」在所有设备上的登录将立即失效，需要重新登录。`, '强制下线',
      { type: 'warning', confirmButtonText: '强制下线', cancelButtonText: '取消' })
  } catch { return }
  try {
    await adminUsersApi.forceLogout(row.id)
    ElMessage.success(isSelf(row) ? '已退出你的其他设备' : '已强制下线')
    await load()
  } catch (e) {
    ElMessage.error(errText(e, '操作失败，请稍后重试'))
  }
}

// ---- 受控账号恢复（PRD-A02 / P1-12：严禁管理员代设登录密码） ----
const recoveryTarget = ref<UserRow | null>(null)
const recoveryReason = ref('')
const recoverySubmitting = ref(false)
const recoveryError = ref('')

const activeRecovery = computed(() => recoveryTarget.value?.active_recovery ?? null)
const isRecoveryInitiator = computed(
  () => Boolean(activeRecovery.value?.initiator_id && activeRecovery.value.initiator_id === auth.user?.id),
)

function openRecovery(row: UserRow) {
  recoveryTarget.value = row
  recoveryReason.value = ''
  recoveryError.value = ''
}

function syncRecoveryTarget() {
  if (!recoveryTarget.value) return
  const fresh = items.value.find(row => row.id === recoveryTarget.value?.id) ?? null
  recoveryTarget.value = fresh
}

async function submitInitiateRecovery() {
  if (!recoveryTarget.value || recoverySubmitting.value) return
  recoverySubmitting.value = true
  recoveryError.value = ''
  try {
    const res = await adminUsersApi.initiateRecovery(recoveryTarget.value.id, recoveryReason.value.trim() || undefined)
    ElMessage.success(res.message || (res.account_frozen ? '账号已冻结并退出全部设备' : '已发起账号恢复申请'))
    await load()
    if (res.account_frozen) recoveryTarget.value = null
    else syncRecoveryTarget()
  } catch (e) {
    recoveryError.value = errText(e, '发起账号恢复失败，请稍后重试')
  } finally {
    recoverySubmitting.value = false
  }
}

async function submitApproveRecovery() {
  if (!recoveryTarget.value || !activeRecovery.value || recoverySubmitting.value) return
  recoverySubmitting.value = true
  recoveryError.value = ''
  try {
    const res = await adminUsersApi.approveRecovery(recoveryTarget.value.id, activeRecovery.value.id)
    ElMessage.success(res.message || '审批已通过，已开启 15 分钟本人恢复窗口')
    await load()
    syncRecoveryTarget()
  } catch (e) {
    recoveryError.value = errText(e, '审批失败，请稍后重试')
  } finally {
    recoverySubmitting.value = false
  }
}

async function submitRejectRecovery() {
  if (!recoveryTarget.value || !activeRecovery.value || recoverySubmitting.value) return
  recoverySubmitting.value = true
  recoveryError.value = ''
  try {
    const res = await adminUsersApi.rejectRecovery(recoveryTarget.value.id, activeRecovery.value.id)
    ElMessage.success(res.message || '已处理该恢复申请')
    await load()
    recoveryTarget.value = null
  } catch (e) {
    recoveryError.value = errText(e, '操作失败，请稍后重试')
  } finally {
    recoverySubmitting.value = false
  }
}

</script>

<template>
  <div ref="pageRef" class="settings-page users-page">

    <div v-if="error" class="load-error">
      <SiNotice type="error" :title="error"><template #actions><el-button size="small" @click="load">重新加载</el-button></template></SiNotice>
    </div>

    <div class="account-toolbar" :class="{ 'new-account': activeTab === 'people' }">
      <el-button v-if="activeTab === 'people'" type="primary" class="account-create" :disabled="loading || !!error || !canAssign" @click="openCreate">
        <template #icon><Plus :size="16" :stroke-width="1.75" /></template>新增账号
      </el-button>
    <el-tabs v-model="activeTab" class="account-tabs">
      <el-tab-pane label="人员账号" name="people">
        <div v-if="!loaded" class="skel si-wait" aria-busy="true" aria-label="正在读取账号"><i v-for="n in 4" :key="n" /></div>
        <template v-else-if="!error">
          <SiNotice v-if="!canAssign" class="setup-note" title="请先在“公司与部门”中添加或启用公司和部门，再新增账号。">
            <template #actions><el-button link type="primary" @click="returnToDirectory">去公司与部门</el-button></template>
          </SiNotice>

          <div class="filters si-sticky-controls" role="group" aria-label="筛选人员账号">
            <el-input ref="searchInput" v-model="query" clearable aria-label="搜索账号" placeholder="搜姓名或用户名">
              <template #prefix><Search :size="16" :stroke-width="1.75" aria-hidden="true" /></template>
            </el-input>
            <div class="organization-filters">
              <el-select v-model="companyFilter" filterable clearable :disabled="pendingOnly" aria-label="筛选公司"
                placeholder="全部公司" value-on-clear="" @change="deptFilter = ''">
                <el-option v-for="c in companies" :key="c.id" :value="c.id" :label="c.name + (c.enabled ? '' : '（已停用）')" />
              </el-select>
              <el-select v-model="deptFilter" filterable clearable aria-label="筛选部门" placeholder="全部部门"
                value-on-clear="" :disabled="pendingOnly || !companyFilter">
                <el-option v-for="d in departments" :key="d.id" :value="d.id" :label="d.name + (d.enabled ? '' : '（已停用）')" />
              </el-select>
            </div>
            <el-button class="pending-toggle" :class="{ 'is-selected': pendingOnly }" :aria-pressed="pendingOnly"
              :aria-label="'待分配 ' + pending + ' 人'" @click="pendingOnly = !pendingOnly">
              待分配 <span class="filter-count" aria-hidden="true">{{ pending }}</span>
            </el-button>
          </div>

          <div class="presence-bar" role="tablist" aria-label="按在线状态筛选">
            <button type="button" role="tab" :aria-selected="presenceFilter === 'all'" :class="{ active: presenceFilter === 'all' }" @click="presenceFilter = 'all'">全部</button>
            <button type="button" role="tab" :aria-selected="presenceFilter === 'online'" :class="{ active: presenceFilter === 'online' }" @click="presenceFilter = 'online'">在线（{{ onlineCount }}）</button>
            <button type="button" role="tab" :aria-selected="presenceFilter === 'offline'" :class="{ active: presenceFilter === 'offline' }" @click="presenceFilter = 'offline'">离线</button>
            <button type="button" role="tab" :aria-selected="presenceFilter === 'web'" :class="{ active: presenceFilter === 'web' }" @click="presenceFilter = 'web'">Web 端</button>
            <button type="button" role="tab" :aria-selected="presenceFilter === 'windows'" :class="{ active: presenceFilter === 'windows' }" @click="presenceFilter = 'windows'">Windows 客户端</button>
          </div>

          <div class="list-meta">
            <span role="status">{{ visible.length }} 个账号<span v-if="visible.length !== items.length"> · 共 {{ items.length }} 个</span>
              <span v-if="pendingOnly && (companyFilter || deptFilter)"> · 待分配不按公司或部门筛选</span>
            </span>
            <el-button v-if="directoryReturn" link type="primary" @click="returnToDirectory">
              <template #icon><ArrowLeft :size="16" :stroke-width="1.75" /></template>返回名录
            </el-button>
          </div>

          <SiNotice v-if="moved" class="setup-note" :title="moved.name + ' ' + moved.action + ' ' + moved.label" closable @close="moved = null">
            <template #actions><el-button link type="primary" @click="goToDestination">查看该部门</el-button></template>
          </SiNotice>

          <div v-if="!visible.length" class="no-match">
            <EmptyState compact :title="pendingOnly && !pending ? '已全部分配' : items.length ? '没有符合条件的账号' : '暂无账号'" />
            <el-button v-if="pendingOnly && !pending" @click="pendingOnly = false">查看全部账号</el-button>
            <el-button v-else-if="items.length" @click="clearFilters">清空筛选</el-button>
          </div>

          <div v-else v-loading="loading" class="user-list" role="table" aria-label="人员账号">
            <div role="row" class="row-head">
              <span role="columnheader">人员 / 账号</span>
              <span role="columnheader">公司 / 部门</span>
              <span role="columnheader" class="role-column">角色</span>
              <span role="columnheader" class="presence-column">在线与终端</span>
              <span role="columnheader" class="login-column">最近登录</span>
              <span role="columnheader">账号状态</span>
              <span role="columnheader" class="actions-column">操作</span>
            </div>

            <div v-for="row in visible" :key="row.id" role="row" class="urow" :class="{ off: row.status !== 'active' }">
              <div role="rowheader" class="identity-cell">
                <span class="avatar" aria-hidden="true">{{ Array.from(row.display_name)[0] ?? '?' }}</span>
                <div class="identity-text">
                  <button type="button" class="person-name" :aria-label="'查看账号详情：' + row.display_name" @click="openUser(row, 'detail')">{{ row.display_name }}</button>
                  <span class="username">{{ row.username }}</span>
                </div>
              </div>
              <div role="cell" class="organization-cell">
                <template v-if="row.organization">
                  <span class="company-name">{{ row.organization.company_name }}</span>
                  <strong>{{ row.organization.department_name }}</strong>
                  <span v-if="!row.organization.enabled" class="org-state">归属已停用</span>
                </template>
                <SiBadge v-else tone="warn">待分配</SiBadge>
              </div>
              <div role="cell" class="role-column row-roles">
                <span class="compact-role-label">角色：</span>
                <SiBadge v-if="row.role_ids.length" class="role-badge">{{ prominentRole(row.role_ids) }}</SiBadge>
                <SiBadge v-if="row.role_ids.length > 1" :aria-label="'另有 ' + (row.role_ids.length - 1) + ' 个角色'">+{{ row.role_ids.length - 1 }}</SiBadge>
                <span v-if="!row.role_ids.length" class="username">无</span>
              </div>
              <div role="cell" class="presence-column">
                <div v-if="row.is_online" class="presence-online">
                  <span class="presence-dot is-online" aria-hidden="true" />
                  <span class="presence-text">在线</span>
                  <span class="client-tags">
                    <SiBadge v-for="b in clientBadges(row)" :key="b.key" :tone="b.kind === 'windows' ? 'brand' : 'neutral'" plain>{{ b.label }}</SiBadge>
                  </span>
                </div>
                <div v-else class="presence-offline">
                  <span class="presence-dot" aria-hidden="true" />
                  <span class="login-time">{{ relativeActive(row.last_active_at) }}</span>
                </div>
              </div>
              <div role="cell" class="login-column">
                <span class="login-time">{{ row.last_login_at ? formatDateTimeMinute(row.last_login_at) : '未记录' }}</span>
              </div>
              <div role="cell" class="status-cell">
                <div class="status-stack">
                  <SiBadge :tone="row.status === 'active' ? 'ok' : 'neutral'" dot>{{ userStatusLabel(row.status) }}</SiBadge>
                  <SiBadge v-if="row.active_recovery?.status === 'pending_approval'" tone="warn">恢复待审批</SiBadge>
                  <SiBadge v-else-if="row.active_recovery?.status === 'ready'" tone="brand">待本人恢复</SiBadge>
                </div>
              </div>
              <div role="cell" class="actions-column row-actions">
                <el-button v-if="row.organization" link type="primary" @click="openUser(row, 'edit')">编辑账号</el-button>
                <el-button v-else link type="primary" :disabled="!canAssign" @click="openUser(row, 'assign')">分配归属</el-button>
                <RowMore>
                  <el-dropdown-item v-if="!row.organization" @click="openUser(row, 'edit')">编辑账号</el-dropdown-item>
                  <el-dropdown-item v-if="!isSelf(row)" @click="openRecovery(row)">账号恢复</el-dropdown-item>
                  <el-dropdown-item v-if="row.online" @click="forceLogout(row)">强制下线</el-dropdown-item>
                  <el-dropdown-item v-if="!isSelf(row)" divided :class="{ 'danger-item': row.status === 'active' }" @click="toggleStatus(row)">{{ row.status === 'active' ? '停用账号' : '启用账号' }}</el-dropdown-item>
                </RowMore>
              </div>
            </div>
          </div>
        </template>
      </el-tab-pane>
      <el-tab-pane label="公司与部门" name="directory">
        <div v-if="!loaded" class="skel si-wait" aria-busy="true" aria-label="正在读取名录"><i v-for="n in 3" :key="n" /></div>
        <AccountDirectory v-else :companies="companies" :refresh="load" v-show="!error" @filter="viewMembers" />
      </el-tab-pane>
    </el-tabs>
    </div>

    <el-drawer v-model="drawerOpen" :title="drawerTitle" size="min(560px, 100vw)" append-to-body destroy-on-close
      class="account-drawer" :close-on-click-modal="false" :show-close="!submitting" :close-on-press-escape="!submitting" @closed="onDrawerClosed">
      <template v-if="drawer === 'detail' && editing">
        <div class="drawer-content">
          <section class="drawer-section">
            <h3>基本信息</h3>
            <dl class="values">
              <div><dt>显示名</dt><dd>{{ editing.display_name }}</dd></div>
              <div><dt>用户名</dt><dd>{{ editing.username }}</dd></div>
              <div><dt>账号状态</dt><dd><SiBadge :tone="editing.status === 'active' ? 'ok' : 'neutral'" dot>{{ userStatusLabel(editing.status) }}</SiBadge></dd></div>
            </dl>
          </section>
          <section class="drawer-section">
            <h3>组织归属</h3>
            <p v-if="!editingOrg" class="drawer-hint">待分配，不影响账号登录或已有权限。</p>
            <dl v-else class="values">
              <div><dt>所属公司</dt><dd>{{ editingOrg.company_name }}</dd></div>
              <div><dt>所属部门</dt><dd>{{ editingOrg.department_name }}</dd></div>
            </dl>
            <p v-if="editingOrg && !editingOrg.enabled" class="org-note">归属已停用，不等于账号已停用。</p>
          </section>
          <section class="drawer-section">
            <h3>角色权限</h3>
            <div class="detail-roles">
              <SiBadge v-for="id in editing.role_ids" :key="id" class="role-badge">{{ roleName(id) }}</SiBadge>
              <span v-if="!editing.role_ids.length">无</span>
            </div>
          </section>
        </div>
      </template>

      <el-form v-else ref="formRef" :model="form" :rules="rules" :disabled="submitting" label-position="top"
        class="drawer-content" @submit.prevent="submit" scroll-to-error>
        <section v-if="drawer !== 'assign'" class="drawer-section">
          <h3>基本信息</h3>
          <div class="form-columns">
            <el-form-item label="显示名" prop="display_name">
              <el-input v-model="form.display_name" maxlength="50" autocomplete="off" @input="formRef?.clearValidate('display_name')" />
            </el-form-item>
            <el-form-item :label="drawer === 'edit' ? '用户名（只读）' : '用户名'" prop="username" :required="drawer === 'create'">
              <el-input v-model="form.username" :readonly="drawer === 'edit'" maxlength="50" autocomplete="off" @input="formRef?.clearValidate('username')" />
            </el-form-item>
          </div>
          <template v-if="drawer === 'create'">
            <el-form-item label="初始密码" prop="password">
              <el-input v-model="form.password" type="password" show-password autocomplete="new-password" placeholder="至少 8 位，含字母和数字" @input="formRef?.clearValidate('password')" />
            </el-form-item>
            <p class="drawer-hint">首次登录时须先修改密码。</p>
          </template>
        </section>
        <p v-else-if="editing" class="account-reference">用户名：{{ editing.username }}</p>

        <section class="drawer-section">
          <h3>组织归属</h3>
          <div class="form-columns">
            <el-form-item label="所属公司" prop="company" :required="requiresOrg">
              <el-select v-model="form.company" filterable :clearable="drawer === 'edit' && !editingOrg" value-on-clear=""
                placeholder="选择公司" @change="companyChanged">
                <el-option v-for="c in companies" :key="c.id" :label="c.name + (c.enabled ? '' : '（已停用）')" :value="c.id" :disabled="!c.enabled" />
              </el-select>
            </el-form-item>
            <el-form-item label="所属部门" prop="department" :required="requiresOrg">
              <el-select v-model="form.department" filterable :disabled="!chosenCompany?.enabled"
                :placeholder="!chosenCompany ? '请先选择公司' : '搜索或选择部门'" @change="organizationChanged">
                <el-option v-for="d in chosenCompany?.departments" :key="d.id" :label="d.name + (d.enabled ? '' : '（已停用）')" :value="d.id" :disabled="!d.enabled" />
              </el-select>
            </el-form-item>
          </div>
          <p v-if="editing && changedOrg && chosenCompany && chosenDepartment" class="org-note" aria-live="polite">
            {{ assignmentLabel(editing) }} → {{ chosenCompany.name }} / {{ chosenDepartment.name }}。仅变更组织归属，不会自动改角色。
          </p>
          <p v-if="chosenCompany?.enabled && !chosenCompany.departments.some(d => d.enabled)" class="org-note">该公司没有可分配的部门。请到「公司与部门」添加或启用部门。</p>
          <p v-else-if="prefilled" class="drawer-hint">已按当前筛选预填，可以修改。</p>
          <p v-else-if="editingOrg && !editingOrg.enabled && !changedOrg" class="org-note">当前归属已停用，原归属可保留。如需重新分配，请选择启用的公司和部门。</p>
          <p v-else-if="drawer === 'edit' && !editingOrg && !changedOrg" class="drawer-hint">待分配。只修改其他资料时，可以暂不填写归属。</p>
          <p v-else-if="drawer === 'assign' && !chosenDepartment" class="drawer-hint">只补录归属，角色与权限保持不变。</p>
        </section>

        <section v-if="drawer !== 'assign'" class="drawer-section">
          <h3>角色权限</h3>
          <el-form-item label="角色" prop="role_ids">
            <el-checkbox-group v-model="form.role_ids" class="role-options" :disabled="editing !== null && isSelf(editing)">
              <el-checkbox v-for="r in roles" :key="r.id" :value="r.id">{{ r.name }}</el-checkbox>
            </el-checkbox-group>
          </el-form-item>
          <p class="drawer-hint">可选多个角色，权限取并集。在「设置 → 角色」中查看各角色的权限。<span v-if="editing && isSelf(editing)">不能修改自己的角色。</span></p>
        </section>

        <SiNotice v-if="formError" type="error" :title="formError">
          <template v-if="conflict" #default>
            <p v-if="!error && freshRow">最新归属：{{ assignmentLabel(freshRow) }}</p>
            <p v-else-if="error">未能读取最新归属，请重新加载。</p>
            <p v-else>已找不到该账号，请关闭后检查列表。</p>
          </template>
          <template v-if="conflict" #actions>
            <el-button v-if="error" size="small" :loading="loading" @click="load">重新加载</el-button>
            <el-button v-else-if="freshRow" size="small" :disabled="submitting" @click="resumeAfterConflict">已核对，继续编辑</el-button>
          </template>
        </SiNotice>
      </el-form>

      <details v-if="editing && (drawer === 'edit' || drawer === 'detail')" class="login-details" :open="drawer === 'detail'">
        <summary>登录情况</summary>
        <dl class="values">
          <div><dt>最近登录</dt><dd>{{ editing.last_login_at ? formatDateTime(editing.last_login_at) : '未记录' }}</dd></div>
          <div><dt>登录 IP</dt><dd>{{ editing.last_login_ip || '未记录' }}</dd></div>
          <div><dt>在线会话</dt><dd>{{ editing.online }} 处</dd></div>
          <div><dt>最近活跃</dt><dd>{{ relativeActive(editing.last_active_at) }}</dd></div>
        </dl>
        <div class="active-clients">
          <h4>当前在线终端</h4>
          <p v-if="!editing.active_clients.length" class="drawer-hint">当前无近 2 分钟内的活跃终端。</p>
          <ul v-else class="client-list">
            <li v-for="c in editing.active_clients" :key="c.session_id" class="client-item">
              <div class="client-meta">
                <div class="client-head">
                  <SiBadge :tone="c.kind === 'windows' ? 'brand' : 'neutral'" plain>
                    {{ c.kind === 'windows' ? 'Windows 客户端' : 'Web 浏览器' }}
                  </SiBadge>
                  <strong v-if="c.device_name">{{ c.device_name }}</strong>
                  <span v-if="c.client_version" class="client-sub">v{{ c.client_version }}</span>
                </div>
                <span class="client-sub">IP：{{ c.ip || '未记录' }} · 心跳：{{ formatDateTime(c.last_heartbeat_at) }}</span>
              </div>
              <el-button link type="danger" size="small" :loading="kickingId === c.session_id" @click="kickClient(editing, c)">下线</el-button>
            </li>
          </ul>
        </div>
      </details>

      <template #footer>
        <div class="drawer-actions">
          <template v-if="drawer === 'detail' && editing">
            <el-button @click="drawerOpen = false">关闭</el-button>
            <el-button type="primary" @click="openUser(editing, 'edit')">编辑账号</el-button>
          </template>
          <template v-else>
            <el-button :disabled="submitting" @click="drawerOpen = false">取消</el-button>
            <el-button type="primary" :loading="submitting" :disabled="conflict" @click="submit">
              {{ drawer === 'create' ? '创建账号' : drawer === 'assign' ? '保存归属' : '保存更改' }}
            </el-button>
          </template>
        </div>
      </template>
    </el-drawer>

    <el-dialog :model-value="recoveryTarget !== null" title="账号恢复" width="min(520px, 96vw)" :close-on-click-modal="false" @close="recoveryTarget = null">
      <div v-if="recoveryTarget" class="recovery-dialog">
        <dl class="values">
          <div><dt>目标账号</dt><dd>{{ recoveryTarget.username }}（{{ recoveryTarget.display_name }}）</dd></div>
          <div>
            <dt>本人核验渠道</dt>
            <dd>
              <SiBadge :tone="recoveryTarget.has_recovery_codes ? 'ok' : 'warn'" dot>
                {{ recoveryTarget.has_recovery_codes ? '已配置本人离线恢复码' : '未配置本人离线恢复码' }}
              </SiBadge>
            </dd>
          </div>
        </dl>

        <template v-if="activeRecovery?.status === 'pending_approval'">
          <SiNotice
            type="warning"
            :closable="false"
            :title="isRecoveryInitiator ? '你发起了本次恢复申请，禁止同人自批' : '该账号有一笔待审批的恢复申请'"
          >
            <p class="recovery-note">
              {{ isRecoveryInitiator
                ? '请通知另一名账号管理员完成审批。审批通过后，由本人在 15 分钟内凭离线恢复码重设密码。'
                : '批准后将再次吊销该账号全部会话与设备，并开启 15 分钟短时窗口供本人凭离线恢复码设密。管理员无法代设密码或读取其历史原件。' }}
            </p>
            <p class="recovery-meta">有效期至：{{ formatDateTime(activeRecovery.expires_at) }}</p>
          </SiNotice>
        </template>

        <template v-else-if="activeRecovery?.status === 'ready'">
          <SiNotice type="info" :closable="false" title="审批已通过，等待本人完成恢复">
            <p class="recovery-note">请通知本人在截止时间前前往登录页点击「使用本人恢复码找回」，凭离线恢复码亲自设置新密码。</p>
            <p class="recovery-meta">截止时间：{{ formatDateTime(activeRecovery.expires_at) }}</p>
          </SiNotice>
        </template>

        <template v-else-if="recoveryTarget.has_recovery_codes">
          <SiNotice type="info" :closable="false" title="受控双人审批恢复">
            <p class="recovery-note">系统禁止管理员代设登录密码。发起后将立即退出该账号全部在线设备，并须由另一名账号管理员审批，再由本人凭离线恢复码重设密码。</p>
          </SiNotice>
          <el-form label-position="top" @submit.prevent="submitInitiateRecovery">
            <el-form-item label="申请事由（可选，不含敏感信息）">
              <el-input v-model="recoveryReason" maxlength="200" placeholder="例如：本人申请忘记密码恢复" />
            </el-form-item>
          </el-form>
        </template>

        <template v-else>
          <SiNotice type="warning" :closable="false" title="无本人独立核验渠道，仅允许冻结账号">
            <p class="recovery-note">该账号尚未设置本人离线应急恢复码。为防止单方接管历史原件，系统拒绝签发临时密码；确认后将冻结该账号并退出全部登录设备，请转线下核验与企业政策审批。</p>
          </SiNotice>
        </template>

        <SiNotice v-if="recoveryError" type="error" :closable="false" :title="recoveryError" />
      </div>
      <template #footer>
        <el-button :disabled="recoverySubmitting" @click="recoveryTarget = null">关闭</el-button>
        <template v-if="activeRecovery?.status === 'pending_approval'">
          <el-button :loading="recoverySubmitting" @click="submitRejectRecovery">
            {{ isRecoveryInitiator ? '撤销申请' : '拒绝申请' }}
          </el-button>
          <el-button v-if="!isRecoveryInitiator" type="primary" :loading="recoverySubmitting" @click="submitApproveRecovery">
            批准恢复
          </el-button>
        </template>
        <template v-else-if="activeRecovery?.status === 'ready'">
          <el-button type="danger" plain :loading="recoverySubmitting" @click="submitRejectRecovery">撤销恢复</el-button>
        </template>
        <template v-else-if="recoveryTarget?.has_recovery_codes">
          <el-button type="primary" :loading="recoverySubmitting" @click="submitInitiateRecovery">发起账号恢复</el-button>
        </template>
        <template v-else>
          <el-button type="danger" :loading="recoverySubmitting" @click="submitInitiateRecovery">冻结并退出全部设备</el-button>
        </template>
      </template>
    </el-dialog>
  </div>
</template>


<style scoped>
/* 全站桌面最小宽仍为 1280；仅账号设置按其可用宽度重排。 */
:global(body:has(.users-page)) { min-width: 0; }
.users-page {
  container: accounts / inline-size;
  --columns: minmax(0, 1.1fr) minmax(0, 1.2fr) minmax(0, .75fr) minmax(116px, .95fr) minmax(106px, .8fr) max-content minmax(112px, max-content);
  min-width: 0;
}
.account-toolbar { display: grid; }
.account-toolbar > * { grid-area: 1 / 1; }
.account-create { justify-self: end; align-self: start; z-index: 1; }
.new-account .account-tabs :deep(.el-tabs__nav-wrap) { margin-inline-end: 124px; }
.account-tabs { min-width: 0; }
.account-tabs :deep(.el-tabs__item) { font: var(--si-font-label); }
.account-tabs :deep(.el-tabs__item.is-active) { color: var(--si-blue-ink); font-weight: 600; }
.account-tabs :deep(.el-tabs__content) { overflow: visible; }
.account-tabs :deep(.el-tabs__header) { margin-bottom: 20px; }
.load-error, .setup-note { margin: 0 0 16px; }
.filters { display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(0, 2fr) auto; gap: 8px; align-items: start; margin-bottom: 8px; }
.presence-bar { display: inline-flex; flex-wrap: wrap; gap: 4px; padding: 3px; margin-bottom: 4px; border-radius: var(--si-radius-control); background: var(--si-surface-2); border: 1px solid var(--si-hair-faint); }
.presence-bar button { padding: 4px 10px; border: 0; border-radius: var(--si-radius-sm); background: transparent; color: var(--si-ink-2); font: var(--si-font-meta); cursor: pointer; transition: background-color var(--si-d1) var(--si-ease-out), color var(--si-d1) var(--si-ease-out); }
.presence-bar button:hover { color: var(--si-ink-1); }
.presence-bar button.active { background: var(--si-surface-1); color: var(--si-ink-1); font-weight: 600; box-shadow: var(--si-shadow-1); }
.presence-column { min-width: 0; }
.presence-online, .presence-offline { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.presence-dot { flex: none; width: 7px; height: 7px; border-radius: 50%; background: var(--si-ink-4); }
.presence-dot.is-online { background: var(--si-ok); }
.presence-text { color: var(--si-ink-1); font: var(--si-font-meta); font-weight: 600; }
.client-tags { display: inline-flex; flex-wrap: wrap; gap: 4px; }
.active-clients { margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--si-hair-faint); }
.active-clients h4 { margin: 0 0 8px; font: var(--si-font-h4); color: var(--si-ink-1); }
.client-list { margin: 0; padding: 0; list-style: none; display: grid; gap: 8px; }
.client-item { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 8px 10px; border-radius: var(--si-radius-control); background: var(--si-card-2); border: 1px solid var(--si-hair-faint); }
.client-meta { display: grid; gap: 3px; min-width: 0; }
.client-head { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; font: var(--si-font-body); color: var(--si-ink-1); }
.client-sub { color: var(--si-ink-3); font: var(--si-font-meta); font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.organization-filters { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; min-width: 0; }
.filters :deep(.el-select) { width: 100%; min-width: 0; }
.pending-toggle.is-selected { border-color: var(--si-brand-line); color: var(--si-blue-ink); background: var(--si-zone-l); }
.filter-count { display: inline-grid; place-items: center; min-width: 24px; min-height: 20px; padding: 0 5px; margin-left: 6px; border-radius: var(--si-radius-badge); background: var(--si-warn-soft); color: var(--si-warn-ink); font: var(--si-font-badge); font-variant-numeric: tabular-nums; }
.list-meta { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; column-gap: 12px; min-height: 40px; color: var(--si-ink-3); font: var(--si-font-meta); }
.list-meta > span { overflow-wrap: anywhere; }
.user-list, .no-match { background: var(--si-surface-1); border: 1px solid var(--si-hair); border-radius: var(--si-radius-card); box-shadow: var(--si-shadow-1); }
.no-match { padding: 12px 16px 20px; text-align: center; }
.row-head, .urow { display: grid; grid-template-columns: var(--columns); align-items: center; gap: 12px; box-sizing: border-box; padding: 12px 16px; }
.row-head { padding-block: 8px; background: var(--si-card-2); border-radius: var(--si-radius-card) var(--si-radius-card) 0 0; color: var(--si-ink-2); font: var(--si-font-label-sm); }
.urow { min-height: 64px; border-top: 1px solid var(--si-hair-faint); }
.urow:last-child { border-radius: 0 0 var(--si-radius-card) var(--si-radius-card); }
.urow:hover { background: var(--si-card-2); }
.urow:focus-within { background-color: var(--si-hover-bg); }
.identity-cell, .organization-cell, .row-roles, .login-column { min-width: 0; overflow-wrap: anywhere; }
.identity-cell { display: flex; gap: 8px; align-items: center; }
.identity-text { min-width: 0; }
.avatar { display: grid; flex: none; place-items: center; width: 32px; height: 32px; border-radius: 50%; background: var(--si-zone-l); color: var(--si-blue-ink); font: var(--si-font-h4); }
.off .avatar { background: var(--si-hover-bg); color: var(--si-ink-3); }
.person-name { max-width: 100%; padding: 0; border: 0; border-radius: 4px; background: transparent; color: var(--si-ink-1); text-align: left; font: var(--si-font-h4); overflow-wrap: anywhere; cursor: pointer; }
.person-name:hover { color: var(--si-blue-ink); text-decoration: underline; }
.person-name:focus-visible, .login-details summary:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 3px; }
.username, .company-name, .org-state, .login-time { display: block; color: var(--si-ink-3); font: var(--si-font-meta); }
.organization-cell strong { display: block; color: var(--si-ink-1); font: var(--si-font-h4); }
.org-state { color: var(--si-warn-ink); }
.row-roles, .detail-roles { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; }
.role-badge { box-sizing: border-box; max-width: 100%; height: auto; min-height: 22px; padding-block: 2px; white-space: normal; overflow-wrap: anywhere; }
.compact-role-label { display: none; color: var(--si-ink-3); font: var(--si-font-meta); }
.login-time { font-variant-numeric: tabular-nums; }
.actions-column { justify-self: end; }
.row-actions { display: flex; align-items: center; justify-content: flex-end; flex-wrap: wrap; column-gap: 8px; }
.row-actions :deep(.el-button + .el-button) { margin-left: 0; }
.skel { display: grid; gap: 4px; }
.skel i { height: 64px; border-radius: var(--si-radius-card); background: var(--si-hover-bg); }
.drawer-content { display: grid; gap: 16px; min-width: 0; }
.drawer-section { min-width: 0; padding-bottom: 16px; border-bottom: 1px solid var(--si-hair); }
.drawer-section h3 { margin: 0 0 12px; font: var(--si-font-h3); color: var(--si-ink-1); }
.account-drawer :deep(.el-drawer__title) { font: var(--si-font-h2); overflow-wrap: anywhere; min-width: 0; }
.form-columns { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 16px; }
.form-columns :deep(.el-select) { width: 100%; }
.drawer-content :deep(.el-form-item) { margin-bottom: 16px; }
.drawer-content :deep(.el-form-item__label) { margin-bottom: 4px; }
.drawer-content :deep(.el-form-item__error) { position: static; }
.account-reference, .drawer-hint { overflow-wrap: anywhere; margin: 0; color: var(--si-ink-3); font: var(--si-font-meta); }
.org-note { padding: 8px 12px; margin: 0; border-radius: var(--si-radius-control); background: var(--si-zone-l); overflow-wrap: anywhere; color: var(--si-ink-2); font: var(--si-font-body); }
.org-note + .org-note { margin-top: 8px; }
.role-options { display: flex; flex-wrap: wrap; gap: 4px 16px; }
.role-options :deep(.el-checkbox) { height: auto; min-height: 28px; margin: 0; max-width: 100%; white-space: normal; overflow-wrap: anywhere; }
.login-details { margin-top: 12px; padding: 4px 0; }
.login-details summary { width: fit-content; padding: 4px; margin-left: -4px; cursor: pointer; font: var(--si-font-h3); }
.login-details .values { margin-top: 8px; }
.values { margin: 0; display: grid; gap: 8px; color: var(--si-ink-2); font: var(--si-font-body); }
.values div { display: grid; grid-template-columns: minmax(68px, .4fr) minmax(0, 1fr); gap: 8px; }
.values dt { color: var(--si-ink-3); }
.values dd { min-width: 0; margin: 0; overflow-wrap: anywhere; }
.values + .org-note { margin-top: 8px; }
.drawer-actions { display: flex; gap: 8px; justify-content: flex-end; }
.drawer-actions :deep(.el-button + .el-button) { margin-left: 0; }
.status-stack { display: flex; flex-wrap: wrap; gap: 4px; align-items: center; }
.recovery-dialog { display: grid; gap: 14px; }
.recovery-note { margin: 0; color: var(--si-ink-2); font: var(--si-font-body); }
.recovery-meta { margin: 6px 0 0; color: var(--si-ink-3); font: var(--si-font-meta); font-variant-numeric: tabular-nums; }
@container accounts (max-width: 960px) {
  .row-head, .urow { grid-template-columns: minmax(0, 1.15fr) minmax(0, 1.25fr) minmax(0, .8fr) minmax(110px, .9fr) max-content minmax(108px, max-content); }
  .login-column { display: none; }
}
@container accounts (max-width: 720px) {
  .row-head, .urow { grid-template-columns: minmax(0, 1.15fr) minmax(0, 1.35fr) minmax(0, .8fr) max-content minmax(108px, max-content); }
  .presence-column { display: none; }
}
@container accounts (max-width: 580px) {
  .row-head { position: absolute; width: 1px; height: 1px; clip-path: inset(50%); overflow: hidden; padding: 0; white-space: nowrap; }
  .urow { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) auto; gap: 8px; }
  .row-head + .urow { border-top: 0; border-radius: var(--si-radius-card) var(--si-radius-card) 0 0; }
  .user-list > .urow:last-child { border-radius: 0 0 var(--si-radius-card) var(--si-radius-card); }
  .urow .row-roles { grid-area: 2 / 1 / 3 / 3; }
  .urow .status-cell { grid-area: 1 / 3 / 2 / 4; justify-self: end; }
  .urow .actions-column { grid-area: 2 / 3 / 3 / 4; }
  .compact-role-label { display: inline; }
  .filters { grid-template-columns: minmax(0, 1fr) auto; }
  .filters > :deep(.el-input) { grid-column: 1 / -1; }
}
@container accounts (max-width: 390px) {
  .urow { grid-template-columns: minmax(0, 1fr) auto; padding-inline: 12px; }
  .urow .organization-cell { grid-area: 2 / 1 / 3 / -1; }
  .urow .row-roles { grid-area: 3 / 1 / 4 / 2; }
  .urow .status-cell { grid-area: 1 / 2 / 2 / 3; }
  .urow .actions-column { grid-area: 3 / 2 / 4 / 3; }
}
@media (max-width: 440px) {
  .form-columns { grid-template-columns: minmax(0, 1fr); }
}
</style>
