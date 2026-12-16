<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ApiError } from '@/api/http'
import {
  invoiceOa,
  type ArchiveAction,
  type ArchiveReceipt,
  type FieldKey,
  type OaAddressStatus,
  type OaConnection,
  type OaConnectionDraft,
  type OaDiagnosis,
  type OaPicker,
  type OaSamplePage,
  type OaState,
  type OaTemplate,
  type StepKey,
} from '@/api/invoiceOa'
import { useAuthStore } from '@/stores/auth'
import OaParameterHelp from '@/components/invoice/OaParameterHelp.vue'
import InvoiceOaSamples from '@/components/invoice/InvoiceOaSamples.vue'
import InvoiceSyncPanel from '@/components/invoice/InvoiceSyncPanel.vue'
import SettingSection from '@/components/SettingSection.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import SiCardSkeleton from '@/components/ui/SiCardSkeleton.vue'

const fields: { key: FieldKey; label: string }[] = [
  { key: 'order_number', label: '申报编号' },
  { key: 'declared_at', label: '申报日期' },
  { key: 'payment_status', label: '支付情况' },
  { key: 'paid_at', label: '支付时间' },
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

const state = ref<OaState | null>(null)
const password = ref('')
const loading = ref(true)
const tested = ref(false)
type SaveScope = 'connection' | 'sources'
type Action = 'test' | 'connection' | 'sources' | 'diagnose'
const busy = ref<Action | ArchiveAction | ''>('')
const loadError = ref('')
const saved = reactive<Record<SaveScope, boolean>>({ connection: false, sources: false })
const needsReadback = reactive<Record<SaveScope, boolean>>({ connection: false, sources: false })
const errors = reactive<Record<Action, string>>({ test: '', connection: '', sources: '', diagnose: '' })
const root = ref<HTMLElement>()

function showError(action: Action, reason: string) {
  errors[action] = reason
  void nextTick(() => root.value?.querySelector(`[data-oa-feedback="${action}"]`)?.scrollIntoView({ block: 'nearest' }))
  return null
}

const diagnosis = ref<OaDiagnosis | null>(null)
const selectedConnId = ref<string | null>(null) // null 表示正在新建一台 OA 服务器
const form = reactive({ name: '', base_url: '', rest_username: '', login_name: '', enabled: false, allow_http: false })

interface TemplateDraft extends OaTemplate {
  row: number
  existing: boolean
  paidText: string
  unconfirmedText: string
}
const templates = ref<TemplateDraft[]>([])
let sequence = 0
let alive = true
const sample = reactive({ row: null as number | null, start: '', end: '', flow: '' })
const auth = useAuthStore()
const manual = ref(false)
const samples = ref<OaSamplePage | null>(null)
const reading = ref(false)
let diagnosticRequest = 0

const connections = computed<OaConnection[]>(() => state.value?.connections ?? [])
const currentConnection = computed<OaConnection | null>(
  () => connections.value.find(c => c.id === selectedConnId.value) ?? null,
)
const selectedSource = computed(() => templates.value.find(t => t.row === sample.row))
const invalidFlowId = computed(() => !!sample.flow.trim() && !/^-?\d{1,32}$/.test(sample.flow.trim()))

const addressCheck = ref<OaAddressStatus | 'checking' | 'error' | ''>('')
const addressMessages: Record<OaAddressStatus | 'checking' | 'error', string> = {
  checking: '正在核对商衡服务器是否允许此地址…',
  allowed: '地址已放行。此处仅核对访问许可，不代表连接测试结果。',
  not_configured: '商衡服务器尚未配置 OA 允许地址，请联系部署管理员。',
  not_allowed: '此地址未放行，请核对协议、主机、端口与 /seeyon，或联系部署管理员。',
  invalid_address: '仅接受有效的内网 OA 基础地址，请核对地址格式。',
  invalid_allowlist: '部署配置中的 OA 允许地址无效，请联系部署管理员。',
  error: '未能读取服务器的地址许可状态，连接测试仍会重新核对。',
}
let addressSequence = 0
async function checkAddress() {
  const url = form.base_url.trim()
  const seq = ++addressSequence
  if (!url) {
    addressCheck.value = ''
    return
  }
  addressCheck.value = 'checking'
  try {
    const result = await invoiceOa.addressStatus(url)
    if (alive && seq === addressSequence) addressCheck.value = result.status
  } catch {
    if (alive && seq === addressSequence) addressCheck.value = 'error'
  }
}

const isHttp = computed(() => /^http:\/\//i.test(form.base_url.trim()))
const reuse = computed(() => {
  const c = currentConnection.value
  return !!c?.password_set
    && form.base_url.trim() === c.base_url
    && form.rest_username.trim() === c.rest_username
    && form.login_name.trim() === c.login_name
})

function serverLabel(connId?: string) {
  const c = connections.value.find(x => x.id === connId)
  if (!c) return '未指定服务器'
  return c.name || c.base_url
}

function selectConnection(conn: OaConnection | null) {
  selectedConnId.value = conn?.id ?? null
  const keepHttp = !!conn?.base_url.startsWith('http://') && conn.http_confirmed
  Object.assign(form, {
    name: conn?.name ?? '',
    base_url: conn?.base_url ?? '',
    rest_username: conn?.rest_username ?? '',
    login_name: conn?.login_name ?? '',
    enabled: conn?.enabled ?? true,
    allow_http: keepHttp,
  })
  password.value = ''
  tested.value = false
  errors.test = ''
  errors.connection = ''
  saved.connection = false
  revoked.value = false
  void checkAddress()
}

const connEditing = ref<'new' | string | null>(null)
const expandedTplRow = ref<number | null>(null)

function editConnection(conn: OaConnection) {
  connEditing.value = conn.id
  selectConnection(conn)
}

function startNewConnection() {
  connEditing.value = 'new'
  selectConnection(null)
}

function collapseConnection() {
  connEditing.value = null
  if (connections.value.length) {
    selectConnection(connections.value[0])
  }
}

function add(t?: OaTemplate, presetCompany?: string) {
  const defaultConnId = connections.value[0]?.id ?? ''
  const row: OaTemplate = t ?? {
    connection_id: defaultConnId,
    template_code: '',
    company: presetCompany ?? '',
    flow_name: '',
    enabled: true,
    field_map: {},
    paid_values: ['已支付'],
    unconfirmed_values: ['未支付', '未确认支付', '待支付'],
  }
  const nextRow = ++sequence
  templates.value.push({
    ...row,
    connection_id: row.connection_id || defaultConnId,
    flow_name: row.flow_name ?? '',
    field_map: { ...row.field_map },
    row: nextRow,
    existing: !!t,
    paidText: row.paid_values.join('、'),
    unconfirmedText: row.unconfirmed_values.join('、'),
  })
  if (!t) {
    expandedTplRow.value = nextRow
    draftSources.value = true
  }
}

function removeTemplate(index: number) {
  const removed = templates.value[index]
  templates.value.splice(index, 1)
  if (removed && expandedTplRow.value === removed.row) {
    expandedTplRow.value = null
  }
  draftSources.value = true
}

function hasCustomFields(t: { field_map: Record<string, string | undefined> }) {
  return Object.values(t.field_map).some(v => typeof v === 'string' && !!v.trim())
}

const syncRevision = ref(0)
const sourceRevision = ref('')
type Area = 'connection' | 'sources' | 'diagnose' | 'sync'
const area = ref<Area>('connection')
const panel = ref<InstanceType<typeof InvoiceSyncPanel>>()

async function showPolicy() {
  const tid = selectedSource.value?.id
  const company = selectedSource.value?.company
  openArea('sync')
  await nextTick()
  if (tid) panel.value?.showPolicy(tid)
  else if (company) panel.value?.showPolicy(company)
}

const navigation = [
  { key: 'connection', label: '服务器连接' },
  { key: 'sources', label: '公司与流程' },
  { key: 'diagnose', label: '选单验证' },
  { key: 'sync', label: '同步进度' },
] as const

function openArea(key: Area, templateId?: string) {
  if (busy.value) return
  if (key === 'diagnose' && templateId) {
    clearReceipt()
    samples.value = null
    sample.flow = ''
    const row = templates.value.find(t => t.existing && (t.id === templateId || t.company === templateId))
    sample.row = row?.row ?? null
    manual.value = false
  }
  if (area.value === 'diagnose' && key !== 'diagnose') {
    diagnosticRequest++
    samples.value = null
    clearReceipt()
    sample.flow = ''
  }
  area.value = key
  void nextTick(() => root.value?.querySelector('.area-nav')?.scrollIntoView({ block: 'nearest' }))
}

const draftSources = ref(false)
function summary(key: Area) {
  if (key === 'connection') {
    if (needsReadback.connection) return '待回读'
    if (!connections.value.length) return '待设置'
    if (connectionDirty.value || revokePending.value) return '待保存'
    return `${connections.value.length} 台`
  }
  if (key === 'sources') {
    if (needsReadback.sources) return '待回读'
    if (draftSources.value) return '待保存'
    const list = state.value?.templates ?? []
    if (!list.length) return '待设置'
    const companyCount = new Set(list.map(t => t.company)).size
    return list.length === companyCount ? `${companyCount} 家` : `${companyCount} 家 · ${list.length} 流程`
  }
  if (key === 'diagnose') return diagnosis.value?.status === 'passed' ? '本次通过' : '只读'
  return '按公司'
}

function applyConnection(s: OaState, preferId?: string | null) {
  state.value = s
  const list = s.connections ?? []
  const target = (preferId ? list.find(c => c.id === preferId) : null)
    ?? list.find(c => c.id === selectedConnId.value)
    ?? list[0]
    ?? null
  selectedConnId.value = target?.id ?? null
  const keepHttp = !!target?.base_url.startsWith('http://') && target.http_confirmed
  Object.assign(form, {
    name: target?.name ?? '',
    base_url: target?.base_url ?? '',
    rest_username: target?.rest_username ?? '',
    login_name: target?.login_name ?? '',
    enabled: target?.enabled ?? false,
    allow_http: keepHttp,
  })
  password.value = ''
  if (!list.length) connEditing.value = 'new'
  syncRevision.value++
}

function applySources(s: OaState) {
  const previousId = selectedSource.value?.id
  const previousCode = selectedSource.value?.template_code.trim()
  state.value = s
  templates.value = []
  s.templates.forEach(t => add(t))
  sourceRevision.value = s.sources_revision
  draftSources.value = false
  expandedTplRow.value = null
  const found = templates.value.find(t => (previousId && t.id === previousId) || (previousCode && t.template_code === previousCode))
    ?? templates.value[0]
  sample.row = found?.row ?? null
  syncRevision.value++
}

const hasGrant = computed(() => {
  const c = currentConnection.value
  return !!c?.http_confirmed && form.base_url.trim() === c.base_url
})
const revokePending = computed(() => hasGrant.value && !form.allow_http)
const revoked = ref(false)
const connectionDirty = computed(() => {
  const c = currentConnection.value
  if (!c) return !!(form.base_url.trim() || form.rest_username.trim() || form.login_name.trim() || password.value)
  return !!password.value || !reuse.value || form.enabled !== c.enabled || form.name.trim() !== (c.name || '')
})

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
  redirect: 'OA 返回了重定向，已停止请求。请配置直接访问地址。',
  binding: 'OA 未确认专用人员绑定，请核对人员账号。',
  tls: '服务器未能验证 HTTPS 证书，请核对信任链。',
  length: '下载长度超限或与附件记录不符。',
  NO_FLOWS: '指定来源及日期没有返回已结束流程。',
  SAMPLE_NOT_IN_RANGE: '本次返回的已结束流程中未匹配该 ID。请核对来源、流程权限或按报销单号选取。',
  SAMPLE_LIST_CHANGED: 'OA 列表或本次查询条件已变化，请重新查询并选单。',
  SAMPLE_NUMBER_CHANGED: '所选流程的报销单号已变化或无法确认，请重新查询并选单。',
  OA_SAMPLE_SOURCE_CHANGED: '请先核对并保存所选来源流程，再查询报销单。',
  OA_SAMPLE_LABEL: '当前单号字段不支持预览。请核对申报编号映射，或改用数字流程 ID 诊断。',
  SAMPLE_NOT_SELECTED: '未选择获授权的样本。',
  PAYMENT_STATUS_UNKNOWN: '支付状态未匹配，请核对模板的支付标记。',
  NO_MATCHING_ATTACHMENT: '此样本没有与电子发票控件匹配的附件，请另选一张带电子发票的单据。',
  NO_SAMPLE_PDF: '此样本没有可验证的电子发票附件（PDF/ZIP/OFD/XML）。',
  OA_ORIGIN_NOT_ALLOWED: '服务器未放行此 OA 地址，尚未连接 OA。请核对协议、主机和端口，或在部署白名单中添加此地址后重试。',
  OA_FIELD_MAP_INVALID: '请核对字段显示名，仅使用表单中对应的业务字段。',
  OA_FIELD_MAP_AMBIGUOUS: '不同业务字段不能对应同一显示名，请调整模板字段。',
  OA_PAYMENT_VALUES_INVALID: '请核对已支付与未确认支付标记，两组不能重叠。',
  OA_CONFIG_AMBIGUOUS: '服务器上存在多个 OA 连接，请指定具体服务器后再操作。',
  OA_CONNECTION_IN_USE: '请先移除或停用该服务器下的公司流程，再删除服务器连接。',
  OA_APPROVAL_CHANGED: '配置或授权已变更。请重新读取页面并核对后保存。',
  OA_HTTP_NOT_CONFIRMED: '请在连接区勾选并保存此地址的内网 HTTP 传输确认。',
  OA_CONNECTION_REQUIRED: '请先保存 OA 服务器连接。',
  OA_CONNECTION_CHANGED: '服务器上已保存的 OA 地址有变化，请重新读取配置后再操作。',
  OA_SAMPLE_RANGE_INVALID: '请选择配置内的模板；区间含首尾最多 93 天。',
  OA_ARCHIVE_INVALID: '请核对目录和内部模板 ID。同一服务器的预归档目录只能绑定一次。',
  OA_TEMPLATE_IN_USE: '已有同步记录的流程不能删除、更换服务器、模板编号或归属公司；可先停用。',
}

function message(e: unknown) {
  if (!(e instanceof ApiError)) return '请求未完成，请稍后重试。'
  const known = reasons[e.code] ?? (e.code.startsWith('OA_TEST_') ? reasons[e.code.slice(8).toLowerCase()] : undefined)
  if (known) return known
  if (e.status === 403) return '没有配置权限，或服务器拒绝了当前操作。请核对授权及受控地址。'
  if (e.status === 422 || e.status === 400) return e.message || '配置未被接受，请核对必填项、模板与日期。'
  if (e.status === 409) return e.message || '不能覆盖现有配置。请核对已收录模板及其公司归属。'
  if (e.status === 0) return '无法连接商衡服务器，请检查网络后重试。'
  return '商衡服务器未完成请求。请核对只读账号、访问许可及网络后重试。'
}

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    const s = await invoiceOa.get()
    if (alive) {
      applyConnection(s)
      applySources(s)
      void checkAddress()
      area.value = !s.connections?.length ? 'connection' : !s.templates.length ? 'sources' : 'sync'
    }
  } catch (e) {
    if (alive) loadError.value = message(e)
  } finally {
    if (alive) loading.value = false
  }
}

