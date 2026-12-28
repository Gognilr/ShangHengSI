<script setup lang="ts">
import SiNotice from '@/components/ui/SiNotice.vue'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Check, ChevronDown, FileSearch, FolderOpen, Plus, RotateCcw, Sparkles } from '@lucide/vue'
import { ApiError } from '@/api/http'
import { sharedContentApi } from '@/api/sharedContent'
import {
  bidApi, bidGroupLabel, bidMethodLabel, bidParamLabel, bidSourceLabel,
  type BidGroup, type BidLoc, type BidMethod, type BidParam, type BidRequirement, type BidRequirements,
} from '@/api/bid'
import RowMore from '@/components/RowMore.vue'
import SiSegmented from '@/components/ui/SiSegmented.vue'
import BidStatus from './BidStatus.vue'
import BidSentDrawer from './BidSentDrawer.vue'
import BidTenderText from './BidTenderText.vue'
import BidInvitees from './BidInvitees.vue'

/** 招标文件与条款抽屉（V35-F-05）：受邀单位、条款清单与完整性计数（V35-E-01：关键参数撤下，★ / 否决条款上带比对参数）。快捷键：J / K 上下、X 停用、E 改文字。 */
const props = defineProps<{
  projectId: string; policy: 'ai' | 'local_only'; disabled: boolean; confirmBlock: string; tenderKey: string
  tenderCount: number; tenderLimit: number; tenderPending: number
}>()
const emit = defineEmits<{ changed: []; confirmed: [] }>()

const data = ref<BidRequirements>(), error = ref(''), saving = ref(false), reading = ref(true)
const sharing = ref<string | null>(null)
const paramEdit = ref<string | null>(null), paramDraft = ref<BidParam>({})
const view = ref<'original' | 'ai'>('original'), focus = ref<BidLoc | null>(null)
const sourceOpen = ref(false), sourcePanel = ref<HTMLElement>()
const sourceTrigger = ref<HTMLButtonElement>()
const current = ref<string | null>(null), editing = ref<string | null>(null), draft = ref('')
const sentOpen = ref(false), assistPanel = ref<HTMLElement>()
const adding = ref<{ group: BidGroup; text: string; method: BidMethod; locs: BidLoc[] } | null>(null)
const showMissing = ref<'star' | 'veto' | null>(null)
let timer: ReturnType<typeof setTimeout> | undefined, generation = 0

const groupOrder: BidGroup[] = ['veto', 'substantive', 'qualification', 'pricing', 'validity', 'signing', 'general', 'format']
const grouped = computed(() => groupOrder.map(g => ({ group: g, items: (data.value?.items ?? []).filter(i => i.group === g) })).filter(g => g.items.length))
const flat = computed(() => grouped.value.flatMap(g => g.items))
const covered = computed(() => (data.value?.items ?? []).filter(i => i.enabled).flatMap(i => i.locs))
const extracting = computed(() => data.value?.extract_state === 'redacting' || data.value?.extract_state === 'extracting')
const locked = computed(() => props.disabled || saving.value || extracting.value)
const canConfirm = computed(() => !locked.value && !reading.value && !props.confirmBlock && !!data.value?.extracted)
const confirmHint = computed(() => props.confirmBlock || (reading.value ? '正在读取条款清单…'
  : !data.value?.extracted ? '请先生成条款清单。' : saving.value ? '正在保存，请稍候。'
  : extracting.value ? '模型补充未结束，请稍候。' : props.disabled ? '当前不能确认清单。' : ''))
