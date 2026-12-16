<script setup lang="ts">
import SiNotice from '@/components/ui/SiNotice.vue'
// 设置 · 角色（V31-U5F 7.1；澄明二版 6.22）：权限点由系统固定；主图是功能 × 角色的勾选网格，改动过的格子高亮，页面底部固定“n 处改动 · 保存 / 放弃”。
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { Check, Plus } from '@lucide/vue'
import { adminRolesApi, type PermissionDef, type RoleRow } from '@/api/admin'
import { ApiError } from '@/api/http'
import type { Perm } from '@/utils/permissions'
import RowMore from '@/components/RowMore.vue'

const roles = ref<RoleRow[]>([])
const perms = ref<PermissionDef[]>([])
const loaded = ref(false)
const loading = ref(false)
const error = ref('')
/** 可见角色筛选（空数组表示全部显示） */
const selectedRoleIds = ref<number[]>([])
/** 草稿：角色 id → 勾选的权限点；与服务端不同的格子高亮 */
const draft = reactive<Record<number, Perm[]>>({})
const saving = ref(false)
const receipt = ref('')
const uncertain = reactive(new Map<number, Perm[]>())
const samePermissions = (a: Perm[], b: Perm[]) => a.length === b.length && a.every(p => b.includes(p))
function acknowledge(row: RoleRow) {
  roles.value = roles.value.map(r => r.id === row.id ? row : r)
  draft[row.id] = [...row.permissions]
  uncertain.delete(row.id)
}

const GROUP_COLOR: Record<string, string> = { 使用: 'var(--si-m-review)', 内容维护: 'var(--si-m-trans)', 脱敏维护: 'var(--si-ai)', 系统: 'var(--si-m-bid)' }
const groups = computed(() => {
  const out: { name: string; items: PermissionDef[] }[] = []
  for (const p of perms.value) {
    const g = out.find(x => x.name === p.group) ?? out[out.push({ name: p.group, items: [] }) - 1]
    g.items.push(p)
  }
  return out
})
const BUILTIN_NOTE: Record<string, string> = { user: '内置 · 新账号默认', biz_admin: '内置', sys_admin: '内置 · 至少保留一人' }
// “系统管理员”不能去掉“账号与角色”，否则没有人能再管账号
const locked = (r: RoleRow, code: Perm) => r.builtin === 'sys_admin' && code === 'sys.accounts'
const has = (r: RoleRow, code: Perm) => draft[r.id]?.includes(code) ?? false
const was = (r: RoleRow, code: Perm) => r.permissions.includes(code)
const changed = (r: RoleRow, code: Perm) => has(r, code) !== was(r, code)
const roleChanges = (r: RoleRow) => perms.value.filter(p => changed(r, p.code)).length
const changeCount = computed(() => roles.value.reduce((n, r) => n + roleChanges(r), 0))
const filtering = computed(() => selectedRoleIds.value.length > 0)
const visibleRoles = computed(() =>
  filtering.value ? roles.value.filter(r => selectedRoleIds.value.includes(r.id)) : roles.value,
)
const isRoleVisible = (id: number) => !filtering.value || selectedRoleIds.value.includes(id)

function toggleVisibleRole(id: number) {
  if (!filtering.value) {
    // 从“全部显示”切为仅隐藏该角色（若总角色<=1则保持全部）
    if (roles.value.length <= 1) return
    selectedRoleIds.value = roles.value.map(r => r.id).filter(rid => rid !== id)
    return
  }
  if (selectedRoleIds.value.includes(id)) {
    if (selectedRoleIds.value.length <= 1) return
    selectedRoleIds.value = selectedRoleIds.value.filter(rid => rid !== id)
  } else {
    const next = [...selectedRoleIds.value, id]
    selectedRoleIds.value = next.length >= roles.value.length ? [] : next
  }
}

function showAllRoles() {
  selectedRoleIds.value = []
}

function toggle(r: RoleRow, code: Perm) {
  if (locked(r, code) || saving.value || open.value) return
  const list = draft[r.id] ?? (draft[r.id] = [])
  const at = list.indexOf(code)
  if (at >= 0) list.splice(at, 1); else list.push(code)
}
function resetDraft() {
  for (const r of roles.value) draft[r.id] = [...r.permissions]
  if (!uncertain.size) receipt.value = ''
}