onMounted(load)
onBeforeUnmount(() => {
  alive = false
  password.value = ''
  sample.flow = ''
  form.allow_http = false
})

watch(() => form.base_url.trim(), () => {
  if (form.base_url.trim() !== currentConnection.value?.base_url) form.allow_http = false
  addressSequence++
  addressCheck.value = ''
}, { flush: 'sync' })

watch([() => form.name, () => form.base_url, () => form.rest_username, () => form.login_name, () => form.allow_http, password], () => {
  tested.value = false
  errors.test = ''
  revoked.value = false
}, { flush: 'sync' })

watch([form, password], () => {
  if (!needsReadback.connection) {
    errors.connection = ''
    saved.connection = false
  }
}, { deep: true, flush: 'sync' })

const archiveReceipt = ref<{ row: number; action: ArchiveAction; result: ArchiveReceipt } | null>(null)
watch([() => auth.user?.id, () => auth.can('sys.invoice_oa'), syncRevision], () => {
  archiveReceipt.value = null
}, { flush: 'sync' })
const archiveSteps: Record<string, string> = {
  history: '历史样本', directory: '预归档目录', template: '模板归属',
  form: '在途表单', control: '发票控件', download: '附件读取',
}
const archiveReasons: Record<ArchiveReceipt['reason'], string> = {
  ok: '',
  conflict: '历史样本对应多个目录或模板，已保留原值。请核对流程版本后手填。',
  no_history: '未找到历史样本，近 7 天也没有办结单。可手工填写两个 ID 后验证。',
  empty: '目录首页没有可读取的单据，请确认预归档位置和绑定人员权限。',
  mismatch: '事项、目录或模板信息不一致，请核对所选流程与两个 ID。',
  no_active: '目录首页未找到在途单，请在有审批中样本时再验证。',
  unavailable: '部分数据无法读取，请核对连接、样本可见性和 OA 版本后重试。',
  no_file: '已读到在途表单，但首页样本没有匹配的电子发票附件。请核对控件与样本。',
  timeout: '本次检查超时，请稍后重试。',
  permission: '读取被拒绝，请核对只读账号及绑定人员权限。',
  mapping: '表单字段未匹配，请核对已保存的字段映射。',
  download_failed: '已找到发票附件，但未能读取有效文件。请核对下载权限和文件格式。',
  duplicate: '同一服务器已有其他流程使用此目录，请检查流程归属。',
}

