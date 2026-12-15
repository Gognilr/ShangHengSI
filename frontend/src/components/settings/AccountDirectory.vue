<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ChevronRight, Plus } from '@lucide/vue'
import { accountDirectoryApi as api, type AccountCompany, type DirectoryEntry } from '@/api/admin'
import { ApiError } from '@/api/http'
import { useAuthStore } from '@/stores/auth'
import RowMore from '@/components/RowMore.vue'
import SiBadge from '@/components/ui/SiBadge.vue'

type Kind = 'companies' | 'departments'
const props = defineProps<{ companies: AccountCompany[]; refresh: () => Promise<void> }>()
const emit = defineEmits<{ filter: [{ companyId: string; departmentId?: string }] }>()
const auth = useAuthStore()
const selected = ref('')
const current = computed(() => props.companies.find(c => c.id === selected.value) ?? props.companies[0])
const saving = ref(false)
const draft = ref<{ kind: Kind; entry?: DirectoryEntry; companyId?: string; name: string; error: string }>()
const nameInput = ref<{ focus: () => void }>()
let editorTrigger: HTMLElement | null = null
const draftLabel = computed(() => (draft.value?.entry ? '修改' : '新增') + (draft.value?.kind === 'companies' ? '公司' : '部门'))

async function startName(kind: Kind, entry?: DirectoryEntry) {
  editorTrigger = document.activeElement instanceof HTMLElement ? document.activeElement : null
  draft.value = { kind, entry, companyId: current.value?.id, name: entry?.name ?? '', error: '' }
  await nextTick()
  nameInput.value?.focus()
}

function closeName() {
  draft.value = undefined
  const trigger = editorTrigger
  editorTrigger = null
  void nextTick(() => {
    if (trigger?.isConnected) trigger.focus()
  })
}

async function saveName() {
  const edit = draft.value
  if (!edit || saving.value) return
  const name = edit.name.trim()
  if (!name || name.length > 128) { edit.error = '请输入 1 至 128 个字符'; return }
  if (edit.entry?.name === name) { closeName(); return }
  saving.value = true
  edit.error = ''
  try {
    if (edit.entry) {
      await api.edit(edit.kind, edit.entry.id, { name })
    } else if (edit.kind === 'companies') {
      selected.value = (await api.addCompany(name)).id
    } else if (edit.companyId) {
      await api.addDepartment(edit.companyId, name)
    }
    await props.refresh()
    if (edit.entry) await auth.refresh().catch(() => undefined)
    closeName()
    ElMessage.success('名录已保存')
  } catch (e) {
    edit.error = e instanceof ApiError ? e.message : '保存失败，请稍后重试'
  } finally {
    saving.value = false
  }
}

async function toggle(kind: Kind, entry: DirectoryEntry) {
  if (saving.value || draft.value) return
  if (entry.enabled) {
    const effect = kind === 'companies' ? '本公司及下属部门' : '本部门'
    const ok = await ElMessageBox.confirm('停用「' + entry.name + '」后，' + effect + '不能再接收新分配。已有账号仍可按原状态登录，归属和权限不变。',
      '确认停用', { confirmButtonText: '停用', cancelButtonText: '取消', type: 'warning' }).catch(() => false)
    if (!ok) return
  }
  saving.value = true
  try {
    await api.edit(kind, entry.id, { enabled: !entry.enabled })
    await props.refresh()
    ElMessage.success(entry.enabled ? '已停用，不影响已有成员的账号状态' : '已启用')
  } catch (e) {
    ElMessage.error(e instanceof ApiError ? e.message : '保存失败，请稍后重试')
  } finally {
    saving.value = false
  }
}

