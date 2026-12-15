<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { accountDirectoryApi as api, type AccountCompany, type DirectoryEntry } from '@/api/admin'
import { ApiError } from '@/api/http'
import { useAuthStore } from '@/stores/auth'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'

const visible = defineModel<boolean>({ required: true })
const props = defineProps<{ companies: AccountCompany[]; refresh: () => Promise<void>; error: string }>()
const emit = defineEmits<{ filter: [{ companyId: string; departmentId?: string }] }>()
const auth = useAuthStore()
const selected = ref('')
const current = computed(() => props.companies.find(c => c.id === selected.value) ?? props.companies[0])
const saving = ref(false)
type Kind = 'companies' | 'departments'

async function save(run: () => Promise<DirectoryEntry>, selectNew = false, syncSelf = false) {
  saving.value = true
  try {
    const entry = await run()
    if (selectNew) selected.value = entry.id
    await props.refresh()
    if (syncSelf) await auth.refresh().catch(() => undefined)
    ElMessage.success('名录已保存')
  } catch (e) {
    ElMessage.error(e instanceof ApiError ? e.message : '保存失败，请稍后重试')
  } finally {
    saving.value = false
  }
}

async function nameEntry(kind: Kind, entry?: DirectoryEntry) {
  const company = current.value
  const label = kind === 'companies' ? '公司' : '部门'
  const result = await ElMessageBox.prompt(label + '名称', entry ? '修改' + label + '名称' : '新增' + label, {
    inputValue: entry?.name ?? '', confirmButtonText: '保存', cancelButtonText: '取消',
    inputValidator: v => !!v?.trim() && v.trim().length <= 128 || '请输入 1 至 128 个字符',
  }).catch(() => null)
  if (!result) return
  const name = result.value.trim()
  if (entry) {
    if (name === entry.name) return
    await save(() => api.edit(kind, entry.id, { name }), false, true)
  } else if (kind === 'companies') {
    await save(() => api.addCompany(name), true)
  } else if (company) {
    await save(() => api.addDepartment(company.id, name))
  }
}

async function toggle(kind: Kind, entry: DirectoryEntry) {
  if (entry.enabled) {
    const effect = kind === 'companies' ? '本公司及下属部门' : '本部门'
    const ok = await ElMessageBox.confirm(`停用「${entry.name}」后，${effect}不能再接收新分配。已有账号保留原归属和权限。`,
      '确认停用', { confirmButtonText: '停用', cancelButtonText: '取消', type: 'warning' }).catch(() => false)
    if (!ok) return
  }
  await save(() => api.edit(kind, entry.id, { enabled: !entry.enabled }))
}

async function removeEntry(kind: Kind, entry: AccountCompany | DirectoryEntry) {
  if (entry.user_count > 0) return
  const isCompany = kind === 'companies'
  const deptCount = isCompany ? (entry as AccountCompany).departments.length : 0
  const message = isCompany && deptCount > 0
    ? `确定删除公司「${entry.name}」及其下 ${deptCount} 个空部门吗？删除后无法恢复。`
    : `确定删除${isCompany ? '公司' : '部门'}「${entry.name}」吗？删除后无法恢复。`
  const ok = await ElMessageBox.confirm(message, '确认删除', {
    confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning',
  }).catch(() => false)
  if (!ok) return

  const nextId = isCompany ? (() => {
    const idx = props.companies.findIndex(c => c.id === entry.id)
    const remaining = props.companies.filter(c => c.id !== entry.id)
    return remaining[Math.min(idx, remaining.length - 1)]?.id ?? ''
  })() : selected.value

  saving.value = true
  try {
    await api.remove(kind, entry.id)
    if (isCompany) selected.value = nextId
    await props.refresh()
    ElMessage.success(isCompany ? '公司已删除' : '部门已删除')
  } catch (e) {
    ElMessage.error(e instanceof ApiError ? e.message : '删除失败，请稍后重试')
  } finally {
    saving.value = false
  }
}

function viewMembers(companyId: string, departmentId?: string) {
  emit('filter', { companyId, departmentId })
  visible.value = false
}
</script>

