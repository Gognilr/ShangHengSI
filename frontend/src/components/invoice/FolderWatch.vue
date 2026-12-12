<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useAuthStore } from '@/stores/auth'
import { platform, type InvoiceWatchState } from '@/platform'
import SettingSection from '@/components/SettingSection.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
const emit = defineEmits<{ status: [state: InvoiceWatchState | null, reset: boolean] }>()
const auth = useAuthStore()
const states: Record<string,string> = { unbound:'尚未绑定', paused:'监听已暂停', watching:'正在监听', baseline:'正在建立历史基线', offline:'离线，等待连接', restricted:'会话或权限受限', queue_full:'队列已满', scan_error:'扫描未完成', stale_binding:'目录绑定待修复', retrying:'等待重试' }
const state = ref<InvoiceWatchState | null>(null), recursive = ref(true), busy = ref(false), error = ref('')
let active = true, poll: ReturnType<typeof setInterval> | null = null
async function act(kind: 'status' | 'bind' | 'pause') {
  const owner = auth.user?.id
  if (!owner || !auth.can('use.invoice_folder') || busy.value || !platform.isDesktop) return
  busy.value = true; error.value = ''
  if (kind === 'bind') emit('status', null, true)
  try {
    const next = await (kind === 'status' ? platform.invoiceFolder.status(owner) : kind === 'bind' ?
      platform.invoiceFolder.bind(owner, recursive.value) : platform.invoiceFolder.pause(owner, !state.value?.paused))
    if (!active || owner !== auth.user?.id) return
    state.value = next
    if (next?.bound && kind !== 'status') recursive.value = next.recursive
    if (!next) error.value = '未能确认监听状态。请确认使用支持发票夹的正式桌面端。'
  } catch { if (active) { state.value = null; error.value = '未能读取或更改本机目录。请核对设备会话，使用本机固定磁盘并重试。' } }
  finally {
    if (active) busy.value = false
    if (active && owner === auth.user?.id) emit('status', state.value, kind !== 'status')
  }
}
onMounted(() => { if (platform.isDesktop) { void act('status'); poll = setInterval(() => { if (!document.hidden) void act('status') }, 30000) } })
onBeforeUnmount(() => { active = false; if (poll) clearInterval(poll) })
</script>
<template>
  <SettingSection title="本机收票目录" description="企业发票夹与批量打印相互独立；首次绑定先建立历史基线。">
    <SiNotice v-if="!platform.isDesktop" type="info" title="本地目录监听仅在正式桌面端可用" description="Web 端可以查看已收录记录、覆盖范围与获授权的风险证据。" />
    <template v-else>
      <p v-if="state" class="status" role="status">{{ states[state.state] ?? '状态待核实' }} · 待提交 {{ state.pending }} 项</p>
      <p class="hint">仅选择本人获授权的本机固定磁盘目录。原件不会进入浏览器；离线暂存不会计作服务端已收录。</p>
      <el-checkbox v-model="recursive" :disabled="busy">新选目录包含子目录</el-checkbox>
      <div class="actions">
        <el-button v-if="state" :type="state.bound ? 'default' : 'primary'" :disabled="busy || (state.bound && state.pending > 0)" @click="act('bind')">{{ state.bound ? '更换本机目录' : '选择本机目录' }}</el-button>
        <el-button v-if="state?.bound" :disabled="busy" @click="act('pause')">{{ state.paused ? '恢复监听' : '暂停监听' }}</el-button>
        <el-button :disabled="busy" @click="act('status')">刷新本机状态</el-button>
      </div>
      <SiNotice v-if="error" type="warning" :title="error" />
    </template>
  </SettingSection>
</template>
<style scoped>
.status { font: var(--si-font-body); color: var(--si-ink-1); }
.hint { font: var(--si-font-meta); color: var(--si-ink-3); }
.actions { display: flex; gap: 6px; flex-wrap: wrap; margin: 8px 0; }
</style>