async function removeEntry(kind: Kind, entry: AccountCompany | DirectoryEntry) {
  if (saving.value || draft.value || entry.user_count > 0) return
  const isCompany = kind === 'companies'
  const deptCount = 'departments' in entry ? entry.departments.length : 0
  const message = isCompany && deptCount > 0
    ? '确定删除公司「' + entry.name + '」及其下 ' + deptCount + ' 个空部门吗？删除后无法恢复。'
    : '确定删除' + (isCompany ? '公司' : '部门') + '「' + entry.name + '」吗？删除后无法恢复。'
  const ok = await ElMessageBox.confirm(message, '确认删除', {
    confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning',
  }).catch(() => false)
  if (!ok) return
  const remaining = props.companies.filter(c => c.id !== entry.id)
  const index = props.companies.findIndex(c => c.id === entry.id)
  saving.value = true
  try {
    await api.remove(kind, entry.id)
    if (isCompany) selected.value = remaining[Math.min(index, remaining.length - 1)]?.id ?? ''
    await props.refresh()
    ElMessage.success(isCompany ? '公司已删除' : '部门已删除')
  } catch (e) {
    ElMessage.error(e instanceof ApiError ? e.message : '删除失败，请稍后重试')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div class="directory" :aria-busy="saving">
    <p class="lede">这里只维护人员归属，不改变角色、业务主体或 OA 设置。</p>
    <div class="columns">
      <section class="directory-panel companies" aria-labelledby="account-companies-title">
        <header class="heading">
          <h3 id="account-companies-title">公司</h3>
          <el-button size="small" :disabled="saving || !!draft" @click="startName('companies')">
            <template #icon><Plus :size="16" :stroke-width="1.75" /></template>新增公司
          </el-button>
        </header>
        <form v-if="draft?.kind === 'companies'" class="name-editor" @submit.prevent="saveName" @keydown.esc.stop="!saving && closeName()">
          <label for="org-company-name">{{ draftLabel }}名称</label>
          <el-input id="org-company-name" ref="nameInput" v-model="draft.name" :disabled="saving" maxlength="128" autocomplete="off" />
          <p v-if="draft.error" class="field-error" role="alert">{{ draft.error }}</p>
          <div class="form-actions">
            <el-button size="small" :disabled="saving" @click="closeName">取消</el-button>
            <el-button size="small" native-type="submit" type="primary" :loading="saving">保存</el-button>
          </div>
        </form>
        <p v-if="!companies.length && !draft" class="empty">请先新增公司，再维护该公司的部门。</p>
        <ul v-else class="company-list">
          <li v-for="c in companies" :key="c.id">
            <button type="button" class="company" :aria-pressed="current?.id === c.id" :disabled="saving || (!!draft && current?.id !== c.id)" @click="selected = c.id">
              <span class="company-name">{{ c.name }}</span>
              <span class="company-meta"><span>{{ c.user_count }} 人</span><span v-if="!c.enabled">已停用</span></span>
            </button>
          </li>
        </ul>
      </section>
      <section v-if="current" class="directory-panel departments" aria-labelledby="account-departments-title">
        <header class="heading">
          <div class="panel-context">
            <h3 id="account-departments-title">部门</h3>
            <span class="context-name">{{ current.name }}</span>
          </div>
          <el-button type="primary" size="small" :disabled="saving || !!draft || !current.enabled" @click="startName('departments')">
            <template #icon><Plus :size="16" :stroke-width="1.75" /></template>新增部门
          </el-button>
        </header>
        <div class="company-tools">
          <el-button v-if="current.user_count > 0" link type="primary" :disabled="saving || !!draft" @click="emit('filter', { companyId: current.id })">查看 {{ current.user_count }} 个账号</el-button>
          <span v-else class="empty-count">0 人</span>
          <SiBadge v-if="!current.enabled">公司已停用</SiBadge>
          <RowMore :disabled="saving || !!draft">
            <el-dropdown-item @click="startName('companies', current)">修改公司名称</el-dropdown-item>
            <el-dropdown-item @click="toggle('companies', current)">{{ current.enabled ? '停用公司' : '启用公司' }}</el-dropdown-item>
            <el-dropdown-item divided class="danger-item" :disabled="current.user_count > 0"
              :title="current.user_count > 0 ? '仍有账号，请先调岗' : undefined" @click="removeEntry('companies', current)">删除公司</el-dropdown-item>
          </RowMore>
        </div>
        <p v-if="!current.enabled" class="state-note">该公司旗下的部门不可接收新分配。原有成员的账号状态和权限不变。</p>
        <form v-if="draft?.kind === 'departments'" class="name-editor" @submit.prevent="saveName" @keydown.esc.stop="!saving && closeName()">
          <label for="org-department-name">{{ draftLabel }}名称</label>
          <el-input id="org-department-name" ref="nameInput" v-model="draft.name" :disabled="saving" maxlength="128" autocomplete="off" />
          <p v-if="draft.error" class="field-error" role="alert">{{ draft.error }}</p>
          <div class="form-actions">
            <el-button size="small" :disabled="saving" @click="closeName">取消</el-button>
            <el-button size="small" native-type="submit" type="primary" :loading="saving">保存</el-button>
          </div>
        </form>
        <p v-if="!current.departments.length" class="empty">暂无部门。新增后即可给账号分配归属。</p>
        <ul v-else class="dept-list">
          <li v-for="d in current.departments" :key="d.id" class="dept">
            <div class="dept-name">
              <strong>{{ d.name }}</strong>
              <span v-if="!d.enabled" class="dept-state">已停用</span>
              <span v-else-if="!current.enabled" class="dept-state">公司停用，暂不可分配</span>
            </div>
            <div class="dept-actions">
              <el-button v-if="d.user_count > 0" link type="primary" :disabled="saving || !!draft"
                :aria-label="'查看 ' + d.name + ' 的 ' + d.user_count + ' 个账号'" @click="emit('filter', { companyId: current.id, departmentId: d.id })">
                查看 {{ d.user_count }} 人 <ChevronRight :size="14" :stroke-width="1.75" aria-hidden="true" />
              </el-button>
              <span v-else class="empty-count">0 人</span>
              <RowMore :disabled="saving || !!draft">
                <el-dropdown-item @click="startName('departments', d)">修改部门名称</el-dropdown-item>
                <el-dropdown-item :disabled="!current.enabled" @click="toggle('departments', d)">{{ d.enabled ? '停用部门' : '启用部门' }}</el-dropdown-item>
                <el-dropdown-item divided class="danger-item" :disabled="d.user_count > 0"
                  :title="d.user_count > 0 ? '仍有账号，请先调岗' : undefined" @click="removeEntry('departments', d)">删除部门</el-dropdown-item>
              </RowMore>
            </div>
          </li>
        </ul>
      </section>
      <section v-else class="directory-panel empty-area">
        <h3>部门</h3>
        <p class="empty">选择左侧公司后，就能查看和维护它的部门。</p>
      </section>
    </div>
  </div>
</template>

<style scoped>
.directory { container: directory / inline-size; color: var(--si-ink-1); font: var(--si-font-body); }
.lede { margin: 0 0 16px; color: var(--si-ink-2); }
.columns { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 2fr); align-items: stretch; gap: 16px; }
.directory-panel { min-width: 0; min-height: 216px; padding: 20px; background: var(--si-surface-1); border: 1px solid var(--si-hair); border-radius: var(--si-radius-card); box-shadow: var(--si-shadow-1); }
.heading, .dept, .company-tools, .form-actions { display: flex; gap: 8px; align-items: center; justify-content: space-between; }
.heading { min-height: 30px; flex-wrap: wrap; margin-bottom: 12px; }
h3 { margin: 0; font: var(--si-font-h3); }
.panel-context { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 8px; min-width: 0; }
.context-name { overflow-wrap: anywhere; color: var(--si-ink-3); font: var(--si-font-meta); }
.company-list, .dept-list { padding: 0; margin: 0; list-style: none; }
.company-list li + li { margin-top: 4px; }
.company { width: 100%; display: block; padding: 8px 12px; font: inherit; border: 0; border-radius: var(--si-radius-control); background: transparent; color: var(--si-ink-2); text-align: left; cursor: pointer; }
.company:hover:not(:disabled) { background: var(--si-hover-bg); }
.company:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; }
.company[aria-pressed="true"] { background: var(--si-zone-l); color: var(--si-blue-ink); }
.company:disabled { cursor: default; }
.company-name { display: block; font: var(--si-font-h4); overflow-wrap: anywhere; }
.company-meta { display: flex; gap: 8px; flex-wrap: wrap; font: var(--si-font-meta); color: var(--si-ink-3); }
.company-tools { justify-content: flex-start; flex-wrap: wrap; }
.state-note { padding: 8px 12px; margin: 8px 0 0; border-radius: var(--si-radius-control); background: var(--si-warn-soft); color: var(--si-warn-ink); }
.empty, .empty-count, .dept-state { color: var(--si-ink-3); }
.empty { margin: 12px 0 0; }
.empty-count, .dept-state { font: var(--si-font-meta); }
.dept-list { margin-top: 12px; }
.dept { min-height: 56px; box-sizing: border-box; padding: 8px 0; border-top: 1px solid var(--si-hair-faint); }
.dept-name { min-width: 0; overflow-wrap: anywhere; }
.dept-name strong, .dept-state { display: block; }
.dept-name strong { font: var(--si-font-h4); }
.dept-actions { display: flex; align-items: center; gap: 8px; flex: none; }
.name-editor { display: grid; gap: 8px; margin: 12px 0; padding: 12px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-control); background: var(--si-card-2); }
.name-editor > label { font: var(--si-font-label); }
.form-actions { justify-content: flex-end; flex-wrap: wrap; }
.form-actions :deep(.el-button + .el-button) { margin-left: 0; }
.field-error { margin: 0; color: var(--si-danger-ink); overflow-wrap: anywhere; }
@container directory (max-width: 600px) {
  .columns { grid-template-columns: minmax(0, 1fr); }
  .directory-panel { min-height: 0; padding: 16px; }
}
</style>