const missingCount = computed(() => (['star', 'veto'] as const).reduce((count, type) => {
  const row = data.value?.counts[type]
  return count + (row ? Math.max(0, row.total - row.covered) : 0)
}, 0))
const viewOptions: { label: string; value: 'original' | 'ai' }[] = [{ label: '原文', value: 'original' }, { label: 'AI 视野', value: 'ai' }]
function accept(d: BidRequirements) {
  data.value = d
  reading.value = false
  if (timer) clearTimeout(timer)
  timer = extracting.value ? setTimeout(() => void load(), 2000) : undefined
  if (d.extract_state !== 'awaiting' && view.value === 'ai') view.value = 'original'
}
async function load() {
  const g = generation
  try { const d = await bidApi.requirements(props.projectId); if (g === generation) accept(d) }
  catch (e) {
    if (g !== generation) return
    reading.value = true
    error.value = e instanceof ApiError ? e.message : '条款清单读取失败'
    if (timer) clearTimeout(timer)
    timer = setTimeout(() => void load(), 3000)
  }
}
watch(() => [props.projectId, props.tenderKey], () => {
  generation++
  reading.value = true
  if (timer) clearTimeout(timer)
  void load()
}, { immediate: true })
onBeforeUnmount(() => { generation++; if (timer) clearTimeout(timer) })

async function act(action: () => Promise<BidRequirements>) {
  if (locked.value) return false
  saving.value = true; error.value = ''
  const g = ++generation
  try {
    const next = await action()
    if (g !== generation) return false
    accept(next); emit('changed'); return true
  }
  catch (e) { if (g === generation) error.value = e instanceof ApiError ? e.message : '操作失败，请重试'; return false }
  finally { saving.value = false }
}

// 乐观更新：开关与检查方式立即生效，失败时由重新读取回滚
async function patch(item: BidRequirement, body: Partial<Pick<BidRequirement, 'group' | 'text' | 'method' | 'enabled' | 'param'>>) {
  Object.assign(item, body)
  if (!await act(() => bidApi.patchRequirement(props.projectId, item.id, body))) void load()
}
// ★ / 否决条款的比对参数：显示在条款下，可改（空即不比对）
function paramText(item: BidRequirement) {
  const parts = Object.entries(item.param ?? {}).map(([k, v]) => `${bidParamLabel[k] ?? k} ${v ?? '未写明'}`)
  return parts.join(' · ')
}
function startParam(item: BidRequirement) { if (!locked.value) { paramEdit.value = item.id; paramDraft.value = { ...(item.param ?? {}) } } }
async function saveParam(item: BidRequirement) {
  const body = Object.fromEntries(Object.entries(paramDraft.value).map(([k, v]) => [k, v === '' ? null : v]))
  paramEdit.value = null
  if (!await act(() => bidApi.patchRequirement(props.projectId, item.id, { param: body }))) void load()
}
function startEdit(item: BidRequirement) { if (!locked.value) { editing.value = item.id; draft.value = item.text } }
async function saveEdit(item: BidRequirement) {
  const text = draft.value.trim()
  editing.value = null
  if (text && text !== item.text) await patch(item, { text })
}
async function remove(item: BidRequirement) { await act(() => bidApi.removeRequirement(props.projectId, item.id)) }

async function changeSharing(item: BidRequirement) {
  if (sharing.value) return
  sharing.value = item.id
  try {
    const { active } = await sharedContentApi.bid(props.projectId, item.id, !item.shared)
    const current = data.value?.items.find(row => row.id === item.id)
    if (current) current.shared = active
    ElMessage.success(active ? '已沉淀为公司补充要求' : '已撤回沉淀')
  } catch (e) { ElMessage.error(e instanceof ApiError ? e.message : '操作失败，请重试') }
  finally { sharing.value = null }
}
// 划选加入时按关键词猜分组（与后端规则一致），用户可改
function guessGroup(text: string): BidGroup {
  if (/否决|废标|无效投标|投标无效|不予受理|拒收/.test(text)) return 'veto'
  if (/★|▲/.test(text)) return 'substantive'
  if (/报价|投标价|限价|价格|总价|单价|含税|币种|控制价/.test(text)) return 'pricing'
  if (/有效期|保证金|保函/.test(text)) return 'validity'
  if (/盖章|签字|签章|公章|授权委托|签名|骑缝/.test(text)) return 'signing'
  if (/资质|资格|营业执照|业绩|许可证|认证|信誉|财务|社保|联合体|注册资本|失信/.test(text)) return 'qualification'
  return 'general'
}
function startAdd(loc?: BidLoc, text = '') { adding.value = { group: guessGroup(text), text, method: props.policy === 'ai' ? 'model' : 'manual', locs: loc ? [loc] : [] } }
async function saveAdd() {
  if (!adding.value?.text.trim()) return
  const body = { ...adding.value, text: adding.value.text.trim() }
  if (await act(() => bidApi.addRequirement(props.projectId, body))) adding.value = null
}
async function reextract() {
  try { await ElMessageBox.confirm('按当前招标文件重新抽取：手工加入的条款保留，其余（含模型补充与修改过的行）重建。', '重新抽取条款清单', { confirmButtonText: '重新抽取', cancelButtonText: '取消' }) }
  catch { return }
  await act(() => bidApi.reextract(props.projectId))
}
async function assist(action: 'start' | 'confirm' | 'cancel') {
  if (await act(() => bidApi.assist(props.projectId, action)) && action === 'confirm') view.value = 'original'
}
async function saveInvitees(names: string[]) { await act(() => bidApi.invitees(props.projectId, names)) }
async function confirmList() {
  if (!canConfirm.value) return
  if (await act(() => bidApi.confirm(props.projectId))) emit('confirmed')
}

