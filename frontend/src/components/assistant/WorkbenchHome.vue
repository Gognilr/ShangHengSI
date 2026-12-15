<script setup lang="ts">
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
// 工作台首页（Web 与桌面端共用）：顶部问候与出口信任条 → 中间聚焦「待你处理」（待办、异常分项与发票事件优先，无待办时一行清爽空态）→ 底部快捷开始与输入框。
// busy：已加入文件、还没发出第一条消息的会话，中间仅保留公司内网处理提示，输入框原地不动。
import { computed, onBeforeUnmount, watch, ref, type Component } from 'vue'
import { useRouter } from 'vue-router'
import { CheckCircle2, Columns2, EyeOff, FileSearch, FileX, ListChecks, Lock, PenLine, ShieldAlert } from '@lucide/vue'
import { assistantApi, sessionLocation, type HistoryItem, type MyStats, type Template } from '@/api/assistant'
import { moduleNames, reasonNames, usePendingStore } from '@/stores/pending'
import type { Waiting } from '@/api/assistant'
import { useAuthStore } from '@/stores/auth'
import SiLogo from '@/components/brand/SiLogo.vue'
import SiCount from '@/components/ui/SiCount.vue'
import { buildGreetingSubtitle, buildGreetingTitle } from '@/utils/greeting'

const props = defineProps<{ busy?: boolean; hasFiles?: boolean; template: Template | null }>()
const emit = defineEmits<{ 'update:template': [value: Template | null]; review: [] }>()
const auth = useAuthStore(), router = useRouter()
const can = (p: Parameters<typeof auth.can>[0]) => auth.can(p)

// 问候与轻副标题：只取北京时间和当前账号显示名，不发送到服务器（V33Q-14）
const now = ref(new Date())
const sessionSeed = Math.floor(Math.random() * 100)
const timer = setInterval(() => { if (!document.hidden) now.value = new Date() }, 60000)
onBeforeUnmount(() => clearInterval(timer))
const userName = computed(() => auth.user?.display_name?.trim() || auth.user?.username || '')
const greeting = computed(() => buildGreetingTitle({ now: now.value, name: userName.value, seed: sessionSeed }))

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

const pending = usePendingStore()
const summary = computed(() => pending.tasks.data)
const invoice = computed(() => pending.canInvoice ? pending.invoices.data : null)
const complete = computed(() => pending.tasks.state === 'ready' && (!pending.canInvoice || pending.invoices.state === 'ready'))
const reading = computed(() => pending.tasks.state === 'loading' || (pending.canInvoice && pending.invoices.state === 'loading'))
const empty = computed(() => complete.value && !summary.value?.total && !invoice.value?.count)
const stats = ref<MyStats | null>(null)
watch(() => [pending.scope, props.busy] as const, async ([owner, busy], _, onCleanup) => {
  stats.value = null
  if (!owner || busy) return
  let current = true
  onCleanup(() => { current = false })
  try {
    const data = await assistantApi.stats()
    if (current) stats.value = data
  } catch { /* 非必需统计不可用时，保留安全说明，不补零。 */ }
}, { immediate: true })

const modules = Object.keys(moduleNames) as (keyof Waiting)[]
const sumCounts = (counts?: Waiting) => modules.reduce((acc, m) => acc + (counts?.[m] ?? 0), 0)
const subtitle = computed(() => buildGreetingSubtitle({
  now: now.value,
  name: userName.value,
  waitingCount: props.busy ? 0 : sumCounts(summary.value?.waiting),
  exceptionCount: props.busy ? 0 : sumCounts(summary.value?.exceptions),
  invoiceCount: props.busy ? 0 : (invoice.value?.count ?? 0),
  seed: sessionSeed,
}))
const groups = computed(() => [
  { key: 'waiting', label: '待确认', counts: summary.value?.waiting },
  { key: 'exception', label: '异常', counts: summary.value?.exceptions },
] as const)
const modIcon = { review: 'review', bid: 'bid', workbench: 'review', meeting: 'meet', translate: 'trans' }
function open(r: HistoryItem) {
  if (r.kind === 'bid') { void router.push(`/bid/${r.id}`); return }
  if (r.kind === 'session') { void router.push(sessionLocation(r, can('use.review'))); return }
  void router.push(r.status === 'draft' ? { name: 'review-new', query: { task: r.id } } : { name: 'review-result', params: { taskId: r.id } })
}
</script>