<template>
  <el-drawer v-model="visible" title="公司与部门" size="min(800px, 96vw)" append-to-body
             :close-on-click-modal="!saving" :close-on-press-escape="!saving" :show-close="!saving">
    <div v-loading="saving" class="directory">
      <div v-if="error">
        <SiNotice type="error" :title="error" :closable="false" />
        <el-button @click="refresh">重新加载</el-button>
      </div>
      <template v-else>
        <p class="hint">这里维护人员归属。修改名称会更新账号显示，不改变角色、审核主体或报销来源；已有账号归属的公司或部门须先调岗再删除。</p>
        <div class="columns">
          <section>
            <header><h3>公司</h3><el-button size="small" @click="nameEntry('companies')">新增公司</el-button></header>
            <p v-if="!companies.length" class="hint">请先新增公司。</p>
            <button v-for="c in companies" :key="c.id" type="button" class="company" :aria-pressed="current?.id === c.id" @click="selected = c.id">
              <span class="name">{{ c.name }}</span>
              <span class="meta">
                <span class="count">{{ c.user_count }} 人</span>
                <SiBadge v-if="!c.enabled" tone="neutral">已停用</SiBadge>
              </span>
            </button>
          </section>
          <section v-if="current">
            <div class="company-head">
              <h3 class="name">{{ current.name }}</h3>
              <button v-if="current.user_count > 0" type="button" class="member-link" @click="viewMembers(current.id)">查看 {{ current.user_count }} 个账号</button>
              <span v-else class="count">0 人</span>
            </div>
            <div class="company-actions">
              <el-button link @click="nameEntry('companies', current)">修改名称</el-button>
              <el-button link @click="toggle('companies', current)">{{ current.enabled ? '停用公司' : '启用公司' }}</el-button>
              <el-button link type="danger" :disabled="current.user_count > 0"
                         :title="current.user_count > 0 ? `仍有 ${current.user_count} 个账号，请先调岗` : '删除公司'"
                         @click="removeEntry('companies', current)">删除公司</el-button>
            </div>
            <p v-if="!current.enabled" class="hint">公司已停用，下属部门均不可分配。</p>
            <header>
              <h3>部门（{{ current.departments.length }}）</h3>
              <el-button size="small" :disabled="!current.enabled" @click="nameEntry('departments')">新增部门</el-button>
            </header>
            <p v-if="!current.departments.length" class="hint">暂无部门</p>
            <div v-for="d in current.departments" :key="d.id" class="dept">
              <span class="name">{{ d.name }}</span>
              <span class="meta">
                <button v-if="d.user_count > 0" type="button" class="member-link" @click="viewMembers(current.id, d.id)">{{ d.user_count }} 人</button>
                <span v-else class="count">0 人</span>
                <SiBadge v-if="!d.enabled" tone="neutral">已停用</SiBadge>
              </span>
              <div class="dept-actions">
                <el-button link @click="nameEntry('departments', d)">修改名称</el-button>
                <el-button link :disabled="!current.enabled" @click="toggle('departments', d)">{{ d.enabled ? '停用' : '启用' }}</el-button>
                <el-button link type="danger" :disabled="d.user_count > 0"
                           :title="d.user_count > 0 ? `仍有 ${d.user_count} 个账号，请先调岗` : '删除部门'"
                           @click="removeEntry('departments', d)">删除</el-button>
              </div>
            </div>
          </section>
          <p v-else class="hint">在左侧选择公司，再维护它的部门。</p>
        </div>
      </template>
    </div>
  </el-drawer>
</template>

<style scoped>
.directory { color: var(--si-ink-1); font: var(--si-font-body); }
.hint { color: var(--si-ink-3); font: var(--si-font-meta); margin: 0 0 16px; }
.columns { display: grid; grid-template-columns: minmax(0, 2fr) minmax(0, 3fr); gap: 24px; }
section:first-child { padding-right: 18px; border-right: 1px solid var(--si-hair); }
header, .dept, .company, .company-head { display: flex; gap: 8px; align-items: center; justify-content: space-between; }
header { margin-bottom: 12px; }
h3 { margin: 0; font: var(--si-font-h4); }
.company { width: 100%; padding: 12px; font: inherit; text-align: left; background: none; color: inherit; border: 0; border-radius: var(--si-radius-control); cursor: pointer; }
.company:hover { background: var(--si-hover-bg); }
.company:focus-visible { outline: 2px solid var(--si-focus); }
.company[aria-pressed="true"] { background: var(--si-zone-l); font-weight: 600; }
.company-actions { display: flex; flex-wrap: wrap; gap: 4px; margin: 8px 0 20px; }
.dept { padding: 12px 0; border-top: 1px solid var(--si-hair-faint); }
.dept-actions, .meta { flex: none; display: inline-flex; align-items: center; gap: 6px; }
.count { color: var(--si-ink-3); font: var(--si-font-caption); font-variant-numeric: tabular-nums; white-space: nowrap; }
.member-link { padding: 0; border: 0; background: none; color: var(--el-color-primary); font: var(--si-font-caption); font-variant-numeric: tabular-nums; white-space: nowrap; cursor: pointer; }
.member-link:hover { text-decoration: underline; }
.member-link:focus-visible { outline: 2px solid var(--si-focus); border-radius: 2px; }
.name { flex: 1; min-width: 0; overflow-wrap: anywhere; }
@media (max-width: 640px) { .columns { grid-template-columns: 1fr; } section:first-child { border: none; padding: 0; } }
</style>