function beforeUnload(event: BeforeUnloadEvent) {
  if (!saving.value && !changeCount.value && !uncertain.size) return
  event.preventDefault()
  event.returnValue = ''
}
onMounted(() => window.addEventListener('beforeunload', beforeUnload))
onBeforeUnmount(() => window.removeEventListener('beforeunload', beforeUnload))

onBeforeRouteLeave(async () => {
  if (saving.value) { ElMessage.warning('正在保存角色，请稍候'); return false }
  if (!changeCount.value && !uncertain.size) return true
  try {
    await ElMessageBox.confirm('角色权限还有未保存或未确认的改动。离开会放弃本页草稿，已生效的更改不会撤回。', '离开角色设置？', {
      type: 'warning', confirmButtonText: '放弃草稿并离开', cancelButtonText: '继续编辑', distinguishCancelAndClose: true,
    })
    return true
  } catch { return false }
})

function canManageRoles() {
  if (saving.value) return false
  if (changeCount.value || uncertain.size) {
    ElMessage.warning('请先保存、核对或放弃权限改动，再管理角色。')
    return false
  }
  return true
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const res = await adminRolesApi.list()
    roles.value = res.items
    perms.value = res.permissions
    const validIds = new Set(res.items.map(r => r.id))
    selectedRoleIds.value = selectedRoleIds.value.filter(id => validIds.has(id))
    if (selectedRoleIds.value.length >= res.items.length) selectedRoleIds.value = []
    resetDraft()
  } catch (e) {
    error.value = e instanceof ApiError ? `加载失败：${e.message}` : '加载失败，请刷新页面'
  } finally {
    loading.value = false
    loaded.value = true
  }
}
onMounted(load)

async function saveAll() {
  if (saving.value) return
  saving.value = true
  receipt.value = ''
  const saved: string[] = []
  const failed: string[] = []
  try {
    // 请求可能已写入但响应未到。再次提交前先回读，确认过的角色不重复发送。
    const previous = new Set(uncertain.keys())
    async function reconcile(ids: Set<number>) {
      const readback = await adminRolesApi.list().catch(() => null)
      if (!readback) return
      for (const id of ids) {
        const current = readback.items.find(r => r.id === id)
        const old = roles.value.find(r => r.id === id)
        const expected = uncertain.get(id)
        if (!old || !expected) continue
        if (!current) continue
        const desired = [...(draft[id] ?? old.permissions)]
        const edits = perms.value.map(p => p.code).filter(p => desired.includes(p) !== old.permissions.includes(p))
        const applied = samePermissions(current.permissions, expected)
        acknowledge(current)
        draft[id] = [...new Set([...current.permissions.filter(p => !edits.includes(p)), ...edits.filter(p => desired.includes(p) || locked(current, p))])]
        if (applied) saved.push(current.name)
      }
    }
    if (previous.size) await reconcile(previous)
    const unknown = new Set<number>()
    for (const r of roles.value) {
      if (previous.has(r.id) && (uncertain.has(r.id) || !roleChanges(r))) continue
      if (!roleChanges(r) || uncertain.has(r.id)) continue
      const desired = perms.value.map(p => p.code).filter(c => has(r, c))
      try {
        const updated = await adminRolesApi.update(r.id, { name: r.name, permissions: desired })
        if (updated?.id !== r.id || !Array.isArray(updated.permissions) || !samePermissions(updated.permissions, desired)) throw new Error('保存响应待核对')
        acknowledge(updated)
        saved.push(r.name)
      } catch (e) {
        if (e instanceof ApiError && e.status >= 400 && e.status < 500 && e.status !== 408) failed.push(r.name)
        else { uncertain.set(r.id, desired); unknown.add(r.id) }
      }
    }
    if (unknown.size) await reconcile(unknown)
    const pending = roles.value.filter(r => uncertain.has(r.id)).map(r => r.name)
    const remaining = roles.value.filter(r => roleChanges(r) && !uncertain.has(r.id) && !failed.includes(r.name)).map(r => r.name)
    receipt.value = [
      saved.length ? `已生效：${saved.join('、')}` : '',
      failed.length || remaining.length ? `未保存：${[...failed, ...remaining].join('、')}` : '',
      pending.length ? `待确认：${pending.join('、')}（重试先读回，不重复提交已生效项）` : '',
    ].filter(Boolean).join('；')
  } finally {
    saving.value = false
  }
}

