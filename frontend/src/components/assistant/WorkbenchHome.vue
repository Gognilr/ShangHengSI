<script setup lang="ts">
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
// 工作台首页（V39Q-13，Web 与桌面端共用）：顶部轻量化问候与出口信任条 → 中间聚焦「待你处理」（最多 5 条，无待办时一行清爽空态）→ 底部居中固定问答输入框（宽 760）+ 紧贴其上的 4 个快捷开始小胶囊。
// busy：已加入文件、还没发出第一条消息的会话，中间仅保留“只在本机”提示，输入框原地不动。
import { computed, onBeforeUnmount, onMounted, ref, type Component } from 'vue'
import { useRouter } from 'vue-router'
import { AudioLines, CheckCircle2, Columns2, EyeOff, FileSearch, FileX, ListChecks, Lock, PenLine, ShieldAlert } from '@lucide/vue'
import { assistantApi, sessionLocation, type HistoryItem, type MyStats, type Template } from '@/api/assistant'
import { folderApi, type PendingCount } from '@/api/invoiceFolder'
import { useAuthStore } from '@/stores/auth'
import SiLogo from '@/components/brand/SiLogo.vue'
import SiCount from '@/components/ui/SiCount.vue'
import SiTrip from '@/components/ui/SiTrip.vue'
import { rowTrip, type Trip } from '@/utils/trip'

const props = defineProps<{ busy?: boolean; hasFiles?: boolean; template: Template | null }>()
const emit = defineEmits<{ 'update:template': [value: Template | null]; review: [] }>()
const auth = useAuthStore(), router = useRouter()
const can = (p: Parameters<typeof auth.can>[0]) => auth.can(p)

// 问候：只取北京时间和当前账号显示名，不发送到服务器（V33Q-14）
const hourFormat = new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Shanghai', hour: '2-digit', hourCycle: 'h23' })
const hour = ref(Number(hourFormat.format(new Date())))
const timer = setInterval(() => { if (!document.hidden) hour.value = Number(hourFormat.format(new Date())) }, 60000)
onBeforeUnmount(() => clearInterval(timer))
const greeting = computed(() => {
  const h = hour.value
  const word = h < 5 || h >= 23 ? '夜深了' : h < 8 ? '早上好' : h < 11 ? '上午好' : h < 14 ? '中午好' : h < 18 ? '下午好' : '晚上好'
  const name = auth.user?.display_name?.trim() || auth.user?.username
  return name ? `${word}，${name}` : word
})

// 快捷开始：全面审核去文件审核（会话里有文件时进本会话的审核视图），其余三项只选中输入框的模板
interface Quick { key: string; icon: Component; label: string; template?: Template }
const quick = computed<Quick[]>(() => [
  ...(can('use.review') ? [{ key: 'review', icon: FileSearch, label: '全面审核这份合同' }] : []),
  ...(can('use.assistant') ? [
    ...(can('use.review') ? [] : [{ key: 'summary', icon: FileSearch, label: '提取文件重点', template: 'summary' as Template }]),
    { key: 'reply', icon: PenLine, label: '起草回复函', template: 'reply' as Template },
    { key: 'crosscheck', icon: ListChecks, label: '核对单证', template: 'crosscheck' as Template },
    { key: 'compare', icon: Columns2, label: '比较几份报价', template: 'compare' as Template },
  ] : []),
])
function pickQuick(item: Quick) {
  if (!item.template) { emit('review'); return }
  emit('update:template', props.template === item.template ? null : item.template)
}

// ---- 待你处理与出口信任条数据 ----
const history = ref<HistoryItem[]>([]), pendingInvoice = ref<PendingCount | null>(null)
const stats = ref<MyStats | null>(null)
const canReadInvoice = computed(() => auth.can('use.invoice_folder', 'content.invoice_audit'))
type ReadState = 'loading' | 'failed' | 'ready'
const historyState = ref<ReadState>('loading'), invoiceState = ref<ReadState>('loading')
const reading = computed(() => historyState.value === 'loading' || (canReadInvoice.value && invoiceState.value === 'loading'))
const complete = computed(() => historyState.value === 'ready' && (!canReadInvoice.value || invoiceState.value === 'ready'))
let active = true
const owner = auth.user?.id
const current = () => active && owner === auth.user?.id
onBeforeUnmount(() => { active = false })

