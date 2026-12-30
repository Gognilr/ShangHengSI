<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Ban, Clock, Monitor, ShieldCheck, X } from '@lucide/vue'
import { ASSIST_MODE_LABELS, ASSIST_REASON_LABELS, ASSIST_SESSION_STATUS_LABELS, assistDisplayLabel, assistEndReasonLabel, type AssistSession } from '@/api/assist'
import SiLogo from '@/components/brand/SiLogo.vue'
import SiNotice from '@/components/ui/SiNotice.vue'

const props = defineProps<{ session: AssistSession; ending: boolean; error: string }>()
const emit = defineEmits<{ end: []; dismiss: []; reinvite: [session: AssistSession] }>()
const open = ref(false)
const name = computed(() => props.session.target_display_name || props.session.target_username || '员工')
const waiting = computed(() => props.session.status === 'pending')
const ended = computed(() => props.session.status === 'ended')
const completed = computed(() => ended.value && Boolean(props.session.connected_at))
const mode = computed(() => waiting.value ? props.session.requested_mode : props.session.granted_mode)
const scope = computed(() => waiting.value ? props.session.requested_scope : props.session.granted_scope)
const screens = computed(() => scope.value?.displays.map(assistDisplayLabel).join('、') || props.session.screen_label)
const copy = computed(() => [
  scope.value?.extras.includes('clipboard') && '文字和图片',
  scope.value?.extras.includes('files') && '文件和文件夹',
].filter(Boolean).join('　'))
const extra = computed(() => [
  scope.value?.extras.includes('system_audio') && '收听系统声音',
  scope.value?.extras.includes('microphone') && '传送我的麦克风',
  scope.value?.extras.includes('display_settings') && '临时调整分辨率和缩放',
].filter(Boolean).join('、'))

// 服务端校时，只用单调时钟推进。轮询不会因客户端日期偏差而重新开始倒计时。
const now = ref(0)
let tick: ReturnType<typeof setInterval> | undefined
watch(() => props.session, (s, previous) => {
  const server = Math.max(Date.parse(s.server_time), s.status === previous?.status ? now.value : 0)
  const origin = performance.now()
  const update = () => { now.value = server + (performance.now() - origin) }
  clearInterval(tick)
  update()
  if (s.status !== 'ended') tick = setInterval(update, 250)
  if (s.status !== previous?.status) open.value = s.status !== 'active'
}, { immediate: true })
onBeforeUnmount(() => clearInterval(tick))

const remaining = computed(() => {
  const deadline = waiting.value ? props.session.invite_expires_at : props.session.connect_expires_at
  return deadline ? Math.max(0, Math.ceil((Date.parse(deadline) - now.value) / 1000)) : 0
})
const duration = computed(() => {
  const { connected_at, ended_at } = props.session
  if (!connected_at) return ''
  const seconds = Math.max(0, Math.floor(((ended_at ? Date.parse(ended_at) : now.value) - Date.parse(connected_at)) / 1000))
  return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
    .map(n => String(n).padStart(2, '0')).join(':')
})
const endReason = computed(() => {
  if (props.session.end_reason === 'target_ended') return '员工已结束协助'
  if (props.session.end_reason === 'admin_ended') return '管理员已结束协助'
  return assistEndReasonLabel(props.session.end_reason)
})
const summary = computed(() => {
  if (waiting.value) return [`等待${name.value}确认`, '对方需要在电脑上选择是否允许本次协助。']
  if (!ended.value) return [`正在连接${name.value}的电脑`, '对方已同意，正在等待接通确认。']
  if (completed.value) return ['远程协助已结束', `已断开与${name.value}的连接，共享画面已关闭。`]
  // 原生窗口可能先于服务端的接通确认绘出首帧。只按已确认的授权和接通时间作提示。
  const accepted = Boolean(props.session.accepted_at)
  const interrupted = accepted ? '对方已同意，但未确认接通。你可能已看到共享画面。' : '未能确认接通。'
  switch (props.session.end_reason) {
    case 'target_rejected': return accepted ? ['已取消连接', interrupted] : ['对方已拒绝本次邀请', '对方的屏幕没有共享。']
    case 'admin_cancelled': return accepted ? ['已取消连接', interrupted] : ['邀请已撤回', '本次邀请已失效。']
    case 'admin_ended': return ['已取消连接', interrupted]
    case 'invite_expired':
    case 'invite_timeout': return ['邀请已失效', '对方未在规定时间内回应。']
    case 'connect_timeout': return ['连接超时', interrupted]
    case 'connect_failed': return ['连接失败', interrupted]
    default: return accepted ? ['连接已停止', `${endReason.value}。${interrupted}`] : ['邀请已失效', endReason.value]
  }
})