// ---- 新建 / 复制 / 重命名 ----
const editing = ref<RoleRow | null>(null)
const copyFrom = ref<RoleRow | null>(null)
const open = ref(false)
const name = ref('')
function openCreate() { if (!canManageRoles()) return; editing.value = null; copyFrom.value = null; name.value = ''; open.value = true }
function openCopy(row: RoleRow) {
  if (!canManageRoles()) return
  editing.value = null
  copyFrom.value = row
  name.value = `${row.name}（副本）`.slice(0, 30)
  open.value = true
}
function openRename(row: RoleRow) { if (!canManageRoles()) return; editing.value = row; copyFrom.value = null; name.value = row.name; open.value = true }
async function saveName() {
  if (!canManageRoles()) return
  const value = name.value.trim()
  if (!value) { ElMessage.error('请输入角色名称'); return }
  saving.value = true
  try {
    if (editing.value) {
      await adminRolesApi.update(editing.value.id, { name: value, permissions: editing.value.permissions })
    } else {
      const seedPerms = copyFrom.value ? [...(draft[copyFrom.value.id] ?? copyFrom.value.permissions)] : []
      const created = await adminRolesApi.create({ name: value, permissions: seedPerms })
      if (filtering.value && created?.id != null) {
        selectedRoleIds.value = [...selectedRoleIds.value, created.id]
      }
    }
    ElMessage.success(editing.value ? '已重命名' : copyFrom.value ? '已复制角色，可继续微调权限' : '角色已创建，请在表格里勾选它的功能')
    open.value = false
    await load()
  } catch (e) {
    ElMessage.error(e instanceof ApiError ? e.message : '保存失败，请稍后重试')
  } finally {
    saving.value = false
  }
}