// 只重试失败来源；统计或某项延迟时，已取得的待办照常可用。
async function readHistory() {
  historyState.value = 'loading'
  try {
    const data = await assistantApi.history({ page: 1 })
    if (!current()) return
    history.value = data.items
    historyState.value = 'ready'
  } catch { if (current()) historyState.value = 'failed' }
}
async function readInvoice() {
  if (!canReadInvoice.value) return
  invoiceState.value = 'loading'
  try {
    const data = await folderApi.pending()
    if (!current() || !canReadInvoice.value) return
    pendingInvoice.value = data
    invoiceState.value = 'ready'
  } catch { if (current()) invoiceState.value = 'failed' }
}
onMounted(async () => {
  if (props.busy) return
  void readHistory()
  void readInvoice()
  try {
    const data = await assistantApi.stats()
    if (current()) stats.value = data
  } catch { /* 非必需统计不可用时，保留安全说明，不补零。 */ }
})

type ModKey = 'review' | 'bid' | 'meet' | 'trans' | 'inv'

// 待你处理：只列要你动手的事（待确认、被拦截、转写待校对、读取失败），最多 5 条。
// 每行一条迷你往返线，卡住的那一站是琥珀（失败为红），行尾按钮就是解法。
interface Todo { id: string; mod: ModKey; icon: Component; title: string; text: string; trip?: Trip; action: string; primary: boolean; open: () => void }
function open(r: HistoryItem) {
  if (r.kind === 'bid') { void router.push(`/bid/${r.id}`); return }
  if (r.kind === 'session') { void router.push(sessionLocation(r, can('use.review'))); return }
  void router.push(r.status === 'draft' ? { name: 'review-new', query: { task: r.id } } : { name: 'review-result', params: { taskId: r.id } })
}
const historyTodos = computed<Todo[]>(() => history.value.flatMap<Todo>(r => {
  const mod: ModKey = r.kind === 'bid' ? 'bid' : r.purpose === 'meeting' ? 'meet' : r.purpose === 'translate' ? 'trans' : 'review'
  const base = { id: r.id, mod, title: r.title, trip: rowTrip(r), open: () => open(r) }
  if (r.status === 'parse_failed') return [{ ...base, icon: FileX, text: r.kind === 'bid' ? '有投标文件读取失败，需要重新上传或移除' : '文件读取失败，需要重新上传', action: '重新上传', primary: false }]
  if (r.kind === 'bid') return []
  if (r.blocked) return [{ ...base, icon: ShieldAlert, text: '发送前复检拦下了未遮住的名称或金额', action: '去处理', primary: false }]
  if (r.status !== 'awaiting_confirm') return []
  if (r.purpose === 'translate' && (r.translation_engine !== 'cloud' || !can('use.translate'))) return []
  if (r.purpose === 'meeting') return [{ ...base, icon: AudioLines, text: '转写完成，等你校对后整理纪要', action: '去校对', primary: false }]
  return [{ ...base, icon: EyeOff, text: '已在本机遮住名称与金额，等你确认后发送', action: '去确认', primary: true }]
}))
const todos = computed<Todo[]>(() => {
  const p = pendingInvoice.value
  if (!p?.count || !p.first_event_id || !auth.can('use.invoice_folder','content.invoice_audit')) return historyTodos.value
  return [{ id:'invoice-pending', mod:'inv', icon:ShieldAlert, title:'发票查重待核实', text:p.count + ' 个待核实事件，打开后按权限读取证据',
    action:'去核实', primary:false, open:() => void router.push({path:'/invoice/folder',query:{risk:p.first_event_id}}) }, ...historyTodos.value]
})
</script>