function close() {
  open.value = false
  if (ended.value) emit('dismiss')
}
</script>

<template>
  <div v-if="!open && !ended" class="assist-bar" role="status">
    <strong>{{ ASSIST_SESSION_STATUS_LABELS[session.status] }}</strong>
    <span>{{ name }}（{{ session.target_device_name }}） · {{ mode && ASSIST_MODE_LABELS[mode] }} · {{ screens }}</span>
    <template v-if="session.status === 'active'">
      <span class="duration">已协助 {{ duration }}</span>
      <button class="danger" :disabled="ending" @click="emit('end')">结束协助</button>
    </template>
    <button v-else @click="open = true">查看进度</button>
    <SiNotice v-if="error" type="warning" :title="error" />
  </div>
  <el-dialog :model-value="open" class="assist-session" modal-class="assist-shade" append-to-body align-center width="min(456px, 96vw)"
    :show-close="false" :close-on-click-modal="false" @update:model-value="close">
    <template #header="{ titleId }">
      <div class="brand">
        <SiLogo :px="24" />
        <span :id="titleId" class="brand-title">远程协助</span>
        <button aria-label="关闭" @click="close"><X :size="17" /></button>
      </div>
    </template>
    <div class="content">
      <div class="symbol" :class="{ warn: ended && !completed }">
        <component :is="ended ? (completed ? ShieldCheck : Ban) : (waiting ? Clock : Monitor)" :size="26" />
      </div>
      <h2 aria-live="polite">{{ summary[0] }}</h2>
      <p>{{ summary[1] }}</p>
      <dl>
        <template v-if="ended"><dt>受助人</dt><dd>{{ name }}</dd></template>
        <dt>目标电脑</dt><dd>{{ session.target_device_name }}<template v-if="!ended && session.target_ip">　{{ session.target_ip }}</template></dd>
        <template v-if="completed">
          <dt>协助时长</dt><dd>{{ duration }}</dd>
          <dt>结束原因</dt><dd>{{ endReason }}</dd>
        </template>
        <template v-else-if="!ended">
          <dt>{{ waiting ? '申请权限' : '已允许' }}</dt><dd>{{ mode && ASSIST_MODE_LABELS[mode] }}</dd>
          <template v-if="copy"><dt>双向复制粘贴</dt><dd>{{ copy }}</dd></template>
          <dt>共享范围</dt><dd>{{ screens }}</dd>
          <template v-if="extra"><dt>其他权限</dt><dd>{{ extra }}</dd></template>
        </template>
        <template v-if="waiting || (ended && !completed)">
          <dt>协助原因</dt><dd>{{ ASSIST_REASON_LABELS[session.reason_category] }}</dd>
        </template>
      </dl>
      <div v-if="!ended" role="timer">
        <div class="track"><div :style="{ transform: 'scaleX(' + Math.min(1, remaining / (waiting ? 60 : 20)) + ')' }" /></div>
        <template v-if="remaining"><strong>{{ remaining }}</strong> {{ waiting ? '秒后邀请失效' : '秒后停止连接' }}</template>
        <template v-else>正在确认最终状态…</template>
      </div>
      <SiNotice v-if="error" type="warning" :title="error" />
    </div>
    <template #footer>
      <div class="actions">
        <template v-if="ended">
          <button @click="emit('reinvite', session)">重新邀请</button>
          <button class="primary" @click="close">返回在线人员</button>
        </template>
        <button v-else :disabled="ending" @click="emit('end')">{{ waiting ? '撤回邀请' : '取消连接' }}</button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
