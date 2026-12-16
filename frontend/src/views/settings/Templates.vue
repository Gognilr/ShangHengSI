<script setup lang="ts">
import SiNotice from '@/components/ui/SiNotice.vue'
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox, type UploadUserFile } from 'element-plus'
import EmptyState from '@/components/EmptyState.vue'
import RowMore from '@/components/RowMore.vue'
import SettingSection from '@/components/SettingSection.vue'
import SharedContent from '@/components/settings/SharedContent.vue'
import PaperThumb from '@/components/settings/PaperThumb.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiSegmented from '@/components/ui/SiSegmented.vue'
import { ApiError } from '@/api/http'
import { templatesApi, type TemplateRow, type TemplateDetail, type TemplateClause } from '@/api/templates'
import { useAuthStore } from '@/stores/auth'
import { DOC_TYPE_OPTIONS, STANCE_OPTIONS, docTypeLabel, stanceLabel, toOptions } from '@/utils/labels'
import { formatDateTime } from '@/utils/time'

const auth = useAuthStore()
const canManage = computed(() => auth.can('content.templates'))

const rows = ref<TemplateRow[]>([])
const filter = ref('all')
const filters = [{ value: 'all', label: '全部范本' }, { value: 'shared', label: '公司沉淀' }]
const loading = ref(false)
const loaded = ref(false)
const saving = ref(false)
const error = ref('')
const dialog = ref(false)
const editing = ref<string | null>(null)
const form = reactive({ name: '', doc_types: [] as string[], stances: [] as string[] })
const files = ref<UploadUserFile[]>([])
const formError = ref('')
const viewing = ref<TemplateDetail | null>(null)
const detailOpen = ref(false)
const detailError = ref('')
const detailLoading = ref(false)
const err = (e: unknown) => e instanceof ApiError ? e.message : '请求失败，请稍后重试'
let timer: ReturnType<typeof setInterval> | null = null
let active = true
async function load(silent = false) {
  if (loading.value) return
  loading.value = true
  try { const result = await templatesApi.list(); if (active) { rows.value = result.items; error.value = '' } }
  catch (e) { if (!silent) error.value = `加载失败：${err(e)}。请刷新页面后重试。` }
  finally { loading.value = false; loaded.value = true }
}
function open(row?: TemplateRow) {
  editing.value = row?.id ?? null; form.name = row?.name ?? ''
  form.doc_types = [...(row?.doc_types ?? [])]; form.stances = [...(row?.stances ?? [])]
  files.value = []; formError.value = ''; dialog.value = true
}
async function save() {
  if (!form.name.trim() || !form.doc_types.length || !form.stances.length) { formError.value = '请填写名称并选择文件类型和立场'; return }
  const file = files.value[0]?.raw
  if (!editing.value && (!file || !file.name.toLowerCase().endsWith('.docx'))) { formError.value = '请选择 DOCX 范本文件'; return }
  saving.value = true; formError.value = ''
  try {
    if (editing.value) await templatesApi.patch(editing.value, form)
    else if (file) await templatesApi.upload(form.name.trim(), form.doc_types, form.stances, file)
    dialog.value = false; ElMessage.success(editing.value ? '已保存范本设置' : '范本已上传，正在准备向量'); await load()
  } catch (e) { formError.value = err(e) }
  finally { saving.value = false }
}
async function toggle(row: TemplateRow, value: string | number | boolean) {
  saving.value = true
  try { Object.assign(row, await templatesApi.patch(row.id, { enabled: Boolean(value) })); ElMessage.success('已保存') }
  catch (e) { ElMessage.error(err(e)) }
  finally { saving.value = false }
}
async function remove(row: TemplateRow) {
  try { await ElMessageBox.confirm(`删除“${row.name}”及其全部条款和向量？旧轮次会保留当时的名称与结果。此操作无法恢复。`, '删除公司范本', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }) }
  catch { return }
  saving.value = true
  try { await templatesApi.remove(row.id); ElMessage.success('已删除范本'); if (viewing.value?.id === row.id) detailOpen.value = false; await load() }
  catch (e) { ElMessage.error(err(e)) }
  finally { saving.value = false }
}
async function detail(row: TemplateRow) {
  detailOpen.value = true; detailLoading.value = true; detailError.value = ''; viewing.value = null
  try { viewing.value = await templatesApi.get(row.id) }
  catch (e) { detailError.value = err(e) }
  finally { detailLoading.value = false }
}
async function saveClause(clause: TemplateClause) {
  if (!viewing.value) return
  saving.value = true; detailError.value = ''
  try {
    Object.assign(clause, await templatesApi.clause(viewing.value.id, clause.id, { stance: clause.stance, acceptable: clause.acceptable, escalate: clause.escalate }))
    ElMessage.success('条款说明已保存')
  } catch (e) { detailError.value = err(e) }
  finally { saving.value = false }
}
onMounted(() => {
  void load()
  timer = setInterval(() => { if (!saving.value && rows.value.some(r => !r.ready)) void load(true) }, 3000)
})
onBeforeUnmount(() => { active = false; if (timer) clearInterval(timer) })
</script>