<template>
  <div class="hub">
    <div class="hub-top">
      <div class="greet">
        <div class="greet-row">
          <SiLogo size="nav" mark-only intro class="greet-mark" />
          <h1 class="greet-title">{{ greeting }}</h1>
        </div>
        <!-- 轻量化出口信任条：一条迷你出口线（青、青、紫三点）加三组数字，取不到时写两句事实 -->
        <p v-if="!busy && stats" class="trust">
          <svg class="exit" viewBox="0 0 64 12" aria-hidden="true"><path class="xl" d="M5 6H32" /><path class="xm" d="M32 6H59" /><circle class="xl" cx="5" cy="6" r="4" /><circle class="xl" cx="32" cy="6" r="4" /><circle class="xm" cx="59" cy="6" r="4" /></svg>
          <span>本月公司服务器遮住<b class="num"><SiCount :value="stats.masked" /></b>处</span><i />
          <span>发送前复检拦截<b class="num"><SiCount :value="stats.blocked" /></b>次</span><i />
          <span>经网关发出<b class="num"><SiCount :value="stats.calls" /></b>次</span>
        </p>
        <p v-else class="trust">
          <svg class="exit" viewBox="0 0 64 12" aria-hidden="true"><path class="xl" d="M5 6H32" /><path class="xm" d="M32 6H59" /><circle class="xl" cx="5" cy="6" r="4" /><circle class="xl" cx="32" cy="6" r="4" /><circle class="xm" cx="59" cy="6" r="4" /></svg>
          <span>原件不出公司内网</span><i />
          <span>发给模型前遮住名称与金额，并做发送前复检</span>
        </p>
      </div>
    </div>

    <div class="hub-mid" :class="{ 'is-empty': !busy && complete && !todos.length }">
      <p v-if="busy && hasFiles" class="busy-note">
        <span class="local-tag"><Lock :size="13" :stroke-width="2" />公司内网</span>
        读取和遮住都在公司服务器上完成。可以离开页面，处理完会在“待你处理”里提醒。
      </p>
      <template v-else-if="!busy">
        <SiNotice v-if="historyState === 'failed'" type="error" class="gap">
          {{ canReadInvoice ? '发票以外的待办暂时读不到。' : '待办暂时读不到。' }}
          <el-button link type="primary" @click="readHistory">重试读取待办</el-button>
        </SiNotice>
        <SiNotice v-if="canReadInvoice && invoiceState === 'failed'" type="error" class="gap">
          发票待办暂时读不到。
          <el-button link type="primary" @click="readInvoice">重试读取发票待办</el-button>
        </SiNotice>
        <div v-if="reading" class="todo-wait si-wait" role="status">正在读取待办…</div>
        <section v-if="todos.length" class="todo" aria-label="待你处理">
          <div class="todo-bar">
            <h2 class="todo-h">待你处理<SiBadge v-if="complete" tone="warning" class="num">{{ todos.length }}</SiBadge></h2>
            <router-link v-if="todos.length > 5" to="/history" class="todo-more">查看全部</router-link>
          </div>
          <div class="todo-list">
            <div v-for="t in todos.slice(0, 5)" :key="t.id" class="td">
              <span class="si-mod-icon td-ic" :class="`m-${t.mod}`"><component :is="t.icon" :size="18" :stroke-width="1.75" /></span>
              <div class="td-main"><b>{{ t.title }}</b><span>{{ t.text }}</span></div>
              <SiTrip v-if="t.trip" :trip="t.trip" class="td-trip" />
              <el-button size="small" :type="t.primary ? 'primary' : undefined" @click="t.open()">{{ t.action }}</el-button>
            </div>
          </div>
        </section>
        <p v-else-if="complete" class="todo-empty" role="status">
          <CheckCircle2 :size="15" :stroke-width="1.75" aria-hidden="true" />
          <span>当前没有待你处理的事项，可直接拖入文件或向商衡提问。</span>
        </p>
      </template>
    </div>

    <div class="hub-dock">
      <div v-if="quick.length" class="quick" role="group" aria-label="快捷开始">
        <button v-for="item in quick" :key="item.key" type="button" :class="{ active: item.template && template === item.template }" :aria-pressed="item.template ? template === item.template : undefined" @click="pickQuick(item)">
          <component :is="item.icon" :size="15" :stroke-width="1.75" aria-hidden="true" />{{ item.label }}
        </button>
      </div>
      <div class="composer-slot"><slot /></div>
      <p class="dock-note">模型只看到遮住名称后的文字。AI 建议请结合原文核实。</p>
    </div>
  </div>
</template>

<style scoped>
.hub { position: relative; flex: 1; min-height: 0; display: flex; flex-direction: column; overflow: hidden; }
.hub-top { position: relative; z-index: 1; flex: none; width: min(760px, calc(100% - 48px)); margin: 0 auto; padding: clamp(48px, 12vh, 128px) 0 24px; }
.greet { display: flex; flex-direction: column; align-items: center; text-align: center; gap: 10px; }
.greet-row { display: inline-flex; align-items: center; justify-content: center; gap: 12px; }
.greet-mark { flex: none; }
.greet-title { margin: 0; font: var(--si-font-greeting); letter-spacing: -.015em; color: var(--si-ink-1); overflow-wrap: anywhere; }

/* 轻量化出口信任条 */
.trust { display: flex; flex-wrap: wrap; align-items: center; justify-content: center; gap: 8px 16px; margin: 0; font: var(--si-font-caption); color: var(--si-ink-3); }
.trust > span { display: inline-flex; align-items: baseline; }
.trust b { margin: 0 4px; font: var(--si-font-label-sm); font-weight: 600; color: var(--si-ink-1); }
.trust > i { width: 1px; height: 12px; background: var(--si-hair-strong); }
.exit { flex: none; width: 56px; height: 12px; overflow: visible; }
.exit path { fill: none; stroke-width: 2; stroke-linecap: round; }
.exit path.xl { stroke: var(--si-trip-l); }
.exit path.xm { stroke: var(--si-trip-m); }
.exit circle.xl { fill: var(--si-trip-l); }
.exit circle.xm { fill: var(--si-trip-m); }