:global(.el-dialog.assist-session) {
  padding: 0;
  max-height: calc(100dvh - 24px);
  display: flex;
  flex-direction: column;
  border: 1px solid var(--si-hair);
  overflow: hidden;
}
:global(.assist-session .el-dialog__header), :global(.assist-session .el-dialog__footer) { padding: 0; }
:global(.assist-session .el-dialog__body) { overflow: auto; }
.brand, .actions, .assist-bar { display: flex; align-items: center; gap: 12px; }
.brand { padding: 0 17px 0 22px; min-height: 58px; border-bottom: 1px solid var(--si-hair-faint); }
.brand-title { padding-left: 12px; font: var(--si-font-meta); color: var(--si-ink-3); border-left: 1px solid var(--si-hair); }
button {
  border-radius: var(--si-radius-sm);
  border: 1px solid var(--si-hair);
  background: var(--si-surface-1);
  color: var(--si-ink-1);
  padding: 0 16px;
  min-height: 40px;
  font: var(--si-font-h4);
  cursor: pointer;
}
button:hover:enabled { border-color: var(--si-brand); color: var(--si-blue-ink); }
button:disabled { cursor: default; opacity: .55; }
.brand button { margin-left: auto; border: 0; min-height: 32px; width: 32px; padding: 0; display: grid; place-items: center; color: var(--si-ink-3); background: transparent; }
.content { padding: 30px 30px 0; text-align: center; font: var(--si-font-meta); color: var(--si-ink-3); overflow-wrap: anywhere; }
.content, .assist-bar { font-variant-numeric: tabular-nums; }
.symbol {
  width: 60px;
  height: 60px;
  border-radius: 50%;
  display: grid;
  place-items: center;
  margin: 0 auto 20px;
  color: var(--si-blue-ink);
  background: var(--si-blue-tint);
  box-shadow: 0 0 0 8px var(--si-zone-l);
}
.warn { background: var(--si-warn-soft); color: var(--si-warn-ink); box-shadow: none; }
h2 { font: var(--si-font-title); font-size: calc(21px * var(--si-fs)); line-height: calc(30px * var(--si-fs)); color: var(--si-ink-1); margin: 0; }
p { margin: 6px 0 0; }
dl {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  column-gap: 12px;
  align-items: center;
  margin: 20px 0 0;
  padding: 9px 16px;
  background: var(--si-card-2);
  border-radius: var(--si-radius-control);
  text-align: left;
}
dd { margin: 0; padding: 8px 0 7px; text-align: right; font: var(--si-font-h4); color: var(--si-ink-1); }
.track { background: var(--si-bg-canvas); height: 4px; margin: 20px 0 10px; border-radius: 4px; overflow: hidden; }
.track div { height: 100%; background: var(--si-brand); transform-origin: left; }
strong { color: var(--si-blue-ink); font: var(--si-font-h4); }
.actions { justify-content: center; gap: 9px; margin: 0; padding: 20px 0 25px; }
.actions .primary { background: var(--si-brand); color: var(--si-white); border-color: var(--si-brand); }
.actions .primary:hover { background: var(--si-blue-press); color: var(--si-white); }
.assist-bar { padding: 12px; background: var(--si-blue-tint); border-radius: var(--si-radius-md); flex-wrap: wrap; overflow-wrap: anywhere; }
.assist-bar button { margin-left: auto; min-height: 34px; }
.assist-bar .danger { color: var(--si-danger-ink); border-color: var(--si-danger-line); }
.duration { white-space: nowrap; }
</style>