watch(templates, () => {
  archiveReceipt.value = null
  draftSources.value = true
  if (!needsReadback.sources) {
    errors.sources = ''
    saved.sources = false
  }
}, { deep: true, flush: 'sync' })

function clearReceipt() {
  diagnosis.value = null
  errors.diagnose = ''
}
function clearSelectionReceipt() {
  const previous = diagnosis.value
  if (!previous) return
  diagnosis.value = {
    ...previous,
    status: 'unverified',
    steps: previous.steps.filter(s => ['network', 'rest_login', 'flow_list'].includes(s.key)),
  }
  errors.diagnose = ''
}
watch([form, password, selectedSource, sample, manual, state, () => auth.user?.id, () => auth.can('sys.invoice_oa')], () => {
  diagnosticRequest++
  clearReceipt()
  samples.value = null
}, { deep: true, flush: 'sync' })

function markers(value: string) {
  return [...new Set(value.split(/[,，、;；\n]/).map(v => v.trim()).filter(Boolean))]
}

function connectionDraft(action: Action): OaConnectionDraft | null {
  const fail = (why: string) => showError(action, why)
  if (!form.base_url.trim() || !form.rest_username.trim() || !form.login_name.trim()) {
    return fail('请填写 OA 基础地址、REST 账号和专用绑定人员。')
  }
  if (isHttp.value && !form.allow_http) {
    return fail('此 OA 仅通过 HTTP 访问时，请先确认受控内网的明文传输风险。')
  }
  if (!reuse.value && !password.value) {
    return fail('首次配置或更换地址、REST 账号、绑定人员时，请输入 REST 密码。')
  }
  const c = currentConnection.value
  return {
    ...(c ? { connection_id: c.id } : {}),
    ...(form.name.trim() ? { name: form.name.trim() } : {}),
    base_url: form.base_url.trim(),
    rest_username: form.rest_username.trim(),
    login_name: form.login_name.trim(),
    enabled: form.enabled,
    allow_http: isHttp.value && form.allow_http,
    ...(isHttp.value ? { save_http_revision: c ? c.http_revision : state.value?.http_revision } : {}),
    ...(password.value ? { password: password.value } : {}),
  }
}

function sourceDraft(t: TemplateDraft, action: Action): OaTemplate | null {
  const code = t.template_code.trim()
  const company = t.company.trim()
  const connId = t.connection_id || connections.value[0]?.id || ''
  if (!connId) return showError(action, '请先为每条流程选择所属 OA 服务器。')
  if (!/^[A-Za-z0-9_]{1,20}$/.test(code) || !company) {
    return showError(action, '请填写公司名和 1 至 20 位字母、数字或下划线组成的 OA 模板编号。')
  }
  const archive = t.archive_id?.trim() || ''
  const internal = t.oa_template_id?.trim() || ''
  if ((archive || internal) && ![archive, internal].every(v => /^-?[0-9]{1,32}$/.test(v))) {
    return showError(action, '请同时填写预归档目录 ID 和 OA 内部模板 ID，支持数字和开头的负号。两项留空可关闭在途监控。')
  }
  const paid = markers(t.paidText)
  const unconfirmed = markers(t.unconfirmedText)
  if ([paid, unconfirmed].some(v => !v.length || v.length > 12 || v.some(m => m.length > 40)) || paid.some(m => unconfirmed.includes(m))) {
    return showError(action, '支付标记分两组，每组 1 至 12 项，各项不超过 40 字且不能重叠。')
  }
  const map = Object.fromEntries(Object.entries(t.field_map).map(([k, v]) => [k, v.trim()]).filter(([, v]) => v))
  return {
    ...(t.id ? { id: t.id } : {}),
    connection_id: connId,
    template_code: code,
    archive_id: archive || null,
    oa_template_id: internal || null,
    company,
    ...(t.flow_name?.trim() ? { flow_name: t.flow_name.trim() } : {}),
    enabled: t.enabled,
    field_map: map,
    paid_values: paid,
    unconfirmed_values: unconfirmed,
  }
}

async function testConnection() {
  if (busy.value) return
  errors.test = ''
  tested.value = false
  const body = connectionDraft('test')
  if (!body) return
  busy.value = 'test'
  try {
    const result = await invoiceOa.testConnection(body)
    if (alive) {
      tested.value = result.ok
      if (!result.ok) showError('test', '服务器未确认只读连接，请核对后重试。')
    }
  } catch (e) {
    if (alive) showError('test', message(e))
  } finally {
    if (alive) busy.value = ''
  }
}

async function readback(scope: SaveScope, preferConnId?: string | null) {
  try {
    const s = await invoiceOa.get()
    if (!alive) return
    if (scope === 'connection') {
      applyConnection(s, preferConnId)
      void checkAddress()
    } else {
      applySources(s)
    }
    needsReadback[scope] = false
    errors[scope] = ''
    saved[scope] = true
  } catch {
    if (alive) {
      needsReadback[scope] = true
      showError(scope, '服务器已确认保存，但本次重新读取失败。请重新读取核对，不必重复提交。')
    }
  }
}

async function retryReadback(scope: SaveScope) {
  if (busy.value) return
  busy.value = scope
  try {
    await readback(scope)
  } finally {
    if (alive) busy.value = ''
  }
}

async function revokeHttp() {
  const c = currentConnection.value
  if (busy.value || !c || !revokePending.value || !c.http_revision) return
  errors.connection = ''
  saved.connection = false
  busy.value = 'connection'
  try {
    const result = await invoiceOa.revokeHttp(c.base_url, c.http_revision, c.id)
    if (alive) {
      applyConnection(result, c.id)
      revoked.value = true
      needsReadback.connection = false
    }
  } catch (e) {
    if (alive) showError('connection', message(e))
  } finally {
    if (alive) busy.value = ''
  }
}