/* 中间聚焦区：待你处理清单或一行清爽空态 */
.hub-mid { position: relative; z-index: 1; flex: 1; min-height: 0; overflow-y: auto; width: min(760px, calc(100% - 48px)); margin: 0 auto; padding: 16px 0 12px; display: flex; flex-direction: column; justify-content: flex-start; }
.hub-mid.is-empty { justify-content: center; }

.busy-note { display: flex; align-items: center; justify-content: center; gap: 8px; width: 100%; margin: auto 0; font: var(--si-font-caption); color: var(--si-ink-3); }
.local-tag { display: inline-flex; flex: none; align-items: center; gap: 6px; height: 24px; padding: 0 10px; border-radius: var(--si-radius-badge); background: var(--si-blue-tint); color: var(--si-blue-ink); font: var(--si-font-badge); }

/* 待你处理：一张卡，最多 5 条，每行一条迷你往返线与一键直达按钮 */
.m-review { --mc: var(--si-m-review); --mc-soft: var(--si-m-review-soft); }
.m-bid { --mc: var(--si-m-bid); --mc-soft: var(--si-m-bid-soft); }
.m-meet { --mc: var(--si-m-meet); --mc-soft: var(--si-m-meet-soft); }
.m-trans { --mc: var(--si-m-trans); --mc-soft: var(--si-m-trans-soft); }
.todo-wait { padding: 16px; margin-bottom: 12px; border-radius: var(--si-radius-card); background: var(--si-hover-bg); color: var(--si-ink-3); }
.todo { width: 100%; }
.todo-bar { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; }
.todo-h { display: flex; align-items: center; gap: 10px; margin: 0; font: var(--si-font-h3); color: var(--si-ink-1); }
.todo-more { font: var(--si-font-caption); color: var(--si-brand-2); text-decoration: none; }
.todo-more:hover { text-decoration: underline; }
.todo-list { overflow: hidden; border: 1px solid var(--si-hair); border-radius: var(--si-radius-card); background: var(--si-surface-1); box-shadow: var(--si-shadow-1); }
.td { display: flex; align-items: center; gap: 14px; padding: 12px 18px; border-bottom: 1px solid var(--si-hair-faint); transition: background-color var(--si-d2); }
.td:last-child { border-bottom: 0; }
.td:hover { background: var(--si-hover-bg); }
.td-ic { width: 34px; height: 34px; border-radius: var(--si-radius-control); }
.td-main { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.td-main b { font: var(--si-font-h3); font-size: calc(14.5px * var(--si-fs)); color: var(--si-ink-1); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.td-main span { font: var(--si-font-caption); color: var(--si-ink-3); }
.td-trip { flex: none; width: 200px; }
.td :deep(.el-button) { margin-left: 0; }

/* 无待办清爽一行空态（不留大片死白） */
.todo-empty { display: inline-flex; align-items: center; justify-content: center; gap: 8px; align-self: center; margin: 0; padding: 8px 16px; border: 1px solid var(--si-hair-faint); border-radius: var(--si-radius-badge); background: var(--si-surface-1); color: var(--si-ink-3); font: var(--si-font-caption); }
.todo-empty svg { flex: none; color: var(--si-ok); }

/* 底部居中固定问答框（宽 760）+ 紧贴其上的 4 个快捷开始小胶囊，与对话页 .dock 像素级对齐实现零跳动 */
.hub-dock { position: relative; z-index: 1; flex: none; width: min(760px, calc(100% - 48px)); margin: 0 auto; padding: 8px 0 14px; }
.quick { display: flex; flex-wrap: wrap; justify-content: center; gap: 8px; margin-bottom: 10px; }
.quick button { display: inline-flex; align-items: center; gap: 6px; height: 32px; padding: 0 12px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-badge); background: var(--si-surface-1); color: var(--si-ink-2); font: var(--si-font-caption); cursor: pointer; transition: transform var(--si-d3) var(--si-ease-out), box-shadow var(--si-d3) var(--si-ease-out), border-color var(--si-d2), color var(--si-d2), background-color var(--si-d2); }
.quick button svg { color: var(--si-brand-2); }
.quick button:hover { transform: translateY(-1px); box-shadow: var(--si-shadow-1); border-color: var(--si-hair-strong); color: var(--si-ink-1); }
.quick button.active { border-color: var(--si-brand-line); background: var(--si-blue-tint); color: var(--si-blue-ink); }
.composer-slot { width: 100%; }
.dock-note { margin: 8px 0 0; color: var(--si-ink-4); font: var(--si-font-caption); font-size: calc(12.5px * var(--si-fs)); text-align: center; }
</style>