function locate(item: BidRequirement) {
  current.value = item.id
  if (sourceOpen.value && view.value === 'original') focus.value = item.locs[0] ? { ...item.locs[0] } : null
}
async function openSource(loc: BidLoc | null = null, event?: Event, tab: 'original' | 'ai' = 'original') {
  if (event?.currentTarget instanceof HTMLButtonElement) sourceTrigger.value = event.currentTarget
  view.value = tab
  focus.value = loc ? { ...loc } : null
  sourceOpen.value = true
  await nextTick()
  sourcePanel.value?.focus({ preventScroll: true })
  sourcePanel.value?.scrollIntoView({ block: 'nearest' })
}
function closeSource() {
  sourceOpen.value = false
  focus.value = null
  if (view.value === 'ai') view.value = 'original'
  if (sourceTrigger.value?.isConnected) sourceTrigger.value.focus()
}
function showClauseSource(item: BidRequirement, event: Event) {
  current.value = item.id
  if (item.locs[0]) void openSource(item.locs[0], event)
}
function pickCanvas(next: 'original' | 'ai') { if (next === 'ai') focus.value = null; view.value = next }
function onKey(event: KeyboardEvent) {
  if (event.ctrlKey || event.metaKey || event.altKey || event.isComposing || editing.value || adding.value
    || (event.target as HTMLElement | null)?.closest('input, textarea, .el-select, [contenteditable="true"]')) return
  const list = flat.value, index = list.findIndex(i => i.id === current.value)
  const key = event.key.toLowerCase()
  if (key === 'j' || key === 'k') {
    const next = list[Math.max(0, Math.min(list.length - 1, index + (key === 'j' ? 1 : -1)))]
    if (next) { locate(next); document.getElementById(`req-${next.id}`)?.focus() }
  } else if (key === 'x' && index >= 0) void patch(list[index]!, { enabled: !list[index]!.enabled })
  else if (key === 'e' && index >= 0) startEdit(list[index]!)
  else return
  event.preventDefault()
}
const countLine = (kind: 'star' | 'veto') => {
  const c = data.value?.counts[kind]
  if (!c) return ''
  const name = kind === 'star' ? '原文 ★' : '含否决字样的句子'
  if (!c.total) return `${name}：未发现`
  return c.covered === c.total ? `${name}共 ${c.total} 处，已全部进入清单` : `${name}共 ${c.total} 处，已进入 ${c.covered}，未进入 ${c.total - c.covered}`
}
const remainingText = computed(() => {
  const r = data.value?.receipt?.remaining
  if (!r) return ''
  const parts = [r.monthly !== null ? `本月剩余 ${r.monthly} 次` : '', r.daily !== null ? `今日个人剩余 ${r.daily} 次` : ''].filter(Boolean)
  return parts.length ? parts.join('，') : '不限次数'
})
const notEnough = computed(() => {
  const r = data.value?.receipt
  return !!r && [r.remaining.monthly, r.remaining.daily].some(v => v !== null && v < r.calls)
})
</script>