async function saveConnection() {
  if (busy.value || !state.value || needsReadback.connection) return
  errors.connection = ''
  saved.connection = false
  const body = connectionDraft('connection')
  if (!body) return
  const existing = currentConnection.value
  busy.value = 'connection'
  try {
    const result = existing
      ? await invoiceOa.updateConnection(existing.id, body)
      : await invoiceOa.createConnection(body)
    if (!alive) return
    const targetId = existing?.id
      ?? result.connections.find(x => x.base_url === body.base_url && x.rest_username === body.rest_username)?.id
      ?? result.connections[result.connections.length - 1]?.id
    applyConnection(result, targetId)
    await readback('connection', targetId)
    if (alive && !needsReadback.connection) connEditing.value = null
  } catch (e) {
    if (alive) showError('connection', message(e))
  } finally {
    if (alive) busy.value = ''
  }
}

async function removeConnection(conn: OaConnection) {
  if (busy.value) return
  busy.value = 'connection'
  errors.connection = ''
  try {
    const result = await invoiceOa.deleteConnection(conn.id)
    if (alive) {
      if (connEditing.value === conn.id) connEditing.value = null
      applyConnection(result)
      applySources(result)
    }
  } catch (e) {
    if (alive) showError('connection', message(e))
  } finally {
    if (alive) busy.value = ''
  }
}

async function checkArchive(t: TemplateDraft, action: ArchiveAction) {
  if (busy.value || !t.id || needsReadback.connection || needsReadback.sources) return
  archiveReceipt.value = null
  errors.sources = ''
  const source = sourceDraft(action === 'identify' ? { ...t, archive_id: null, oa_template_id: null } : t, 'sources')
  if (!source) return
  const conn = connections.value.find(c => c.id === source.connection_id)
  if (!conn) return showError('sources', '请先保存 OA 服务器连接。')
  if (action === 'verify' && !source.archive_id) return showError('sources', '请先自动识别或手工填写两个 ID。')
  const snapshot = JSON.stringify(t)
  const viewer = auth.user?.id
  const revision = sourceRevision.value
  busy.value = action
  try {
    const result = await invoiceOa.archiveCheck(action, source, revision, conn.base_url)
    if (!alive || viewer !== auth.user?.id || !templates.value.includes(t) || sourceRevision.value !== revision
        || JSON.stringify(t) !== snapshot || !auth.can('sys.invoice_oa')) return
    if (action === 'identify' && result.reason === 'ok') {
      if (!result.archive_id || !result.oa_template_id) return showError('sources', '未取得完整配置，请重新识别。')
      t.archive_id = result.archive_id
      t.oa_template_id = result.oa_template_id
    }
    archiveReceipt.value = { row: t.row, action, result }
  } catch (e) {
    if (alive) showError('sources', message(e))
  } finally {
    if (alive) busy.value = ''
  }
}

async function saveSources() {
  if (busy.value || !state.value || needsReadback.sources) return
  errors.sources = ''
  saved.sources = false
  if (!connections.value.length) return showError('sources', '请先保存至少一台 OA 服务器连接。')
  if (needsReadback.connection) return showError('sources', '请先完成服务器连接的读取核对。')
  if (!templates.value.length) return showError('sources', '请先添加一条公司报销流程来源。')
  const drafts: OaTemplate[] = []
  const seenKeys = new Set<string>()
  for (const draft of templates.value) {
    const source = sourceDraft(draft, 'sources')
    if (!source) return
    const key = `${source.connection_id}::${source.template_code}`
    if (seenKeys.has(key)) {
      return showError('sources', '同一台 OA 服务器下不能重复配置相同的模板编号。')
    }
    seenKeys.add(key)
    drafts.push(source)
  }
  busy.value = 'sources'
  try {
    const expectedBase = connections.value.length === 1 ? connections.value[0].base_url : undefined
    const result = await invoiceOa.saveSources(drafts, sourceRevision.value, expectedBase)
    if (!alive) return
    applySources(result)
    await readback('sources')
  } catch (e) {
    if (alive) showError('sources', message(e))
  } finally {
    if (alive) busy.value = ''
  }
}

async function diagnose(picker?: OaPicker) {
  if (busy.value || !state.value) return
  clearReceipt()
  const querying = picker && 'offset' in picker
  if (querying && !picker.offset) samples.value = null
  if (!selectedSource.value) return showError('diagnose', '请选择要诊断的报销流程来源。')
  const source = sourceDraft(selectedSource.value, 'diagnose')
  if (!source) return
  const conn = connections.value.find(c => c.id === source.connection_id)
  if (!conn) return showError('diagnose', '请先保存该流程对应的 OA 服务器连接。')
  if (conn.base_url.startsWith('http://') && !conn.http_confirmed) {
    return showError('diagnose', '请先在连接区保存该服务器地址的内网 HTTP 传输确认。')
  }
  if (!sample.start || !sample.end || sample.end < sample.start || Date.parse(sample.end) - Date.parse(sample.start) > 92 * 86400000) {
    return showError('diagnose', '请选择样本日期；含首尾最多 93 天。')
  }
  if (picker && (needsReadback.connection || needsReadback.sources)) {
    return showError('diagnose', '请先完成连接和来源的保存回读，再查询报销单。')
  }
  const id = manual.value ? sample.flow.trim() : ''
  if (manual.value && invalidFlowId.value) {
    return showError('diagnose', '请填写 OA 数字流程 ID，而不是报销单号；没有 ID 可留空，只检查列表。')
  }
  const seq = ++diagnosticRequest
  busy.value = 'diagnose'
  reading.value = !!querying
  try {
    const d = await invoiceOa.diagnoseWorkflow(
      conn.id,
      conn.base_url,
      conn.base_url.startsWith('http://') && conn.http_confirmed,
      source,
      { start: sample.start, end: sample.end, ...(id ? { sample_flow_id: id } : {}), ...(picker ? { picker } : {}) },
    )
    if (!alive || seq !== diagnosticRequest) return
    diagnosis.value = d
    if (querying && d.samples) {
      const page = d.samples
      const previous = samples.value
      samples.value = previous && page.revision === previous.revision
        ? { ...page, items: [...previous.items, ...page.items], skipped: previous.skipped + page.skipped }
        : page
    } else if (picker) {
      const issue = d.steps.find(step => ['NO_FLOWS', 'SAMPLE_LIST_CHANGED', 'SAMPLE_NUMBER_CHANGED'].includes(step.code))
      if (issue || d.status === 'failed') samples.value = null
      if (issue) showError('diagnose', reasons[issue.code])
      else if (querying && d.status !== 'failed') showError('diagnose', '未收到可选单据，请核对服务器版本并重试。')
    }
    if (d.status === 'failed') {
      const step = d.steps.find(item => item.status === 'failed')
      const stage = stages.find(item => item.key === step?.key)
      if (stage && step) showError('diagnose', `${stage.title}：${reasons[step.code] || stage.tip}`)
    }
  } catch (e) {
    if (alive && seq === diagnosticRequest) {
      samples.value = null
      showError('diagnose', message(e))
    }
  } finally {
    if (alive) {
      busy.value = ''
      reading.value = false
    }
  }
}

const rows = computed(() => stages.map(s => ({ ...s, result: diagnosis.value?.steps.find(r => r.key === s.key) })))
</script>

