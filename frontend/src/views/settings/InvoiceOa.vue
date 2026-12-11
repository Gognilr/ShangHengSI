<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ApiError } from '@/api/http'
import { invoiceOa, type FieldKey, type OaCandidate, type OaConnectionDraft, type OaDiagnosis, type OaState, type OaTemplate, type StepKey } from '@/api/invoiceOa'
import InvoiceSyncPanel from '@/components/invoice/InvoiceSyncPanel.vue'
import SettingSection from '@/components/SettingSection.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import SiCardSkeleton from '@/components/ui/SiCardSkeleton.vue'

const fields: { key: FieldKey; label: string }[] = [
  { key: 'order_number', label: '申报编号' }, { key: 'declared_at', label: '申报日期' },
  { key: 'payment_status', label: '支付情况' }, { key: 'paid_at', label: '支付时间' },
  { key: 'attachment_ref', label: '电子发票附件' },
]
const stages: { key: StepKey; title: string; tip: string }[] = [
  { key: 'network', title: '网络连通', tip: '核对服务器允许的 OA 地址、协议、端口及出口放行。' },
  { key: 'rest_login', title: 'REST 登录', tip: '核对专用 REST 账号、密码和启用状态。' },
  { key: 'flow_list', title: '已结束的报销流程', tip: '核对模板编号、查询日期及表单流程授权。' },
  { key: 'flow_detail', title: '样本正文', tip: '请选择查询日期范围内、已获授权的已结束样本。' },
  { key: 'mapping', title: '表单字段匹配', tip: '核对字段显示名，以及电子发票附件控件是否唯一。' },
  { key: 'attachments', title: '附件列表', tip: '核对文档中心授权及电子发票附件控件。' },
  { key: 'bound_login', title: '绑定人员登录', tip: '核对专用绑定人员账号及其样本权限。' },
  { key: 'download', title: '附件下载校验', tip: '核对附件可见权限、格式及长度。' },
]
const stepLabel = { passed: '已验证', failed: '失败', unverified: '未验证' } as const
const state = ref<OaState | null>(null), password = ref(''), loading = ref(true)
const tested = ref(false)
type Action = 'test' | 'save' | 'diagnose'
const busy = ref<Action | ''>(''), loadError = ref(''), saved = ref(false)
const errors = reactive<Record<Action, string>>({ test: '', save: '', diagnose: '' })
const needsReadback = ref(false), root = ref<HTMLElement>()
function showError(action: Action, reason: string) {
  errors[action] = reason
  void nextTick(() => root.value?.querySelector(`[data-oa-feedback="${action}"]`)?.scrollIntoView({ block: 'nearest' }))
  return null
}
const diagnosis = ref<OaDiagnosis | null>(null)
const form = reactive({ base_url: '', rest_username: '', login_name: '', enabled: false, allow_http: false })
interface TemplateDraft extends OaTemplate { row: number; existing: boolean; paidText: string; unconfirmedText: string }
const templates = ref<TemplateDraft[]>([])
let sequence = 0, alive = true
const sample = reactive({ template_code: '', start: '', end: '', flow: '' })
const isHttp = computed(() => /^http:\/\//i.test(form.base_url.trim()))
const reuse = computed(() => {
  const c = state.value?.connection
  return !!c?.password_set && form.base_url.trim() === c.base_url && form.rest_username.trim() === c.rest_username && form.login_name.trim() === c.login_name
})
function add(t?: OaTemplate) {
  const row = t ?? { template_code: '', company: '', enabled: false, field_map: {}, paid_values: ['已支付'], unconfirmed_values: ['未支付', '未确认支付', '待支付'] }
  templates.value.push({ ...row, field_map: { ...row.field_map }, row: ++sequence, existing: !!t,
    paidText: row.paid_values.join('、'), unconfirmedText: row.unconfirmed_values.join('、') })
}
const syncRevision = ref(0)
function apply(s: OaState) {
  syncRevision.value++
  errors.save = ''; needsReadback.value = false
  state.value = s
  const c = s.connection
  Object.assign(form, { base_url: c?.base_url ?? '', rest_username: c?.rest_username ?? '', login_name: c?.login_name ?? '',
    enabled: c?.enabled ?? false, allow_http: false })
  password.value = ''
  templates.value = []
  s.templates.forEach(add)
  if (!s.templates.some(t => t.template_code === sample.template_code)) sample.template_code = s.templates[0]?.template_code ?? ''
}
// 仅显示本地错误文案；OA 原始错误、URL 和凭据不进入界面。
const reasons: Record<string, string> = {
  forbidden: 'OA 拒绝访问（403），请核对只读接口和绑定人员的授权。',
  timeout: '连接 OA 超时，请核对网络、地址和服务运行状态。',
  transport: '与 OA 通信中断，请核对网络和服务运行状态。',
  credentials: 'OA 登录资料不完整，请核对 REST 账号、密码和绑定人员。',
  network: '商衡服务器未能连接 OA，请核对地址、端口及出口放行。',
  OA_INVALID_BASE_URL: 'OA 地址格式不正确，请填写协议、主机、端口及 /seeyon。',
  OA_PASSWORD_REQUIRED: '首次配置或换账号时需要重新输入 REST 密码。',
  unauthorized: '认证失败（401），请核对 REST 账号、密码和服务器出口放行。',
  permission_2248: '接口权限不足（2248），请核对表单流程、文档中心授权。',
  redirect: 'OA 返回了重定向，已停止请求。请配置直接访问地址。', binding: 'OA 未确认专用人员绑定，请核对人员账号。',
  tls: '服务器未能验证 HTTPS 证书，请核对信任链。', length: '下载长度超限或与附件记录不符。',
  NO_FLOWS: '指定日期范围没有已结束流程。', SAMPLE_NOT_IN_RANGE: '该样本不在本次模板和日期范围内。',
  SAMPLE_NOT_SELECTED: '未选择获授权的样本。', PAYMENT_STATUS_UNKNOWN: '支付状态未匹配，请核对模板的支付标记。',
  NO_MATCHING_ATTACHMENT: '找不到与电子发票控件匹配的附件。', NO_SAMPLE_PDF: '此样本没有可验证的 PDF 附件。',
  OA_ORIGIN_NOT_ALLOWED: '服务器未放行此 OA 地址，尚未连接 OA。请核对协议、主机和端口；若填写无误，请部署管理员按运维说明 6.1 配置允许的地址并使配置生效，再重试。不需要更换密码或开启同步。',
  OA_FIELD_MAP_INVALID: '请核对字段显示名，仅使用表单中对应的业务字段。',
  OA_FIELD_MAP_AMBIGUOUS: '不同业务字段不能对应同一显示名，请调整模板字段。',
  OA_PAYMENT_VALUES_INVALID: '请核对已支付与未确认支付标记，两组不能重叠。',
  OA_CONFIG_AMBIGUOUS: '服务器上存在多个 OA 连接，请部署管理员核对配置。',
  OA_SAMPLE_RANGE_INVALID: '请选择配置内的模板；区间含首尾最多 93 天。', OA_TEMPLATE_IN_USE: '已同步模板不能删除、更换来源或改属公司；可先停用。',
}
function message(e: unknown) {
  if (!(e instanceof ApiError)) return '请求未完成，请稍后重试。'
  const known = reasons[e.code] ?? (e.code.startsWith('OA_TEST_') ? reasons[e.code.slice(8).toLowerCase()] : undefined)
  if (known) return known
  if (e.status === 403) return '没有配置权限，或服务器拒绝了当前操作。请核对授权及受控地址。'
  if (e.status === 422 || e.status === 400) return '配置未被接受，请核对必填项、模板与日期。'
  if (e.status === 409) return '不能覆盖现有配置。请核对已收录模板及其公司归属。'
  if (e.status === 0) return '无法连接商衡服务器，请检查网络后重试。'
  return '商衡服务器未完成请求。请核对只读账号、访问许可及网络后重试。'
}
async function load() {
  loading.value = true; loadError.value = ''
  try { const s = await invoiceOa.get(); if (alive) apply(s) }
  catch (e) { if (alive) loadError.value = message(e) }
  finally { if (alive) loading.value = false }
}
onMounted(load)
onBeforeUnmount(() => { alive = false; password.value = ''; sample.flow = '' })
watch([() => form.base_url, () => form.rest_username, () => form.login_name, () => form.allow_http, password], () => {
  tested.value = false; errors.test = ''
}, { flush: 'sync' })
watch([form, templates, password], () => {
  errors.save = ''; saved.value = false; needsReadback.value = false
}, { deep: true, flush: 'sync' })
watch([form, templates, password, sample], () => { diagnosis.value = null; errors.diagnose = '' }, { deep: true, flush: 'sync' })
function markers(value: string) { return [...new Set(value.split(/[,，、;；\n]/).map(v => v.trim()).filter(Boolean))] }
function connectionDraft(action: Action): OaConnectionDraft | null {
  const fail = (why: string) => showError(action, why)
  if (!form.base_url.trim() || !form.rest_username.trim() || !form.login_name.trim()) return fail('请填写 OA 基础地址、REST 账号和专用绑定人员。')
  if (isHttp.value && !form.allow_http) return fail('HTTP 会以明文传输凭据。未确认受控内网风险时请使用 HTTPS。')
  if (!reuse.value && !password.value) return fail('首次配置或更换地址、REST 账号、绑定人员时，请输入 REST 密码。')
  return { ...form, base_url: form.base_url.trim(), rest_username: form.rest_username.trim(), login_name: form.login_name.trim(),
    allow_http: isHttp.value && form.allow_http, ...(password.value ? { password: password.value } : {}) }
}
function candidate(action: Action): OaCandidate | null {
  const connection = connectionDraft(action)
  if (!connection) return null
  const fail = (why: string) => showError(action, why)
  if (!templates.value.length) return fail('请至少添加一个已确认的公司模板。')
  const list: OaTemplate[] = []
  for (const t of templates.value) {
    const code = t.template_code.trim()
    if (!/^[A-Za-z0-9_]{1,20}$/.test(code) || !t.company.trim()) return fail('每个模板都需填写公司名和 1 至 20 位字母、数字或下划线组成的编号。')
    if (list.some(x => x.template_code === code || x.company === t.company.trim())) return fail('两个模板不能使用相同的编号或公司名。')
    const paid = markers(t.paidText), unconfirmed = markers(t.unconfirmedText)
    if ([paid, unconfirmed].some(v => !v.length || v.length > 12 || v.some(m => m.length > 40)) || paid.some(m => unconfirmed.includes(m))) return fail('支付标记分两组，每组 1 至 12 项，各项不超过 40 字且不能重叠。')
    const map = Object.fromEntries(Object.entries(t.field_map).map(([k,v]) => [k, v.trim()]).filter(([,v]) => v))
    list.push({ template_code: code, company: t.company.trim(), enabled: t.enabled, field_map: map, paid_values: paid, unconfirmed_values: unconfirmed })
  }
  return { ...connection, templates: list }
}
async function testConnection() {
  if (busy.value) return
  errors.test = ''; tested.value = false
  const body = connectionDraft('test')
  if (!body) return
  busy.value = 'test'
  try {
    const result = await invoiceOa.testConnection(body)
    if (alive) {
      tested.value = result.ok
      if (!result.ok) showError('test', '服务器未确认只读连接，请核对后重试。')
    }
  } catch (e) { if (alive) showError('test', message(e)) }
  finally { if (alive) busy.value = '' }
}
async function save() {
  if (busy.value || !state.value || !tested.value) return
  errors.save = ''; saved.value = false; needsReadback.value = false
  const body = candidate('save')
  if (!body) return
  busy.value = 'save'
  try {
    const result = await invoiceOa.save(body)
    if (!alive) return
    apply(result)
    try {
      const readback = await invoiceOa.get()
      if (alive) { apply(readback); saved.value = true }
    } catch {
      if (alive) { needsReadback.value = true; showError('save', '服务器已确认保存，但此次重新读取失败。请重新读取核对，不必重复提交。') }
    }
  }
  catch (e) { if (alive) showError('save', message(e)) }
  finally { if (alive) busy.value = '' }
}
async function diagnose() {
  if (busy.value || !state.value) return
  errors.diagnose = ''; diagnosis.value = null
  const body = candidate('diagnose')
  if (!body) return
  if (!body.templates.some(t => t.template_code === sample.template_code) || !sample.start || !sample.end || sample.end < sample.start || Date.parse(sample.end) - Date.parse(sample.start) > 92 * 86400000) {
    showError('diagnose', '请选择已填写的模板；日期范围含首尾最多 93 天。'); return
  }
  const id = sample.flow.trim()
  if (id && !/^-?\d{1,32}$/.test(id)) { showError('diagnose', '样本流程 ID 为 1 至 32 位十进制数字，可带负号。'); return }
  busy.value = 'diagnose'
  try { const d = await invoiceOa.diagnose(body, { template_code: sample.template_code, start: sample.start, end: sample.end,
    ...(id ? { sample_flow_id: id } : {}) }); if (alive) diagnosis.value = d }
  catch (e) { if (alive) showError('diagnose', message(e)) }
  finally { if (alive) busy.value = '' }
}
const rows = computed(() => stages.map(s => ({ ...s, result: diagnosis.value?.steps.find(r => r.key === s.key) })))
</script>

<template>
  <div ref="root" class="oa">
    <h1 class="entry-title">发票与 OA</h1>
    <p class="entry-lede">配置只读连接，检查两家公司报销单的电子发票能否读取。</p>
    <SiCardSkeleton v-if="loading" :count="2" />
    <SiNotice v-else-if="loadError" type="error" title="未能读取配置" :description="loadError">
      <template #actions><el-button @click="load">重新读取</el-button></template>
    </SiNotice>
    <template v-else-if="state">
      <el-form :disabled="!!busy" label-position="left" label-width="140px" @submit.prevent>
        <SettingSection title="只读连接" description="先在商衡服务器允许此 OA 地址；这里不能修改服务器的地址白名单。">
          <el-form-item label="OA 基础地址"><el-input v-model="form.base_url" maxlength="500" placeholder="含协议、端口和 /seeyon" autocomplete="off" /></el-form-item>
          <el-form-item v-if="isHttp" label="明文传输"><el-checkbox v-model="form.allow_http">已获准在受控内网使用 HTTP</el-checkbox><p class="hint">REST 密码和登录令牌不会被 HTTP 加密；优先使用 HTTPS。</p></el-form-item>
          <el-form-item label="REST 账号"><el-input v-model="form.rest_username" maxlength="128" autocomplete="off" /></el-form-item>
          <el-form-item label="REST 密码"><el-input v-model="password" type="password" autocomplete="new-password" :placeholder="reuse ? '已设置；留空沿用现有密码' : '输入专用 REST 账号密码'" /></el-form-item>
          <el-form-item label="绑定人员"><el-input v-model="form.login_name" maxlength="128" autocomplete="off" /><p class="hint">填写专用只读 OA 人员登录名，不是人员密码。</p></el-form-item>
          <el-form-item label="启用连接"><el-switch v-model="form.enabled" aria-label="启用连接" /></el-form-item>
          <div class="oa-action">
            <div class="oa-action-controls">
              <el-button :loading="busy === 'test'" @click="testConnection">测试只读连接</el-button>
            </div>
            <SiNotice v-if="errors.test" data-oa-feedback="test" type="error" title="只读连接测试未通过" :description="errors.test" />
            <SiNotice v-else-if="tested" type="success" title="只读连接已验证"
              description="REST 登录和绑定人员登录均已通过。测试不保存配置。" />
          </div>
        </SettingSection>
        <SettingSection title="报销模板" description="按公司各填一个模板；设置公司归属不会拆分发票查重范围。">
          <p v-if="!templates.length" class="empty-line">还未配置报销模板。请使用现场确认的模板编号。</p>
          <div v-for="(t, index) in templates" :key="t.row" class="tpl">
            <header><h3>模板 {{ index + 1 }}</h3><el-button v-if="!t.existing" text @click="templates.splice(index, 1)">移除此草稿</el-button></header>
            <el-form-item label="公司显示名"><el-input v-model="t.company" maxlength="128" /></el-form-item>
            <el-form-item label="模板编号"><el-input v-model="t.template_code" maxlength="20" autocomplete="off" /></el-form-item>
            <el-form-item label="启用模板"><el-switch v-model="t.enabled" aria-label="启用模板" /></el-form-item>
            <details><summary>调整表单字段和支付标记</summary>
              <p class="hint">字段填 OA 表单显示名，留空采用默认。只匹配电子发票控件，不读取所有附件。</p>
              <el-form-item v-for="f in fields" :key="f.key" :label="f.label"><el-input v-model="t.field_map[f.key]" :placeholder="state.field_defaults[f.key]" maxlength="128" /></el-form-item>
              <el-form-item label="已支付标记"><el-input v-model="t.paidText" /></el-form-item>
              <el-form-item label="未确认支付标记"><el-input v-model="t.unconfirmedText" /><p class="hint">多项用顿号分隔。未识别的状态不算已支付。</p></el-form-item>
            </details>
          </div>
          <el-button v-if="templates.length < 2" @click="add()">添加公司模板</el-button>
          <div class="oa-action">
            <div class="oa-action-controls">
              <el-button class="pilot-primary" type="primary" :loading="busy === 'save'" :disabled="!tested || !!busy || needsReadback" @click="save">保存连接与模板</el-button>
              <span v-if="!tested && !saved && !needsReadback" class="hint">请先在上方测试只读连接。</span>
            </div>
            <SiNotice v-if="saved" type="success" title="连接与模板配置已保存并重新读取" />
            <SiNotice v-if="errors.save" data-oa-feedback="save" :type="needsReadback ? 'warning' : 'error'" :title="needsReadback ? '已保存，待核对' : '保存未完成'" :description="errors.save">
              <template v-if="needsReadback" #actions><el-button @click="load">重新读取配置</el-button></template>
            </SiNotice>
          </div>
        </SettingSection>
        <SettingSection title="分步诊断" description="从商衡服务器测试当前填写的配置。诊断不保存密码，也不触发历史同步。">
          <el-form-item label="待验模板"><el-select v-model="sample.template_code" placeholder="选择待验模板"><el-option v-for="t in templates.filter(t => t.template_code.trim())" :key="t.row" :label="t.company || t.template_code" :value="t.template_code.trim()" /></el-select></el-form-item>
          <el-form-item label="样本起始日"><el-date-picker v-model="sample.start" type="date" value-format="YYYY-MM-DD" placeholder="选择起始日" /></el-form-item>
          <el-form-item label="样本结束日"><el-date-picker v-model="sample.end" type="date" value-format="YYYY-MM-DD" placeholder="选择结束日" /></el-form-item>
          <el-form-item label="样本流程 ID"><el-input v-model="sample.flow" type="text" maxlength="33" autocomplete="off" placeholder="选填，仅限获授权样本" /><p class="hint">留空只检查列表；没有样本时，后续步骤标为未验证。</p></el-form-item>
          <div class="oa-action">
            <div class="oa-action-controls">
              <el-button :disabled="!!busy" @click="diagnose">{{ busy === 'diagnose' ? '正在从服务器诊断…' : '测试所选报销模板' }}</el-button>
            </div>
            <SiNotice v-if="errors.diagnose" data-oa-feedback="diagnose" type="error" title="模板诊断未完成" :description="errors.diagnose" />
          </div>
          <ol class="steps" aria-label="八步诊断结果" aria-live="polite">
            <li v-for="(r,i) in rows" :key="r.key">
              <span class="number">{{ i + 1 }}</span><span class="step-name">{{ r.title }}<small v-if="r.result && reasons[r.result.code]">{{ reasons[r.result.code] }}</small><small v-else-if="r.result?.status === 'failed'">{{ r.tip }}</small></span>
              <span v-if="r.result?.count != null" class="count">{{ r.result.count }} 项</span>
              <SiBadge :tone="r.result?.status === 'passed' ? 'ok' : r.result?.status === 'failed' ? 'danger' : 'neutral'">{{ r.result ? stepLabel[r.result.status] : diagnosis ? '未验证' : '未检测' }}</SiBadge>
            </li>
          </ol>
          <p class="hint">诊断只验证本次所选样本，不代表历史同步已覆盖，也不替代服务器实际出口的现场验收。</p>
        </SettingSection>
      </el-form>
      <InvoiceSyncPanel :key="syncRevision" class="sync-panel" />
    </template>
  </div>
</template>

<style scoped>
.sync-panel { margin-top: 16px; }
.oa { color: var(--si-ink-1); }
.oa :deep(.el-form-item) { margin-bottom: 12px; }
.oa :deep(.el-form-item__content) { min-width: 0; }
.oa :deep(.el-input), .oa :deep(.el-select) { max-width: min(360px, 100%); }
.hint, .empty-line { font: var(--si-font-body); color: var(--si-ink-3); overflow-wrap: anywhere; }
p.hint { flex-basis: 100%; margin: 4px 0; }
.tpl { padding: 16px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-card-2); }
.tpl + .tpl { margin-top: 12px; }
.tpl + .el-button { margin-top: 12px; }
.tpl header, .oa-action-controls { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.tpl header { justify-content: space-between; margin-bottom: 12px; }
.tpl h3 { margin: 0; font: var(--si-font-body); font-weight: 600; }
details { margin: 8px 0 0; }
summary { cursor: pointer; color: var(--si-ink-2); font: var(--si-font-body); }
details > p.hint { margin: 12px 0; }
.oa-action { display: grid; gap: 8px; margin-top: 16px; padding-top: 12px; border-top: 1px solid var(--si-hair); }
.oa-action-controls :deep(.el-button) { margin: 0; }
.oa-action :deep(.si-notice) { margin: 0; max-width: 680px; }
.oa-action :deep(.pilot-primary:not(.is-disabled):not(.is-loading)) {
  box-shadow: inset 0 1px color-mix(in srgb, currentColor 32%, transparent), var(--si-btn-shadow);
}
.oa :deep(.el-button:focus-visible), summary:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; }
.steps { list-style: none; padding: 0; margin: 16px 0 8px; }
.steps li { display: grid; grid-template-columns: 24px minmax(0, 1fr) auto auto; align-items: start; gap: 8px; padding: 8px 0; border-top: 1px solid var(--si-hair-faint); }
.number, .count { font: var(--si-font-meta); font-variant-numeric: tabular-nums; color: var(--si-ink-3); }
.steps :deep(.si-badge) { grid-column: 4; justify-self: end; }
.step-name { min-width: 0; font: var(--si-font-body); overflow-wrap: anywhere; }
.step-name small { display: block; font: var(--si-font-body); color: var(--si-warn-ink); }
@container (max-width: 440px) {
  .oa :deep(.el-form-item) { display: block; }
  .oa :deep(.el-form-item__label) { justify-content: start; height: auto; margin-bottom: 4px; line-height: 1.5; }
  .oa :deep(.el-form-item__content) { margin-left: 0; }
  .tpl { padding: 12px; }
  .steps li { grid-template-columns: 20px minmax(0, 1fr) auto; }
  .steps :deep(.si-badge) { grid-column: 3; grid-row: 1; }
  .count { grid-column: 2; grid-row: 2; }
}
@media (forced-colors: active) {
  .oa-action :deep(.pilot-primary) { box-shadow: none; }
}
</style>