<template>
  <div class="reqs" @keydown="onKey">
    <div class="scroll-shell">
      <SiNotice v-if="error" class="alert" :title="error" type="error" @close="error = ''" />
      <SiNotice v-if="confirmBlock" class="alert" :title="confirmBlock" type="warning" />
      <template v-if="data">
        <div v-if="data.extract_state === 'awaiting' || data.extract_state === 'failed' || extracting" class="assist-alert">
          <span>{{ data.extract_state === 'awaiting' ? '模型补充待确认发送' : data.extract_state === 'failed' ? '模型补充未完成' : '模型补充处理中' }}</span>
          <el-button link type="primary" @click="assistPanel?.focus()">查看模型补充</el-button>
        </div>
        <section class="coverage-check" :class="{ 'has-gap': missingCount }" aria-label="条款完整性">
          <strong v-if="missingCount">有 {{ missingCount }} 处原文线索尚未纳入清单</strong>
          <ul class="counter">
            <li v-for="kind in (['star', 'veto'] as const)" :key="kind">
              <Check v-if="data.counts[kind].total > 0 && data.counts[kind].covered === data.counts[kind].total" :size="14" :stroke-width="2" class="ok" aria-hidden="true" />
              <span v-else-if="data.counts[kind].covered < data.counts[kind].total" class="dot warn" aria-hidden="true" />
              <span>{{ countLine(kind) }}</span>
              <button v-if="data.counts[kind].missing.length" type="button" class="link" :aria-expanded="showMissing === kind"
                @click="showMissing = showMissing === kind ? null : kind">{{ showMissing === kind ? '收起' : '查看未纳入' }}</button>
            </li>
          </ul>
          <ul v-if="showMissing" class="missing">
            <li v-for="m in data.counts[showMissing].missing" :key="`${m.file_id}:${m.loc}:${m.start}`">
              <button type="button" class="quote" @click="openSource(m, $event)">{{ m.text }}</button>
              <el-button size="small" text :disabled="locked" @click="startAdd(m, m.text)">加入</el-button>
            </li>
          </ul>
          <details v-if="data.excluded_markers?.length">
            <summary>原文标记另有 {{ data.excluded_markers.length }} 处因格式范本排除</summary>
            <ul class="missing">
              <li v-for="m in data.excluded_markers" :key="`${m.kind}:${m.file_id}:${m.loc}:${m.start}`">
                <button type="button" class="quote" @click="openSource(m, $event)">{{ m.text }}</button>
                <span>{{ m.reason }}</span>
              </li>
            </ul>
          </details>
        </section>
      </template>
      <div class="material-summary">
        <details>
          <summary><FolderOpen :size="16" aria-hidden="true" /><b>招标文件</b><span>{{ tenderCount }} / {{ tenderLimit }} 份</span>
            <span v-if="tenderPending" class="pending-label">{{ tenderPending }} 份未解析完成</span>
            <span v-else-if="tenderCount">{{ tenderCount }} 份已解析</span>
            <ChevronDown :size="14" class="fold-icon" aria-hidden="true" />
          </summary>
          <div class="summary-body"><slot name="tender" /></div>
        </details>
        <details v-if="data">
          <summary><b>受邀投标单位</b><span>{{ data.invitees.length }} 家</span>
            <span v-if="data.invitees.some(i => i.source === 'scan')" class="pending-label">含扫描识别</span>
            <ChevronDown :size="14" class="fold-icon" aria-hidden="true" />
          </summary>
          <div class="summary-body">
            <BidInvitees :items="data.invitees" :edited="data.invitees_edited" :disabled="locked" @save="saveInvitees" @locate="loc => openSource(loc)" />
          </div>
        </details>
      </div>

      <template v-if="data">
        <p v-if="data.tender_changed" class="notice">招标文件有变化（加入或移除了文件）。需要时点“重新抽取”，手工加入的条款会保留。</p>
        <div class="split" :class="{ 'with-source': sourceOpen }">
          <section class="right" aria-labelledby="reqs-title">
            <header class="section-head">
              <h2 id="reqs-title" class="si-overline">核对条款 <span class="num">{{ data.items.filter(i => i.enabled).length }} / {{ data.items.length }} 条启用</span></h2>
              <div class="list-tools">
                <button v-if="!sourceOpen" type="button" class="link" @click="openSource(null, $event)"><FileSearch :size="14" aria-hidden="true" />查看原文</button>
                <el-button size="small" text :disabled="locked" @click="reextract"><RotateCcw :size="14" :stroke-width="1.75" />重新抽取</el-button>
                <el-button size="small" :disabled="locked" @click="startAdd()"><Plus :size="14" :stroke-width="1.75" />添加条款</el-button>
              </div>
            </header>
          <div v-if="adding" class="add-form">
            <el-input v-model="adding.text" type="textarea" :autosize="{ minRows: 2, maxRows: 6 }" maxlength="2000" placeholder="条款文字" aria-label="新条款文字" autofocus />
            <div class="add-row">
              <el-select v-model="adding.group" size="small" aria-label="分组" style="width: 150px"><el-option v-for="g in groupOrder" :key="g" :label="bidGroupLabel[g]" :value="g" /></el-select>
              <el-select v-model="adding.method" size="small" aria-label="检查方式" style="width: 110px"><el-option v-for="(label, m) in bidMethodLabel" :key="m" :label="label" :value="m" :disabled="m === 'model' && policy === 'local_only'" /></el-select>
              <span class="hint">{{ adding.locs.length ? '出处：所选原文' : '无出处' }}</span>
              <el-button size="small" text @click="adding = null">取消</el-button>
              <el-button size="small" type="primary" :disabled="!adding.text.trim() || locked" @click="saveAdd">加入</el-button>
            </div>
          </div>

          <section v-for="g in grouped" :key="g.group" class="group">
            <h3>{{ bidGroupLabel[g.group] }}<span class="num">{{ g.items.filter(i => i.enabled).length }}</span></h3>
            <ul>
              <li v-for="item in g.items" :id="`req-${item.id}`" :key="item.id" tabindex="0" :class="{ off: !item.enabled, current: current === item.id }" @click="locate(item)" @focus="current = item.id">
                <el-switch :model-value="item.enabled" size="small" :disabled="locked" :aria-label="item.enabled ? '停用' : '启用'" @click.stop @update:model-value="(v: string | number | boolean) => patch(item, { enabled: !!v })" />
                <div class="body">
                  <el-input v-if="editing === item.id" v-model="draft" type="textarea" :autosize="{ minRows: 1, maxRows: 6 }" maxlength="2000" autofocus @click.stop @keydown.enter.exact.prevent="saveEdit(item)" @keydown.esc="editing = null" @blur="saveEdit(item)" />
                  <p v-else class="text"><span class="num">{{ item.seq }}.</span> {{ item.text }}</p>
                  <p v-if="item.param_kind && paramEdit !== item.id" class="meta param" @click.stop>
                    <span>比对参数：{{ paramText(item) }}</span>
                    <button type="button" class="link" :disabled="locked" @click="startParam(item)">修改</button>
                  </p>
                  <div v-if="paramEdit === item.id" class="param-edit" @click.stop>
                    <label v-for="(_v, k) in paramDraft" :key="k"><span>{{ bidParamLabel[k] ?? k }}</span>
                      <el-input v-model="paramDraft[k] as string" size="small" maxlength="32" :placeholder="String(k).includes('_from') || String(k).includes('_until') ? '年-月-日' : '未写明'" /></label>
                    <el-button size="small" text @click="paramEdit = null">取消</el-button>
                    <el-button size="small" type="primary" :disabled="locked" @click="saveParam(item)">保存</el-button>
                  </div>
                  <p class="meta">
                    <span :class="['source', item.source]">{{ bidSourceLabel[item.source] }}</span>
                    <span v-if="item.file" class="file" :title="item.file">{{ item.file }}</span>
                    <button v-if="item.locs.length" type="button" class="link" @click.stop="showClauseSource(item, $event)">定位原文</button>
                    <span v-else>无可定位原文</span>
                    <el-select :model-value="item.method" size="small" class="method" :disabled="locked" aria-label="检查方式" @click.stop @update:model-value="(v: BidMethod) => patch(item, { method: v })">
                      <el-option v-for="(label, m) in bidMethodLabel" :key="m" :label="label" :value="m" :disabled="m === 'model' && policy === 'local_only'" />
                    </el-select>
                  </p>
                </div>
                <div class="row-actions" @click.stop>
                  <RowMore :disabled="locked">
                    <el-dropdown-item :disabled="locked" @click="startEdit(item)">修改文字</el-dropdown-item>
                    <el-dropdown-item v-if="(item.shared || item.group !== 'format' && item.source !== 'default') && editing !== item.id"
                      :disabled="saving || sharing !== null" @click="changeSharing(item)">{{ item.shared ? '撤回沉淀' : '沉淀为公司补充要求' }}</el-dropdown-item>
                    <el-dropdown-item class="danger-item" divided :disabled="locked" @click="remove(item)">删除条款</el-dropdown-item>
                  </RowMore>
                </div>
              </li>
            </ul>
          </section>
          <details v-if="data.company_checks?.length" class="company-checks">
            <summary>公司补充要求 · 人工核对（{{ data.company_checks.length }} 项）</summary>
            <ul><li v-for="text in data.company_checks" :key="text">{{ text }}</li></ul>
          </details>
          <details class="key-help"><summary>键盘操作</summary><p class="hint keys">J / K 上下 · X 停用 · E 改文字 · 可在原文中划选后加入清单</p></details>
          </section>
          <aside v-if="sourceOpen" ref="sourcePanel" tabindex="-1" class="source-panel" aria-labelledby="source-title">
            <div class="source-head">
              <h3 id="source-title">{{ view === 'ai' ? 'AI 视野' : '招标原文' }}</h3>
              <SiSegmented v-if="data.extract_state === 'awaiting'" :model-value="view" :options="viewOptions" size="small" ariaLabel="画布视图" @update:model-value="pickCanvas" />
              <el-button size="small" @click="closeSource">收起原文</el-button>
            </div>
            <BidTenderText class="source-content" :project-id="projectId" :view="view" :reload-key="`${tenderKey}:${data.extract_state}`" :focus="focus" :covered="covered" @add="(loc, text) => startAdd(loc, text)" />
          </aside>
        </div>
          <!-- 模型补充（只做抽取，不做判断） -->
          <div v-if="policy === 'ai' || (data.sent_count ?? 0) > 0" ref="assistPanel" class="assist" tabindex="-1">
            <template v-if="policy !== 'ai'">
              <p>本项目当前只做本地检查，存在历史外发或拦截记录。</p>
            </template>
            <template v-else-if="!data.extract_state || data.extract_state === 'failed'">
              <Sparkles :size="16" :stroke-width="1.75" aria-hidden="true" />
              <p>{{ data.extract_state === 'failed' ? `模型补充未完成：${data.extract_error}` : '可让模型在脱敏后的招标文件中归类、补漏（只抽取，不判断）。' }}</p>
              <el-button size="small" :disabled="locked" @click="assist('start')">{{ data.extract_state === 'failed' ? '重新开始' : '让模型补充' }}</el-button>
            </template>
            <template v-else-if="data.extract_state === 'redacting'"><BidStatus tone="run" label="正在本机脱敏招标文件…" /></template>
            <template v-else-if="data.extract_state === 'awaiting' && data.receipt">
              <p>将发送脱敏后的招标文件约 <b class="num">{{ data.receipt.chars }}</b> 字，已在本机保护 <b class="num">{{ data.receipt.protected }}</b> 项；本次 <b class="num">{{ data.receipt.calls }}</b> 次调用（{{ remainingText }}）。不发送：原件、投标文件、文件名。可切到“AI 视野”核对。</p>
              <div class="assist-actions">
                <el-button size="small" text :disabled="locked" @click="assist('cancel')">不发送</el-button>
                <el-button size="small" type="primary" :disabled="locked || notEnough" @click="assist('confirm')">确认并发送</el-button>
              </div>
              <p v-if="notEnough" class="error">剩余调用次数不足，请联系管理员。</p>
            </template>
            <template v-else-if="data.extract_state === 'extracting'"><BidStatus tone="run" label="模型补充中，结果会标为“模型提取 · 请核对”" /></template>
            <template v-else-if="data.extract_state === 'done'"><BidStatus tone="ok" :label="`模型补充已完成，新增 ${data.items.filter(i => i.source === 'model').length} 条，请核对`" /><el-button size="small" text :disabled="locked" @click="assist('cancel')">关闭</el-button></template>
            <el-button v-if="data.extract_state === 'awaiting' && !sourceOpen" size="small" text @click="openSource(null, $event, 'ai')">查看 AI 视野</el-button>
            <el-button v-if="(data.sent_count ?? 0) > 0 || data.extract_state === 'done' || data.extract_state === 'failed'" text size="small" @click="sentOpen = true">查看实际发送内容</el-button>
          </div>

          <BidSentDrawer v-model="sentOpen" :project-id="projectId" />
      </template>
      <p v-else-if="!error" class="hint" role="status">正在读取条款清单…</p>
    </div>
    <footer class="foot">
      <span v-if="confirmHint" class="hint" role="status">{{ confirmHint }}</span>
      <BidStatus v-else-if="data?.stage !== 'preparing'" tone="ok" label="清单已确认，项目待开标；之后仍可修改" />
      <span v-else class="hint">确认后项目进入“待开标”。系统只定位条款，不作否决认定。</span>
      <el-button type="primary" :disabled="!canConfirm" @click="confirmList">{{ data && data.stage !== 'preparing' ? '重新确认' : '确认清单' }}</el-button>
    </footer>
  </div>