<template>
  <div>
    <SiNotice v-if="error" :title="error" type="error" :closable="false" class="gap" />
    <div class="panel setting-panel">
      <SettingSection title="范本列表" description="审核时按文件类型和立场选择合适的范本。" stacked>
        <template v-if="canManage && filter === 'all'" #actions><el-button type="primary" :disabled="rows.length >= 50 || saving" @click="open()">上传公司范本</el-button></template>
        <SiSegmented v-if="canManage" v-model="filter" :options="filters" ariaLabel="范本筛选" />
        <SharedContent v-if="canManage && filter === 'shared'" kind="template" />
        <div v-else v-loading="loading">
        <p class="hint">{{ canManage ? '最多 50 份，含停用范本。只有启用且向量准备完成的范本参与选择；更换文件请删除后重新上传。' : '点击范本卡片可查阅标准条款内容。' }}</p>
        <div v-if="!loaded" class="thumbs" aria-busy="true"><i v-for="n in 5" :key="n" class="sk" /></div>
        <EmptyState v-else-if="!rows.length" compact title="尚无公司范本" :description="canManage ? '点击右上角上传按钮，可上传 DOCX 标准合同。' : '当前暂无可查阅的公司范本。'" />
        <div v-else class="thumbs">
          <PaperThumb v-for="row in rows" :key="row.id" :name="row.name" :count="`条款 ${row.clause_count}`" :off="!row.enabled" @open="detail(row)">
            <SiBadge :tone="row.ready ? 'ok' : 'low'">{{ row.ready ? '可用' : '准备中' }}</SiBadge>
            <span class="scope" :title="`${row.doc_types.map(docTypeLabel).join('、')} · ${row.stances.map(stanceLabel).join('、')}`">{{ row.doc_types.map(docTypeLabel).join('、') }} · {{ row.stances.map(stanceLabel).join('、') }}</span>
            <span v-if="canManage" class="ctl"><el-switch size="small" :model-value="row.enabled" :disabled="saving" :aria-label="`启用${row.name}`" @change="(value: string | number | boolean) => toggle(row, value)" />
              <RowMore><el-dropdown-item :disabled="saving" @click="detail(row)">查看条款</el-dropdown-item><el-dropdown-item :disabled="saving" @click="open(row)">编辑</el-dropdown-item><el-dropdown-item class="danger-item" :disabled="saving" @click="remove(row)">删除</el-dropdown-item></RowMore></span>
          </PaperThumb>
        </div>
        </div>
      </SettingSection>
    </div>
    <el-dialog v-model="dialog" :title="editing ? '编辑范本设置' : '上传公司范本'" width="640px" :close-on-click-modal="!saving">
      <SiNotice v-if="formError" :title="formError" type="error" :closable="false" class="gap" />
      <el-form label-position="left" label-width="140px">
        <el-form-item label="范本名称"><el-input v-model="form.name" maxlength="100" show-word-limit /></el-form-item>
        <el-form-item label="适用文件类型"><el-select v-model="form.doc_types" multiple placeholder="请选择文件类型"><el-option v-for="o in toOptions(DOC_TYPE_OPTIONS)" :key="o.value" :label="o.label" :value="o.value" /></el-select></el-form-item>
        <el-form-item label="适用立场"><el-select v-model="form.stances" multiple placeholder="请选择立场"><el-option v-for="o in toOptions(STANCE_OPTIONS)" :key="o.value" :label="o.label" :value="o.value" /></el-select></el-form-item>
        <template v-if="!editing"><p class="hint">DOCX 文件，1–200 个一级条款，每条最多 5,000 字。名称和条款在本地加密保存。</p><el-upload v-model:file-list="files" :auto-upload="false" :limit="1" accept=".docx" :disabled="saving" @exceed="ElMessage.error('每次只能上传一份范本')"><el-button>选择 DOCX 文件</el-button></el-upload></template>
      </el-form>
      <template #footer><el-button :disabled="saving" @click="dialog = false">取消</el-button><el-button type="primary" :loading="saving" @click="save">{{ editing ? '保存设置' : '上传并拆分条款' }}</el-button></template>
    </el-dialog>
    <el-dialog v-model="detailOpen" title="范本条款" width="640px" :close-on-click-modal="!saving">
      <div v-loading="detailLoading">
        <SiNotice v-if="detailError" :title="detailError" type="error" :closable="false" />
        <template v-if="viewing">
          <h2>{{ viewing.name }}</h2><p class="hint">更新时间：{{ formatDateTime(viewing.updated_at) }} · {{ viewing.clause_count }} 条</p>
          <el-collapse><el-collapse-item v-for="clause in viewing.clauses" :key="clause.id" :name="clause.id" :title="`${clause.seq}. ${clause.title}`">
            <pre class="plain">{{ clause.text }}</pre>
            <el-form v-if="canManage" label-position="left" label-width="140px">
              <el-form-item label="标准立场"><el-input v-model="clause.stance" type="textarea" maxlength="300" show-word-limit /></el-form-item>
              <el-form-item label="可接受范围"><el-input v-model="clause.acceptable" type="textarea" maxlength="300" show-word-limit /></el-form-item>
              <el-form-item label="需上报的情形"><el-input v-model="clause.escalate" type="textarea" maxlength="300" show-word-limit /></el-form-item>
            </el-form><div v-if="canManage" class="actions"><el-button type="primary" :loading="saving" @click="saveClause(clause)">保存条款说明</el-button></div>
            <div v-else-if="clause.stance || clause.acceptable || clause.escalate" class="readonly-notes">
              <p v-if="clause.stance" class="hint"><strong>标准立场：</strong>{{ clause.stance }}</p>
              <p v-if="clause.acceptable" class="hint"><strong>可接受范围：</strong>{{ clause.acceptable }}</p>
              <p v-if="clause.escalate" class="hint"><strong>需上报的情形：</strong>{{ clause.escalate }}</p>
            </div>
          </el-collapse-item></el-collapse>
        </template>
      </div>
      <template #footer><el-button :disabled="saving" @click="detailOpen = false">关闭</el-button></template>
    </el-dialog>
  </div>
</template>

<style scoped>
h2 { font: var(--si-font-h2); margin: 0 0 16px; overflow-wrap: anywhere; }
.plain { font: var(--si-font-body); white-space: pre-wrap; overflow-wrap: anywhere; background: var(--el-fill-color-light); padding: 12px; border-left: 3px solid var(--el-border-color); }
.thumbs { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 16px; margin-top: 12px; }
.sk { display: block; aspect-ratio: 1 / 1.25; border-radius: 6px; background: var(--si-hover-bg); }
.scope { flex-basis: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ctl { display: flex; align-items: center; gap: 4px; margin-left: auto; }
</style>