<template>
  <div ref="root" class="oa">
    <h1 class="entry-title">发票与 OA</h1>
    <p class="entry-lede">支持配置多台 OA 服务器、多家公司及同公司新旧报销流程，选单核验后按流程开启同步。</p>
    <SiCardSkeleton v-if="loading" :count="2" />
    <SiNotice v-else-if="loadError" type="error" title="未能读取配置" :description="loadError">
      <template #actions><el-button @click="load">重新读取</el-button></template>
    </SiNotice>
    <template v-else-if="state">
      <nav aria-label="OA 设置步骤" class="area-nav">
        <button v-for="(item, index) in navigation" :key="item.key" type="button"
          :aria-pressed="area === item.key" :aria-label="item.label" :disabled="!!busy" @click="openArea(item.key)">
          <span class="nav-index">{{ index + 1 }}</span>
          <span>{{ item.label }}<small>{{ summary(item.key) }}</small></span>
        </button>
      </nav>

      <el-form v-if="area !== 'sync'" :disabled="!!busy" label-position="left" label-width="164px" @submit.prevent>
        <!-- 步骤 1：多 OA 服务器连接（统一折叠摘要卡片） -->
        <SettingSection v-if="area === 'connection'" title="OA 服务器连接"
          description="致远 OA 只读通道。已保存的服务器自动收起为摘要卡片，点击「编辑」即可展开调整。">
          <template #actions>
            <el-button type="primary" plain @click="startNewConnection">+ 添加 OA 服务器</el-button>
          </template>

          <div class="oa-cards" role="list">
            <article v-for="c in connections" :key="c.id" class="oa-card"
              :class="{ expanded: connEditing === c.id }" role="listitem">
              <div class="oa-card-stripe" :class="c.enabled ? 'is-enabled' : 'is-disabled'" />
              <div class="oa-card-body">
                <header class="oa-card-head">
                  <div class="oa-card-summary">
                    <div class="oa-card-title-row">
                      <strong>{{ c.name || c.base_url }}</strong>
                      <SiBadge :tone="c.enabled ? 'ok' : 'neutral'">{{ c.enabled ? '已启用' : '已停用' }}</SiBadge>
                      <SiBadge v-if="c.base_url.startsWith('http://')" :tone="c.http_confirmed ? 'warn' : 'danger'">
                        {{ c.http_confirmed ? 'HTTP 已确认' : '待确认 HTTP' }}
                      </SiBadge>
                    </div>
                    <p class="oa-card-meta">
                      <span class="mono">{{ c.base_url }}</span> · REST {{ c.rest_username }} · 绑定 {{ c.login_name }} · {{ c.template_count }} 条流程
                    </p>
                  </div>
                  <div class="oa-card-actions">
                    <el-button v-if="connEditing === c.id" size="small" @click="collapseConnection">收起</el-button>
                    <el-button v-else size="small" @click="editConnection(c)">编辑</el-button>
                    <el-popconfirm v-if="!c.in_use && c.template_count === 0" title="确认删除此 OA 服务器连接？" width="280"
                      confirm-button-text="确认删除" cancel-button-text="取消" @confirm="removeConnection(c)">
                      <template #reference><el-button text size="small" type="danger">删除</el-button></template>
                    </el-popconfirm>
                  </div>
                </header>

                <div v-if="connEditing === c.id" class="oa-card-form">
                  <div class="pair">
                    <el-form-item label="服务器名称"><template #label><OaParameterHelp label="服务器名称" /></template>
                      <el-input v-model="form.name" maxlength="128" placeholder="如：总部致远 OA、子公司 OA（选填）" autocomplete="off" />
                    </el-form-item>
                    <el-form-item label="OA 基础地址"><template #label><OaParameterHelp label="OA 基础地址" /></template>
                      <el-input v-model="form.base_url" maxlength="500" placeholder="含协议、端口和 /seeyon" autocomplete="off" @blur="checkAddress" />
                      <p v-if="addressCheck" class="hint" role="status" data-oa-address>{{ addressMessages[addressCheck] }}</p>
                      <p v-else class="hint">商衡服务器部署配置需放行此地址（多台用逗号分隔）。</p>
                    </el-form-item>
                    <el-form-item label="REST 账号"><template #label><OaParameterHelp label="REST 账号" /></template><el-input v-model="form.rest_username" maxlength="128" autocomplete="off" /></el-form-item>
                    <el-form-item label="REST 密码"><template #label><OaParameterHelp label="REST 密码" /></template><el-input v-model="password" type="password" autocomplete="new-password"
                      :placeholder="reuse ? '已设置；留空沿用现有密码' : '输入专用 REST 账号密码'" /></el-form-item>
                    <el-form-item label="绑定人员"><template #label><OaParameterHelp label="绑定人员" /></template>
                      <el-input v-model="form.login_name" maxlength="128" autocomplete="off" />
                      <p class="hint">填写专用只读 OA 人员登录名，不是人员密码。</p>
                    </el-form-item>
                    <el-form-item label="启用连接"><template #label><OaParameterHelp label="启用连接" /></template><el-switch v-model="form.enabled" aria-label="启用连接" /></el-form-item>
                  </div>
                  <el-form-item v-if="isHttp" label="明文传输">
                    <el-checkbox v-model="form.allow_http">已获准在受控内网使用 HTTP</el-checkbox>
                    <p class="hint">HTTP 不加密密码和令牌；验证保存后仅对此服务器地址保留确认。</p>
                    <p v-if="hasGrant && form.allow_http" class="hint">已保存此地址的确认，取消勾选可撤回。</p>
                    <p v-if="revokePending" class="hint">当前仍有已保存的确认。撤回会暂停所有来源，不发起连接。</p>
                    <p v-if="revoked" class="hint" role="status">已撤回 HTTP 确认并暂停后台同步。</p>
                  </el-form-item>
                  <p v-if="connectionDirty" class="hint">更改凭据或恢复连接后，需在「同步进度」重新确认恢复。</p>
                  <div class="oa-card-foot">
                    <el-button size="small" @click="collapseConnection">取消</el-button>
                    <el-button size="small" :loading="busy === 'test'" @click="testConnection">测试只读连接</el-button>
                    <el-popconfirm v-if="revokePending" title="撤回此地址的 HTTP 确认并暂停全部后台同步？" width="300"
                      confirm-button-text="确认撤回" cancel-button-text="取消" @confirm="revokeHttp">
                      <template #reference><el-button size="small" :loading="busy === 'connection'">撤回并暂停同步</el-button></template>
                    </el-popconfirm>
                    <el-button v-else class="pilot-primary" type="primary" size="small" :loading="busy === 'connection'"
                      :disabled="needsReadback.connection" @click="saveConnection">
                      保存并验证连接
                    </el-button>
                  </div>
                </div>
              </div>
            </article>

            <!-- 新建服务器卡片 -->
            <article v-if="connEditing === 'new'" class="oa-card expanded" role="listitem">
              <div class="oa-card-stripe is-draft" />
              <div class="oa-card-body">
                <header class="oa-card-head">
                  <div class="oa-card-summary">
                    <div class="oa-card-title-row">
                      <strong>{{ form.name.trim() || form.base_url.trim() || '新增 OA 服务器连接' }}</strong>
                      <SiBadge tone="warn">待保存</SiBadge>
                    </div>
                    <p class="oa-card-meta">填写致远 OA 只读连接信息并验证后将自动收起为摘要卡片。</p>
                  </div>
                  <div class="oa-card-actions">
                    <el-button v-if="connections.length" size="small" @click="collapseConnection">取消</el-button>
                  </div>
                </header>
                <div class="oa-card-form">
                  <div class="pair">
                    <el-form-item label="服务器名称"><template #label><OaParameterHelp label="服务器名称" /></template>
                      <el-input v-model="form.name" maxlength="128" placeholder="如：总部致远 OA、子公司 OA（选填）" autocomplete="off" />
                    </el-form-item>
                    <el-form-item label="OA 基础地址"><template #label><OaParameterHelp label="OA 基础地址" /></template>
                      <el-input v-model="form.base_url" maxlength="500" placeholder="含协议、端口和 /seeyon" autocomplete="off" @blur="checkAddress" />
                      <p v-if="addressCheck" class="hint" role="status" data-oa-address>{{ addressMessages[addressCheck] }}</p>
                      <p v-else class="hint">商衡服务器部署配置需放行此地址（多台用逗号分隔）。</p>
                    </el-form-item>
                    <el-form-item label="REST 账号"><template #label><OaParameterHelp label="REST 账号" /></template><el-input v-model="form.rest_username" maxlength="128" autocomplete="off" /></el-form-item>
                    <el-form-item label="REST 密码"><template #label><OaParameterHelp label="REST 密码" /></template><el-input v-model="password" type="password" autocomplete="new-password" placeholder="输入专用 REST 账号密码" /></el-form-item>
                    <el-form-item label="绑定人员"><template #label><OaParameterHelp label="绑定人员" /></template>
                      <el-input v-model="form.login_name" maxlength="128" autocomplete="off" />
                      <p class="hint">填写专用只读 OA 人员登录名，不是人员密码。</p>
                    </el-form-item>
                    <el-form-item label="启用连接"><template #label><OaParameterHelp label="启用连接" /></template><el-switch v-model="form.enabled" aria-label="启用连接" /></el-form-item>
                  </div>
                  <el-form-item v-if="isHttp" label="明文传输">
                    <el-checkbox v-model="form.allow_http">已获准在受控内网使用 HTTP</el-checkbox>
                    <p class="hint">HTTP 不加密密码和令牌；验证保存后仅对此服务器地址保留确认。</p>
                  </el-form-item>
                  <div class="oa-card-foot">
                    <el-button v-if="connections.length" size="small" @click="collapseConnection">取消</el-button>
                    <el-button size="small" :loading="busy === 'test'" @click="testConnection">测试只读连接</el-button>
                    <el-button class="pilot-primary" type="primary" size="small" :loading="busy === 'connection'"
                      :disabled="needsReadback.connection" @click="saveConnection">
                      添加并验证服务器
                    </el-button>
                  </div>
                </div>
              </div>
            </article>
          </div>

          <div class="oa-action">
            <SiNotice v-if="errors.test" data-oa-feedback="test" type="error" title="只读连接测试未通过" :description="errors.test" />
            <SiNotice v-else-if="tested" type="success" title="只读连接已验证"
              description="REST 登录和绑定人员登录均已通过。测试不保存配置。" />
            <SiNotice v-if="saved.connection" type="success" title="OA 连接已验证并保存" description="已自动收起为摘要卡片，没有更改来源流程或启动后台同步。" />
            <SiNotice v-if="errors.connection" data-oa-feedback="connection"
              :type="needsReadback.connection ? 'warning' : 'error'"
              :title="needsReadback.connection ? '已保存，待核对' : '连接未保存'" :description="errors.connection">
              <template v-if="needsReadback.connection" #actions>
                <el-button @click="retryReadback('connection')">重新读取连接</el-button>
              </template>
            </SiNotice>
            <div class="oa-action-controls oa-step-bar">
              <span class="hint">已保存的服务器默认收起，保持页面清爽；点击任意卡片的「编辑」即可展开。</span>
              <el-button v-if="connections.length && !needsReadback.connection && !revokePending"
                text @click="openArea('sources')">下一步：公司与流程 →</el-button>
            </div>
          </div>
        </SettingSection>

        <!-- 步骤 2：公司与流程来源（统一折叠摘要卡片，支持多公司 + 同公司新旧多流程） -->
        <SettingSection v-else-if="area === 'sources'" title="公司与流程来源"
          description="不限公司数量，同公司可挂接新旧多个报销流程。已保存流程默认收起，点击「编辑」展开修改。">
          <template #actions>
            <el-button v-if="templates.length < 30" type="primary" plain @click="add()">+ 添加公司 / 流程</el-button>
          </template>
          <el-button v-if="!connections.length || needsReadback.connection" text @click="openArea('connection')">先配置 OA 服务器连接</el-button>
          <p v-if="!templates.length" class="empty-line">还未配置流程来源。点击右上角「+ 添加公司 / 流程」录入公司与报销模板编号。</p>

          <div v-if="templates.length" class="oa-cards" role="list">
            <article v-for="(t, index) in templates" :key="t.row" class="oa-card"
              :class="{ expanded: expandedTplRow === t.row }" role="listitem" @focusin="sample.row = t.row">
              <div class="oa-card-stripe" :class="!t.existing ? 'is-draft' : t.enabled ? 'is-enabled' : 'is-disabled'" />
              <div class="oa-card-body">
                <header class="oa-card-head">
                  <div class="oa-card-summary">
                    <div class="oa-card-title-row">
                      <strong>{{ t.company.trim() || `新流程来源 ${index + 1}` }}</strong>
                      <span v-if="(t.flow_name || '').trim()" class="flow-sub">· {{ (t.flow_name || '').trim() }}</span>
                      <SiBadge v-if="!t.existing" tone="warn">待保存</SiBadge>
                      <SiBadge :tone="t.enabled ? 'ok' : 'neutral'">{{ t.enabled ? '已启用' : '已停用' }}</SiBadge>
                      <SiBadge v-if="t.in_use" tone="neutral">已同步锁定</SiBadge>
                    </div>
                    <p class="oa-card-meta">
                      模板 <code class="mono">{{ t.template_code.trim() || '未填写' }}</code> · 服务器：{{ serverLabel(t.connection_id) }} · {{ hasCustomFields(t) ? '自定义表单字段' : '默认表单字段' }}
                    </p>
                  </div>
                  <div class="oa-card-actions">
                    <el-button v-if="t.company.trim() && templates.length < 30" text size="small"
                      @click="add(undefined, t.company.trim())">+ 追加流程</el-button>
                    <el-button v-if="expandedTplRow === t.row" size="small" @click="expandedTplRow = null">收起</el-button>
                    <el-button v-else size="small" @click="expandedTplRow = t.row">编辑</el-button>
                    <el-button v-if="!t.in_use" text size="small" type="danger" @click="removeTemplate(index)">移除</el-button>
                  </div>
                </header>

                <div v-if="expandedTplRow === t.row" class="oa-card-form">
                  <div class="pair">
                    <el-form-item label="所属 OA 服务器"><template #label><OaParameterHelp label="所属 OA 服务器" /></template>
                      <el-select v-model="t.connection_id" :disabled="!!t.in_use" placeholder="选择 OA 服务器">
                        <el-option v-for="c in connections" :key="c.id" :value="c.id" :label="c.name ? `${c.name}（${c.base_url}）` : c.base_url" />
                      </el-select>
                    </el-form-item>
                    <el-form-item label="公司名称"><template #label><OaParameterHelp label="公司名称" /></template>
                      <el-input v-model="t.company" :disabled="!!t.in_use" maxlength="128" placeholder="输入公司全称（同名公司可配多个流程）" />
                    </el-form-item>
                    <el-form-item label="流程名称"><template #label><OaParameterHelp label="流程名称" /></template>
                      <el-input v-model="t.flow_name" maxlength="128" placeholder="如：费用报销（旧版）、费用报销（2025新版）" />
                    </el-form-item>
                    <el-form-item label="OA 模板编号"><template #label><OaParameterHelp label="OA 模板编号" /></template>
                      <el-input v-model="t.template_code" :disabled="!!t.in_use" maxlength="20" autocomplete="off" />
                    </el-form-item>
                  </div>
                  <div class="tpl-switch-row">
                    <el-form-item label="启用来源"><template #label><OaParameterHelp label="启用来源" /></template><el-switch v-model="t.enabled" aria-label="启用来源" /></el-form-item>
                  </div>
                  <div class="pair">
                    <el-form-item label="预归档目录 ID"><template #label><OaParameterHelp label="预归档目录 ID" /></template>
                      <el-input v-model="t.archive_id" maxlength="33" autocomplete="off" placeholder="选填，取自费用报销文件夹属性" />
                    </el-form-item>
                    <el-form-item label="OA 内部模板 ID"><template #label><OaParameterHelp label="OA 内部模板 ID" /></template>
                      <el-input v-model="t.oa_template_id" maxlength="33" autocomplete="off" placeholder="与目录配套的流程模板 ID" />
                    </el-form-item>
                  </div>
                  <div>
                    <div class="tpl-switch-row">
                      <el-button :disabled="!t.id || needsReadback.connection || needsReadback.sources"
                        @click="checkArchive(t, 'identify')">{{ busy === 'identify' ? '正在识别配置' : '自动识别配置' }}</el-button>
                      <el-button :disabled="!t.id || needsReadback.connection || needsReadback.sources"
                        @click="checkArchive(t, 'verify')">{{ busy === 'verify' ? '正在只读验证' : '只读验证' }}</el-button>
                    </div>
                    <p class="hint" v-if="!t.id">新流程请先保存公司与流程，再展开编辑进行识别或验证。</p>
                    <p class="hint" v-else>识别成功会替换上方两项草稿。验证只在内存中读取一份附件。两项操作均不保存、不启动同步。</p>
                    <div v-if="archiveReceipt?.row === t.row" aria-live="polite">
                      <SiNotice :type="archiveReceipt.result.reason === 'ok' ? 'success' : 'warning'"
                        :title="archiveReceipt.result.reason === 'ok'
                          ? archiveReceipt.action === 'identify' ? '已识别配置，请核对并只读验证' : '在途样本及附件读取通过'
                          : archiveReceipt.action === 'identify' ? '未回填配置' : '只读验证未完成'"
                        :description="archiveReasons[archiveReceipt.result.reason] || (archiveReceipt.action === 'identify'
                          ? '已核对 ' + archiveReceipt.result.samples + ' 张历史单及目录中的模板。确认后请保存公司与流程。'
                          : '仅验证当前样本和附件格式，不代表全部单据已收录。')" />
                      <ol class="steps" aria-label="在途配置检查结果">
                        <li v-for="(key, n) in (archiveReceipt.action === 'identify'
                          ? ['history', 'directory', 'template'] : ['directory', 'template', 'form', 'control', 'download'])" :key="key">
                          <span class="number">{{ n + 1 }}</span><span class="step-name">{{ archiveSteps[key] }}</span>
                          <SiBadge :tone="archiveReceipt.result.steps.includes(key) ? 'ok' : 'neutral'">
                            {{ archiveReceipt.result.steps.includes(key) ? '通过' : '未确认' }}
                          </SiBadge>
                        </li>
                      </ol>
                    </div>
                    <p class="hint">两项留空关闭在途监控。修改后需恢复同步。约每 2 分钟查新，每页 100 条并连续翻页。每 5 分钟复查在途单，状态不明时请人工核实。</p>
                    <p v-if="t.in_use" class="hint">已有同步记录，服务器、公司名与模板编号已锁定；可修改流程名称、字段或停用。</p>
                  </div>
                  <details class="adv-details">
                    <summary>调整表单字段和支付标记（高级）</summary>
                    <p class="hint">字段填 OA 表单显示名，留空采用默认。只匹配电子发票控件，不读取所有附件。</p>
                    <div class="pair">
                      <el-form-item v-for="f in fields" :key="f.key" :label="f.label"><template #label><OaParameterHelp :label="f.label" /></template>
                        <el-input v-model="t.field_map[f.key]" :placeholder="state.field_defaults[f.key]" maxlength="128" />
                      </el-form-item>
                      <el-form-item label="已支付标记"><template #label><OaParameterHelp label="已支付标记" /></template><el-input v-model="t.paidText" /></el-form-item>
                      <el-form-item label="未确认支付标记"><template #label><OaParameterHelp label="未确认支付标记" /></template>
                        <el-input v-model="t.unconfirmedText" />
                        <p class="hint">多项用顿号分隔。未识别的状态不算已支付。</p>
                      </el-form-item>
                    </div>
                  </details>
                  <div class="oa-card-foot">
                    <el-button size="small" @click="expandedTplRow = null">收起</el-button>
                    <el-button class="pilot-primary" type="primary" size="small" :loading="busy === 'sources'"
                      :disabled="needsReadback.sources" @click="saveSources">
                      保存公司与流程
                    </el-button>
                  </div>
                </div>
              </div>
            </article>
          </div>

          <p v-if="draftSources && state.templates.length" class="hint">
            有尚未保存的更改；点击「保存公司与流程」将一并生效并自动收起卡片。调整字段或支付标记会重置对应流程的覆盖并暂停同步。
          </p>
          <div class="oa-action">
            <SiNotice v-if="saved.sources" type="success" title="公司与流程已保存" description="已自动收起为摘要卡片，没有更改 OA 凭据或启动后台同步。" />
            <SiNotice v-if="errors.sources" data-oa-feedback="sources"
              :type="needsReadback.sources ? 'warning' : 'error'"
              :title="needsReadback.sources ? '已保存，待核对' : '来源流程未保存'" :description="errors.sources">
              <template v-if="needsReadback.sources" #actions>
                <el-button @click="retryReadback('sources')">重新读取来源</el-button>
              </template>
            </SiNotice>
            <div class="oa-action-controls oa-step-bar">
              <div class="oa-action-controls">
                <el-button v-if="draftSources || expandedTplRow !== null" class="pilot-primary" type="primary"
                  :loading="busy === 'sources'" :disabled="needsReadback.sources" @click="saveSources">
                  保存公司与流程
                </el-button>
                <span v-else class="hint">所有已保存流程默认收起，点击「编辑」或「+ 追加流程」即可展开。</span>
              </div>
              <el-button v-if="state.templates.length && !needsReadback.sources" text
                @click="openArea('diagnose')">下一步：选单验证 →</el-button>
            </div>
          </div>
        </SettingSection>

        <!-- 步骤 3：选单验证 -->
        <SettingSection v-else title="选单验证（只读诊断）"
          description="使用对应 OA 服务器连接，只检查选中的报销流程。不保存草稿，不触发后台同步。">
          <el-button v-if="!connections.length" text @click="openArea('connection')">先配置 OA 服务器连接</el-button>
          <el-button v-else-if="!state.templates.length || !selectedSource" text @click="openArea('sources')">先配置公司与流程</el-button>
          <el-form-item label="待验流程"><template #label><OaParameterHelp label="待验流程" /></template>
            <el-select v-model="sample.row" placeholder="选择要诊断的报销流程">
              <el-option v-for="t in templates.filter(t => t.template_code.trim())" :key="t.row"
                :label="`${t.company}${t.flow_name ? ' · ' + t.flow_name : ''}（${t.template_code} · ${serverLabel(t.connection_id)}）`"
                :value="t.row" />
            </el-select>
          </el-form-item>
          <div class="pair">
            <el-form-item label="样本起始日"><template #label><OaParameterHelp label="样本起始日" /></template><el-date-picker v-model="sample.start" type="date" value-format="YYYY-MM-DD" placeholder="选择起始日" /></el-form-item>
            <el-form-item label="样本结束日"><template #label><OaParameterHelp label="样本结束日" /></template><el-date-picker v-model="sample.end" type="date" value-format="YYYY-MM-DD" placeholder="选择结束日" /></el-form-item>
          </div>
          <div class="oa-action">
            <div class="oa-action-controls">
              <el-button v-if="!manual" :type="samples ? 'default' : 'primary'" @click="diagnose({ offset: 0 })">
                {{ reading ? '正在读取报销单…' : samples ? '重新查询' : '查询已结束报销单' }}
              </el-button>
              <el-button text @click="manual = !manual; sample.flow = ''">
                {{ manual ? '返回按报销单号选取' : '仅查列表或手填流程 ID' }}
              </el-button>
            </div>
            <template v-if="manual">
              <el-form-item label="OA 数字流程 ID" :error="invalidFlowId ? '仅支持 1 至 32 位数字，可带负号；不是报销单号。' : undefined"><template #label><OaParameterHelp label="OA 数字流程 ID" /></template>
                <el-input v-model="sample.flow" type="text" maxlength="33" autocomplete="off" placeholder="选填，仅限获授权样本" />
                <p class="hint">留空只检查已结束流程列表，不读取单号、详情或附件。</p>
              </el-form-item>
              <div class="oa-action-controls">
                <el-button :disabled="!!busy" @click="diagnose()">{{ busy === 'diagnose' ? '正在从服务器诊断…' : '诊断所选流程' }}</el-button>
              </div>
            </template>
            <InvoiceOaSamples v-else-if="samples" :page="samples" :busy="!!busy" :checking="busy === 'diagnose' && !reading"
              @request="diagnose" @change="clearSelectionReceipt" />
            <p v-else class="hint">从已保存的流程按日期读取报销单号，每次最多 10 条。选单后再验证详情和附件。</p>
            <SiNotice v-if="errors.diagnose" data-oa-feedback="diagnose" type="error" title="流程诊断未完成" :description="errors.diagnose" />
          </div>
          <ol v-if="diagnosis" class="steps" aria-label="八步诊断结果" aria-live="polite">
            <li v-for="(r, i) in rows" :key="r.key">
              <span class="number">{{ i + 1 }}</span>
              <span class="step-name">
                {{ r.title }}
                <small v-if="samples && r.result?.code === 'SAMPLE_NOT_SELECTED'">请在上方选择一张报销单后验证。</small>
                <small v-else-if="r.result && reasons[r.result.code]">{{ reasons[r.result.code] }}</small>
                <small v-else-if="r.result?.status === 'failed'">{{ r.tip }}</small>
              </span>
              <span v-if="r.result?.count != null" class="count">{{ r.result.count }} 项</span>
              <SiBadge :tone="r.result?.status === 'passed' ? 'ok' : r.result?.status === 'failed' ? 'danger' : 'neutral'">
                {{ r.result ? stepLabel[r.result.status] : diagnosis ? '未验证' : '未检测' }}
              </SiBadge>
            </li>
          </ol>
          <el-button v-if="diagnosis?.status === 'passed'" @click="showPolicy">下一步：查看同步策略</el-button>
          <p class="hint">诊断只验证本次所选样本，不代表历史同步已覆盖。</p>
        </SettingSection>
      </el-form>

      <InvoiceSyncPanel v-show="area === 'sync'" ref="panel" :revision="syncRevision" class="sync-panel"
        @setup="openArea" @verify="openArea('diagnose', $event)"
        :connection-pending="!!busy || draftSources || revokePending || needsReadback.connection || needsReadback.sources" />
    </template>
  </div>