<template>
  <div class="hub">
    <div class="hub-top">
      <div class="greet">
        <div class="greet-row">
          <SiLogo size="nav" mark-only intro class="greet-mark" />
          <h1 class="greet-title">{{ greeting }}</h1>
        </div>
        <p class="greet-sub">{{ subtitle }}</p>
        <!-- 轻量化出口信任条：一条迷你出口线（青、青、紫三点）加三组数字，取不到时写两句事实 -->
        <p v-if="!busy && stats" class="trust">
          <svg class="exit" viewBox="0 0 64 12" aria-hidden="true"><path class="xl" d="M5 6H32" /><path class="xm" d="M32 6H59" /><circle class="xl" cx="5" cy="6" r="4" /><circle class="xl" cx="32" cy="6" r="4" /><circle class="xm" cx="59" cy="6" r="4" /></svg>
          <span>本人本月 · 遮住<b class="num"><SiCount :value="stats.masked" /></b>处</span><i />
          <span>发送前复检拦截<b class="num"><SiCount :value="stats.blocked" /></b>次</span><i />
          <span>模型额度已用<b class="num"><SiCount :value="stats.calls" /></b>次（审核按轮计）</span>
        </p>
        <p v-else class="trust">
          <svg class="exit" viewBox="0 0 64 12" aria-hidden="true"><path class="xl" d="M5 6H32" /><path class="xm" d="M32 6H59" /><circle class="xl" cx="5" cy="6" r="4" /><circle class="xl" cx="32" cy="6" r="4" /><circle class="xm" cx="59" cy="6" r="4" /></svg>
          <span>原件不出公司内网</span><i />
          <span>发给模型前遮住名称与金额，并做发送前复检</span>
        </p>
      </div>
    </div>

    <div class="hub-mid" :class="{ 'is-empty': !busy && empty }">
      <p v-if="busy && hasFiles" class="busy-note">
        <span class="local-tag"><Lock :size="13" :stroke-width="2" />公司内网</span>
        读取和遮住都在公司服务器上完成。可以离开页面，处理完会在“待你处理”里提醒。
      </p>
      <template v-else-if="!busy">
        <section v-if="!empty" class="todo" aria-label="待你处理">
          <div class="todo-bar">
            <h2 class="todo-h">待你处理</h2>
            <router-link v-if="summary && summary.total > 5 && pending.tasks.state === 'ready'" to="/history?queue=pending" class="todo-more">查看全部</router-link>
          </div>
          <SiNotice v-if="pending.tasks.state === 'failed'" type="error" class="gap">
            {{ pending.canInvoice ? '发票以外的待办暂时读不到。' : '待办暂时读不到。' }}
            <span v-if="summary">上次更新 {{ pending.tasks.updatedAt }}，仅供查看。</span>
            <el-button link type="primary" @click="pending.retryTasks()">重试读取待办</el-button>
          </SiNotice>
          <div v-if="reading" class="todo-wait si-wait" role="status">正在读取待办…</div>
          <template v-if="summary?.total">
            <template v-for="g in groups" :key="g.key">
              <div v-if="g.counts && modules.some(m => g.counts?.[m])" class="module-counts">
                <SiBadge :tone="g.key === 'waiting' ? 'warn' : 'danger'">{{ g.label }}</SiBadge>
                <template v-for="m in modules" :key="m">
                  <router-link v-if="g.counts[m] && pending.tasks.state === 'ready'" class="todo-more"
                    :to="{ path: '/history', query: { queue: g.key, type: m === 'workbench' ? 'chat' : m } }">{{ moduleNames[m] }} {{ g.counts[m] }}</router-link>
                  <span v-else-if="g.counts[m]">{{ moduleNames[m] }} {{ g.counts[m] }}</span>
                </template>
              </div>
            </template>
            <div class="todo-list">
              <div v-for="t in summary.items" :key="t.id" class="td">
                <span class="si-mod-icon td-ic" :class="`m-${modIcon[t.queue_module]}`">
                  <component :is="t.queue_reason === 'parse_failed' ? FileX : t.queue === 'exception' ? ShieldAlert : EyeOff" :size="18" :stroke-width="1.75" />
                </span>
                <div class="td-main"><b :title="t.title">{{ t.title }}</b><span>{{ moduleNames[t.queue_module] }} · {{ reasonNames[t.queue_reason] }}</span></div>
                <el-button size="small" :disabled="pending.tasks.state !== 'ready'" @click="open(t)">{{ t.queue === 'exception' ? '去处理' : '去确认' }}</el-button>
              </div>
            </div>
          </template>
          <SiNotice v-if="pending.canInvoice && pending.invoices.state === 'failed'" type="error" class="gap">
            发票待办暂时读不到。
            <span v-if="invoice">上次更新 {{ pending.invoices.updatedAt }}，仅供查看。</span>
            <el-button link type="primary" @click="pending.retryInvoices()">重试读取发票待办</el-button>
          </SiNotice>
          <div v-if="invoice?.count && invoice.first_event_id" class="todo-list invoice-row">
            <div class="td">
              <span class="si-mod-icon td-ic m-inv"><ShieldAlert :size="18" :stroke-width="1.75" /></span>
              <div class="td-main"><b>发票查重待核实</b><span>{{ invoice.count }} 个待核实事件，打开后按权限读取证据</span></div>
              <el-button size="small" :disabled="pending.invoices.state !== 'ready'" @click="router.push({ path: '/invoice/folder', query: { risk: invoice.first_event_id } })">去核实</el-button>
            </div>
          </div>
        </section>
        <p v-if="empty" class="todo-empty" role="status">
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
      <p class="dock-note">材料在公司内网服务器处理。使用外部模型时，发送脱敏后的文字。请结合原文核实建议。</p>
    </div>
  </div>
</template>

<style scoped>
.hub { position: relative; flex: 1; min-height: 0; display: flex; flex-direction: column; overflow: hidden; }
.hub-top { position: relative; z-index: 1; flex: none; width: min(760px, calc(100% - 48px)); margin: 0 auto; padding: clamp(56px, 14vh, 140px) 0 24px; }
.greet { display: flex; flex-direction: column; align-items: center; text-align: center; gap: 10px; }
.greet-row { display: inline-flex; align-items: center; justify-content: center; gap: 12px; }
.greet-mark { flex: none; }
.greet-title { margin: 0; font: var(--si-font-greeting); letter-spacing: -.015em; color: var(--si-ink-1); overflow-wrap: anywhere; }
.greet-sub { margin: 0; font: var(--si-font-body); font-size: calc(13.5px * var(--si-fs)); color: var(--si-ink-3); }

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

/* 待办最多五项，发票事件另列，不挤占任务名额。 */
.module-counts { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 16px; margin-bottom: 8px; font: var(--si-font-caption); color: var(--si-ink-2); }
.invoice-row { margin-top: 12px; }
.m-inv { --mc: var(--si-m-inv); --mc-soft: var(--si-m-inv-soft); }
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