</template>

<style scoped>
.reqs { display: flex; flex: 1; min-height: 0; flex-direction: column; }
.scroll-shell { flex: 1; min-height: 0; overflow-y: auto; padding: 14px 18px 16px; container-type: inline-size; }
.alert { margin-bottom: 12px; }
.coverage-check { display: grid; gap: 2px 12px; margin: 0 0 10px; padding: 8px 12px; background: var(--si-surface-2); border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); }
.coverage-check.has-gap { background: var(--si-warn-soft); border-color: var(--si-warn-line); }
.coverage-check strong { color: var(--si-warn-ink); font: var(--si-font-label); }
.material-summary { display: grid; align-items: start; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; margin-bottom: 12px; }
.material-summary details { border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-surface-1); }
.material-summary summary { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; min-height: 38px; padding-inline: 10px; cursor: pointer; list-style: none; }
.material-summary summary::-webkit-details-marker { display: none; }
.material-summary summary span { color: var(--si-ink-3); font: var(--si-font-meta); }
.material-summary summary .pending-label { color: var(--si-warn-ink); }
.fold-icon { margin-inline-start: auto; color: var(--si-ink-3); }
details[open] summary .fold-icon { transform: rotate(180deg); }
.summary-body { padding: 8px 12px; border-top: 1px solid var(--si-hair); }
.summary-body :deep(.invitees) { margin-top: 0; border-top: 0; padding-top: 0; }
.section-head { display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap; gap: 6px 12px; padding: 10px 12px; margin: 0 -12px 8px; border-bottom: 1px solid var(--si-hair); }
.section-head .si-overline { margin: 0; font: var(--si-font-h3); letter-spacing: 0; }
.section-head .num { margin-left: 5px; color: var(--si-ink-3); font: var(--si-font-meta); }
.param-edit { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 8px; margin-top: 6px; }
.param-edit label { display: flex; flex-direction: column; gap: 4px; width: 150px; font: var(--si-font-meta); color: var(--si-ink-3); }
.list-tools { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.list-tools .el-button { margin: 0; }
.list-tools .el-button svg { margin-right: 4px; }
.notice { margin: 0 0 12px; font: var(--si-font-meta); color: var(--si-warn-ink); }
.split { display: grid; align-items: start; grid-template-columns: minmax(0, 1fr); gap: 12px; }
.split.with-source { grid-template-columns: minmax(0, 1.16fr) minmax(0, 1fr); }
.right, .source-panel { min-width: 0; border: 1px solid var(--si-hair); background: var(--si-surface-1); border-radius: var(--si-radius-md); }
.right { padding: 0 12px 8px; }
.source-panel { align-self: start; position: sticky; top: 0; padding: 0 10px; scroll-margin: 8px; }
.source-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 6px; margin: 0 -10px; padding: 8px 10px; border-bottom: 1px solid var(--si-hair); }
.source-head h3 { margin: 0; font: var(--si-font-label); }
.source-content { height: min(50dvh, 480px); min-height: 160px; }
.counter { display: flex; flex-wrap: wrap; gap: 2px 16px; margin: 0; padding: 0; list-style: none; }
.counter li { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; padding: 3px 0; font: var(--si-font-meta); color: var(--si-ink-2); }
.company-checks, .key-help { margin: 6px 0; color: var(--si-ink-2); font: var(--si-font-meta); }
.company-checks ul { margin: 6px 0; padding-left: 1.5em; font: var(--si-font-body); overflow-wrap: anywhere; }
:where(summary, .link, .quote, .group li, .source-panel):focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; }
summary { cursor: pointer; }
.ok { color: var(--si-ok-ink); }
.dot { width: 7px; height: 7px; border-radius: 50%; flex: none; }
.dot.warn { background: var(--si-warn); }
.link { display: inline-flex; align-items: center; gap: 4px; border: 0; background: none; padding: 0; color: var(--si-brand); font: var(--si-font-meta); cursor: pointer; }
.missing { margin: 0; padding: 3px 0 0; list-style: none; }
.missing li { display: flex; align-items: flex-start; gap: 8px; padding: 4px 0; }
.quote { flex: 1; min-width: 0; text-align: left; border: 0; background: none; padding: 0; font: var(--si-font-meta); color: var(--si-ink-2); cursor: pointer; }
.assist-alert { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 12px; margin: 0 0 8px; color: var(--si-ai-ink); font: var(--si-font-meta); }
.assist { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 10px; margin: 8px 0 16px; padding: 10px 0; border-top: 1px solid var(--si-hair); border-bottom: 1px solid var(--si-hair); font: var(--si-font-meta); color: var(--si-ink-2); }
.assist p { flex: 1; min-width: 200px; margin: 0; }
.assist-actions { display: flex; gap: 6px; margin-left: auto; }
.add-form { margin: 0 0 16px; padding: 12px 0; border-bottom: 1px solid var(--si-hair); }
.add-row { display: flex; align-items: center; gap: 8px; margin-top: 8px; }
.add-row .hint { margin-right: auto; }
.group { margin-bottom: 18px; }
.group h3 { display: flex; align-items: baseline; gap: 8px; margin: 0 0 4px; font: var(--si-font-label); color: var(--si-ink-2); }
.group h3 .num { color: var(--si-ink-4); font-weight: 400; }
.group ul { margin: 0; padding: 0; list-style: none; }
.group li { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; gap: 10px; align-items: start; padding: 8px 6px; border-bottom: 1px solid var(--si-hair-faint); border-radius: 4px; cursor: pointer; }
.group li:hover { background: var(--si-hover-bg); }
.group li.current { background: var(--si-select-bg); }
.group li.off .text { color: var(--si-ink-4); text-decoration: line-through; }
.text { margin: 0; font: var(--si-font-body); color: var(--si-ink-1); overflow-wrap: anywhere; }
.meta { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin: 4px 0 0; font: var(--si-font-meta); color: var(--si-ink-3); }
.source.model { color: var(--si-warn-ink); }
.file { max-width: 160px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.method { width: 96px; }
.row-actions { display: flex; align-items: center; }
.keys { margin: 8px 0 0; }
.foot { flex: none; display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 18px; background: var(--si-surface-1); border-top: 1px solid var(--si-hair); }
.foot .el-button { flex: none; }
.error { margin: 8px 0 0; color: var(--si-danger-ink); font: var(--si-font-meta); }
@container (max-width: 800px) {
  .split.with-source { grid-template-columns: minmax(0, 1fr); }
  .source-panel { position: static; }
}
@container (max-width: 510px) {
  .material-summary { grid-template-columns: minmax(0, 1fr); }
  .add-row { flex-wrap: wrap; }
  .assist p { min-width: 0; }
}
</style>