</template>

<style scoped>
.sync-panel { margin-top: 4px; }
.oa .entry-lede { margin-bottom: 12px; }
.oa :deep(.setting-section) { padding: 16px 20px; }
.oa :deep(.setting-section > .grid) { gap: 12px; }
.oa { color: var(--si-ink-1); container-type: inline-size; }
.area-nav, .pair { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 16px; }
.area-nav { grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 4px; padding: 4px; margin-bottom: 16px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-surface-2); }
.area-nav button { display: flex; text-align: left; align-items: center; gap: 10px; padding: 8px 12px; border-radius: var(--si-radius-control); border: 1px solid transparent; color: var(--si-ink-2); background: transparent; cursor: pointer; font: var(--si-font-h4); }
.area-nav button:not(:disabled):hover { background: var(--si-surface-1); }
.area-nav button:focus-visible { outline: 2px solid var(--si-focus); }
.area-nav button[aria-pressed=true] { color: var(--si-brand); background: var(--si-surface-1); border-color: var(--si-hair); box-shadow: var(--si-shadow-1); }
.area-nav small { display: block; font: var(--si-font-meta); color: var(--si-ink-3); }
.nav-index { font: var(--si-font-meta); font-variant-numeric: tabular-nums; }
.oa-cards { display: grid; gap: 10px; }
.oa-card { display: flex; align-items: stretch; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-surface-1); overflow: hidden; transition: border-color 180ms ease, box-shadow 180ms ease; }
.oa-card:hover { border-color: var(--si-hair-strong); }
.oa-card.expanded { border-color: var(--si-brand); box-shadow: var(--si-shadow-1); }
.oa-card-stripe { width: 4px; flex: none; }
.oa-card-stripe.is-enabled { background: var(--si-ok); }
.oa-card-stripe.is-disabled { background: var(--si-hair-strong); }
.oa-card-stripe.is-draft { background: var(--si-brand); }
.oa-card-body { flex: 1; min-width: 0; padding: 14px 16px; display: grid; gap: 12px; }
.oa-card-head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px 14px; }
.oa-card-summary { min-width: 0; display: grid; gap: 4px; }
.oa-card-title-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.oa-card-title-row strong { font: var(--si-font-body); font-weight: 600; color: var(--si-ink-1); }
.flow-sub { font: var(--si-font-meta); color: var(--si-ink-2); }
.oa-card-meta { margin: 0; font: var(--si-font-meta); color: var(--si-ink-3); overflow-wrap: anywhere; }
.mono { font-family: var(--si-font-mono); color: var(--si-ink-2); }
.oa-card-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; flex: none; }
.oa-card-actions :deep(.el-button) { margin: 0; }
.oa-card-form { padding-top: 12px; border-top: 1px solid var(--si-hair-faint); display: grid; gap: 8px; }
.oa-card-foot { display: flex; align-items: center; justify-content: flex-end; flex-wrap: wrap; gap: 8px; padding-top: 10px; border-top: 1px solid var(--si-hair-faint); }
.oa-card-foot :deep(.el-button) { margin: 0; }
.tpl-switch-row { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 16px; }
.adv-details { border: 1px solid var(--si-hair-faint); border-radius: var(--si-radius-control); background: var(--si-card-2); padding: 10px 12px; }
.oa-step-bar { justify-content: space-between; }
.pair { align-items: start; }
@container (max-width: 760px) {
  .pair { grid-template-columns: 1fr; }
  .area-nav { grid-template-columns: 1fr 1fr; }
}
.oa :deep(.el-form-item) { margin-bottom: 12px; }
.oa :deep(.el-form-item__content) { min-width: 0; }
.oa :deep(.el-date-editor.el-input) { max-width: 100%; }
.oa :deep(.el-input), .oa :deep(.el-select) { max-width: min(380px, 100%); }
.hint, .empty-line { font: var(--si-font-meta); color: var(--si-ink-3); overflow-wrap: anywhere; }
p.hint { flex-basis: 100%; margin: 4px 0; }
.tpl { padding: 16px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-card-2); }
.tpl header, .oa-action-controls, .tpl-head-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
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
.steps { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 24px; list-style: none; padding: 0; margin: 16px 0 8px; }
.steps li { display: grid; grid-template-columns: 24px minmax(0, 1fr) auto auto; align-items: start; gap: 8px; padding: 8px 0; border-top: 1px solid var(--si-hair-faint); }
.number, .count { font: var(--si-font-meta); font-variant-numeric: tabular-nums; color: var(--si-ink-3); }
.steps :deep(.si-badge) { grid-column: 4; justify-self: end; }
.step-name { min-width: 0; font: var(--si-font-body); overflow-wrap: anywhere; }
.step-name small { display: block; font: var(--si-font-body); color: var(--si-warn-ink); }
@container (max-width: 760px) { .steps { grid-template-columns: 1fr; } }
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