async function remove(row: RoleRow) {
  if (!canManageRoles()) return
  try {
    await ElMessageBox.confirm(`删除角色「${row.name}」？`, '删除角色', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' })
  } catch { return }
  if (!canManageRoles()) return
  saving.value = true
  try {
    await adminRolesApi.delete(row.id)
    ElMessage.success('已删除')
    await load()
  } catch (e) {
    ElMessage.error(e instanceof ApiError ? e.message : '删除失败，请稍后重试')
  } finally { saving.value = false }
}
</script>

<template>
  <div class="settings-page roles-page">
    <div class="head-row">
      <div><h2>角色</h2><p class="aux">勾选每个角色能用的功能。改动过的格子高亮，保存后生效。任何角色都不能查看他人的审核与会话内容。</p></div>
      <el-button type="primary" @click="openCreate"><template #icon><Plus :size="16" :stroke-width="1.75" /></template>新建角色</el-button>
    </div>
    <SiNotice v-if="error" type="error" :closable="false" :title="error" class="gap" />
    <div v-if="!loaded" class="skel si-wait" aria-busy="true" />
    <div v-else v-loading="loading" class="card mx-wrap">
      <div class="filter-bar" role="group" aria-label="筛选对比角色">
        <span class="filter-label">显示角色（{{ visibleRoles.length }}/{{ roles.length }}）：</span>
        <button
          v-for="r in roles"
          :key="r.id"
          type="button"
          class="role-chip"
          :class="{ on: isRoleVisible(r.id) }"
          :aria-pressed="isRoleVisible(r.id)"
          @click="toggleVisibleRole(r.id)"
        >
          <span>{{ r.name }}</span>
          <span v-if="roleChanges(r)" class="chg-dot" :title="`${roleChanges(r)} 处未保存改动`" />
        </button>
        <el-button v-if="filtering" text size="small" class="show-all" @click="showAllRoles">全部显示</el-button>
      </div>
      <div class="mx-scroll" role="region" aria-label="功能与角色权限矩阵" tabindex="0">
        <table class="matrix">
          <thead>
            <tr>
              <th scope="col" class="sticky-col">功能</th>
              <th v-for="r in visibleRoles" :key="r.id" scope="col" class="role-col">
                <span class="rn">{{ r.name }}</span>
                <span class="rs num">{{ r.users }} 人<template v-if="r.builtin"> · {{ BUILTIN_NOTE[r.builtin] }}</template></span>
                <RowMore class="rm">
                  <el-dropdown-item @click="openCopy(r)">复制为新角色</el-dropdown-item>
                  <el-dropdown-item @click="openRename(r)">重命名</el-dropdown-item>
                  <el-dropdown-item v-if="!r.builtin" class="danger-item" @click="remove(r)">删除</el-dropdown-item>
                </RowMore>
              </th>
            </tr>
          </thead>
          <tbody v-for="g in groups" :key="g.name">
            <tr class="g" :style="{ '--mc': GROUP_COLOR[g.name] ?? 'var(--si-ink-3)' }">
              <td class="sticky-col g-title">{{ g.name }}</td>
              <td v-if="visibleRoles.length" :colspan="visibleRoles.length" class="g-fill" />
            </tr>
            <tr v-for="p in g.items" :key="p.code">
              <td class="sticky-col perm-col">{{ p.name }}</td>
              <td v-for="r in visibleRoles" :key="r.id" class="role-col" :class="{ chg: changed(r, p.code) }">
                <button type="button" role="checkbox" class="cb2" :class="{ on: has(r, p.code) }" :aria-checked="has(r, p.code)" :aria-label="`${r.name} · ${p.name}`" :disabled="locked(r, p.code) || saving" :title="locked(r, p.code) ? '必须保留，否则没有人能再管理账号' : undefined" @click="toggle(r, p.code)"><Check v-if="has(r, p.code)" :size="14" :stroke-width="3" /></button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
    <div v-if="receipt" role="status" class="aux">{{ receipt }}</div>
    <div v-if="changeCount || uncertain.size" class="savebar" role="status"><span>{{ changeCount }} 处改动</span><el-button class="drop" size="small" :disabled="saving" @click="resetDraft">放弃</el-button><el-button type="primary" size="small" :loading="saving" @click="saveAll">保存</el-button></div>

    <el-dialog v-model="open" :title="editing ? '重命名角色' : copyFrom ? '复制角色' : '新建角色'" width="480px" :close-on-click-modal="false">
      <el-form label-position="left" label-width="140px" @submit.prevent="saveName">
        <el-form-item label="名称"><el-input v-model="name" maxlength="30" show-word-limit /></el-form-item>
      </el-form>
      <template #footer><el-button @click="open = false">取消</el-button><el-button type="primary" :loading="saving" @click="saveName">保存</el-button></template>
    </el-dialog>
  </div>
</template>

<style scoped>
/* 窄窗由矩阵承接横向滚动，不扩大整个设置页。 */
:global(body:has(.roles-page)) { min-width: 0; overflow: hidden; }
.roles-page { display: flex; flex-direction: column; min-height: 0; height: 100%; }
.head-row { flex: none; display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 16px; }
.head-row h2 { margin: 0; font: var(--si-font-h3); color: var(--si-ink-1); }
.aux { margin: 4px 0 0; font: var(--si-font-meta); color: var(--si-ink-3); }
.card { background: var(--si-surface-1); border: 1px solid var(--si-hair); border-radius: var(--si-radius-card); box-shadow: var(--si-shadow-1); }
.mx-wrap { display: flex; flex-direction: column; min-height: 0; overflow: clip; }
.filter-bar { flex: none; display: flex; align-items: center; flex-wrap: wrap; gap: 8px; padding: 12px 18px; max-height: min(148px, 38dvh); overflow-y: auto; box-sizing: border-box; border-bottom: 1px solid var(--si-hair-faint); background: var(--si-surface-1); }
.filter-label { font: var(--si-font-meta); color: var(--si-ink-3); font-variant-numeric: tabular-nums; }
.role-chip { display: inline-flex; align-items: center; gap: 6px; padding: 4px 12px; border: 1px solid var(--si-hair); border-radius: 999px; background: var(--si-surface-1); color: var(--si-ink-3); font: var(--si-font-meta); cursor: pointer; transition: background var(--si-d2) var(--si-ease-out), border-color var(--si-d2) var(--si-ease-out), color var(--si-d2) var(--si-ease-out); }
.role-chip:hover { background: var(--si-hover-bg); color: var(--si-ink-1); }
.role-chip.on { border-color: var(--si-brand-2); background: var(--si-brand-soft); color: var(--si-ink-1); font-weight: 500; }
.role-chip:focus-visible { outline: 2px solid var(--si-ring); outline-offset: 1px; }
.chg-dot { width: 7px; height: 7px; border-radius: 999px; background: var(--si-warn); }
.show-all { margin-left: auto; }
.mx-scroll { min-height: 0; overflow: auto; scroll-padding-block-start: calc(72px * var(--si-fs)); }
.mx-scroll:focus-visible { outline: 2px solid var(--si-focus); outline-offset: -2px; }
.skel { height: 240px; border-radius: var(--si-radius-card); background: var(--si-hover-bg); }
.matrix { border-collapse: separate; border-spacing: 0; width: 100%; font: var(--si-font-body); }
.matrix th { position: sticky; inset-block-start: 0; z-index: 3; padding: 12px 8px; border-bottom: 1px solid var(--si-hair); text-align: center; font-weight: 500; vertical-align: top; background: var(--si-surface-1); }
.matrix th.sticky-col, .matrix td.sticky-col { position: sticky; left: 0; z-index: 2; padding-left: 18px; padding-right: 16px; text-align: left; min-width: 180px; width: 210px; border-right: 1px solid var(--si-hair-faint); }
.matrix th.sticky-col, .matrix td.perm-col { background: var(--si-surface-1); }
.matrix th.sticky-col { z-index: 4; }
.matrix th.role-col, .matrix td.role-col { min-width: 152px; }
.rn { display: block; padding: 0 22px; color: var(--si-ink-1); font: var(--si-font-label); font-weight: 600; white-space: nowrap; }
.rs { display: block; margin-top: 2px; color: var(--si-ink-3); font: var(--si-font-caption); white-space: nowrap; }
.rm { position: absolute; top: 8px; right: 2px; }
.matrix th:first-child { color: var(--si-ink-3); font: var(--si-font-meta); }
.matrix td { height: 44px; padding: 0 8px; border-top: 1px solid var(--si-hair-faint); text-align: center; color: var(--si-ink-2); }
.matrix tr.g td { height: 36px; background: var(--si-card-2); color: var(--si-ink-1); font-weight: 600; text-align: left; }
.matrix tr.g td.g-title { box-shadow: inset 3px 0 0 var(--mc); border-right: 0; }
.matrix tr.g td.g-fill { padding: 0; }
.matrix td.chg { background: var(--si-warn-soft); }
.cb2 { display: inline-grid; place-items: center; width: 20px; height: 20px; padding: 0; border: 1.5px solid var(--si-hair-strong); border-radius: 6px; background: var(--si-surface-1); color: var(--si-white); cursor: pointer; transition: background var(--si-d2) var(--si-ease-out); }
.cb2.on { background: var(--si-brand-2); border-color: var(--si-brand-2); }
.cb2:disabled { cursor: not-allowed; opacity: .65; }
.cb2:focus-visible { outline: 3px solid var(--si-ring); outline-offset: 2px; }
.savebar { flex: none; display: flex; align-items: center; gap: 12px; margin-top: 16px; padding: 10px 12px 10px 18px; border-radius: var(--si-radius-card); background: var(--si-island-bg); color: var(--si-island-ink); box-shadow: var(--si-shadow-2); font: var(--si-font-label); }
.savebar .drop { margin-left: auto; background: transparent; color: inherit; border-color: color-mix(in srgb, var(--si-white) 25%, transparent); }
</style>
