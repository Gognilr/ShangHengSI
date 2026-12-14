<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useAuthStore } from '@/stores/auth'
import { platform, type InvoiceWatchState } from '@/platform'
import IllusFolder from '@/components/brand/illus/IllusFolder.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'

const emit = defineEmits<{ status: [state: InvoiceWatchState | null, reset: boolean] }>()
const auth = useAuthStore()
const states: Record<string, string> = {
  unbound: '尚未绑定',
  paused: '监听已暂停',
  watching: '自动收票中',
  baseline: '正在整理已有发票',
  offline: '离线，等待连接',
  restricted: '会话或权限受限',
  queue_full: '队列已满',
  scan_error: '扫描未完成，请检查文件大小和目录访问权限',
  stale_binding: '目录绑定待修复',
  retrying: '等待重试',
}
const manage = ref(false)
const state = ref<InvoiceWatchState | null>(null)
const recursive = ref(true)
const busy = ref(false)
const error = ref('')
let active = true
let poll: ReturnType<typeof setInterval> | null = null

async function act(kind: 'status' | 'bind' | 'pause') {
  const owner = auth.user?.id
  if (!owner || !auth.can('use.invoice_folder') || busy.value || !platform.isDesktop) return
  busy.value = true
  error.value = ''
  if (kind === 'bind') emit('status', null, true)
  try {
    const next = await (kind === 'status'
      ? platform.invoiceFolder.status(owner)
      : kind === 'bind'
        ? platform.invoiceFolder.bind(owner, recursive.value)
        : platform.invoiceFolder.pause(owner, !state.value?.paused))
    if (!active || owner !== auth.user?.id) return
    state.value = next
    if (next?.bound && (kind !== 'status' || !manage.value)) recursive.value = next.recursive
    if (kind === 'bind' && next?.bound) manage.value = false
    if (!next) error.value = '未能确认监听状态。请确认使用支持发票夹的正式桌面端。'
  } catch {
    if (active) {
      state.value = null
      error.value = '未能读取或更改本机目录。请核对设备会话，使用本机固定磁盘并重试。'
    }
  } finally {
    if (active) busy.value = false
    if (active && owner === auth.user?.id) emit('status', state.value, kind !== 'status')
  }
}
onMounted(() => {
  if (platform.isDesktop) {
    void act('status')
    poll = setInterval(() => { if (!document.hidden) void act('status') }, 30000)
  }
})
onBeforeUnmount(() => {
  active = false
  if (poll) clearInterval(poll)
})
</script>

<template>
  <section aria-label="本机收票目录" class="watch">
    <div v-if="state?.bound" class="status">
      <div class="status-info" role="status">
        <b>{{ states[state.state] ?? '状态待核实' }}</b>
        <SiBadge v-if="state.recursive" tone="brand">已包含多级子文件夹</SiBadge>
        <span class="sub">待提交 {{ state.pending }} 个文件</span>
      </div>
      <el-button text :aria-expanded="manage" @click="manage = !manage">{{ manage ? '收起管理' : '管理目录' }}</el-button>
    </div>
    <div v-if="state && (!state.bound || manage)" class="setup">
      <div v-if="!state.bound" class="si-illus m-inv"><IllusFolder /></div>
      <div class="body">
        <strong v-if="!state.bound">在这台电脑自动收票</strong>
        <p>在本机固定磁盘选择收票文件夹，已有和新增的发票（PDF、OFD、XML、JPG、PNG、ZIP）将自动送公司服务器核对。</p>
        <p class="sub">支持按年份、月份或公司建立二级、三级等多级子文件夹（最多 48 层），同盘移动归档不会重复收票。</p>
        <p v-if="state.bound" class="sub">当前{{ state.recursive ? '包含' : '不含' }}子文件夹。离线待提交不代表已收录。</p>
        <div class="actions">
          <el-button :disabled="busy || (state.bound && state.pending > 0)" @click="act('bind')">
            {{ state.bound ? '更换本机目录' : '选择收票文件夹' }}
          </el-button>
          <el-checkbox v-model="recursive" :disabled="busy">{{ state.bound ? '新目录包含多级子文件夹' : '包含多级子文件夹' }}</el-checkbox>
        </div>
        <p v-if="state.bound && state.pending" class="sub">有文件待提交，提交后才能更换目录。</p>
        <div v-if="state.bound" class="actions">
          <el-button :disabled="busy" @click="act('pause')">{{ state.paused ? '恢复监听' : '暂停监听' }}</el-button>
          <el-button text :disabled="busy" @click="act('status')">刷新本机状态</el-button>
        </div>
      </div>
    </div>
    <p v-if="!state && busy" role="status">正在读取本机收票状态</p>
    <SiNotice v-if="error" type="warning" :title="error">
      <template #actions><el-button :disabled="busy" @click="act('status')">刷新本机状态</el-button></template>
    </SiNotice>
  </section>
</template>

<style scoped>
.watch { font: var(--si-font-body); color: var(--si-ink-2); }
.status, .status-info, .setup, .actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
.status { justify-content: space-between; border-block: 1px solid var(--si-hair-faint); padding-block: 8px; }
.setup { padding: 16px; background: var(--si-card-2); border-radius: var(--si-radius-md); margin-top: 8px; }
.si-illus { width: 128px; }
.body { flex: 1 1 320px; }
strong { font: var(--si-font-h3); color: var(--si-ink-1); }
.sub { font: var(--si-font-meta); color: var(--si-ink-3); }
.actions { margin-top: 12px; }
.actions :deep(.el-button) { margin-left: 0; }
p { margin: 4px 0 0; }
</style>
