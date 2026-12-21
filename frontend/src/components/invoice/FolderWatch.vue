<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { FolderOpen } from '@lucide/vue'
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
      <div class="status-main">
        <div class="bound-dir" :title="state.root_path || '本机已绑定目录'">
          <FolderOpen :size="16" class="dir-icon" aria-hidden="true" />
          <span class="dir-label">当前绑定目录</span>
          <code class="dir-path">{{ state.root_path || '本机已绑定目录' }}</code>
        </div>
        <div class="status-info" role="status">
          <b>{{ states[state.state] ?? '状态待核实' }}</b>
          <SiBadge v-if="state.recursive" tone="brand">已包含多级子文件夹</SiBadge>
          <span class="sub">待提交 {{ state.pending }} 个文件</span>
        </div>
      </div>
      <div class="status-actions">
        <el-button text :disabled="busy" @click="act('pause')">{{ state.paused ? '恢复监听' : '暂停监听' }}</el-button>
        <el-button text :aria-expanded="manage" @click="manage = !manage">{{ manage ? '收起变更' : '变更目录' }}</el-button>
      </div>
    </div>
    <div v-if="state && !state.bound" class="setup">
      <div class="si-illus m-inv"><IllusFolder /></div>
      <div class="body">
        <strong>在这台电脑自动收票</strong>
        <p>在本机固定磁盘选择收票文件夹，已有和新增的发票（PDF、OFD、XML、JPG、PNG、ZIP）将自动送公司服务器核对。</p>
        <p class="sub">支持按年份、月份或公司建立二级、三级等多级子文件夹（最多 48 层），同盘移动归档不会重复收票；压缩包内 Word、Excel 等非发票办公文档将自动忽略。</p>
        <div class="actions">
          <el-button :disabled="busy" @click="act('bind')">选择收票文件夹</el-button>
          <el-checkbox v-model="recursive" :disabled="busy">包含多级子文件夹</el-checkbox>
        </div>
      </div>
    </div>
    <div v-if="state?.bound && manage" class="setup">
      <div class="body">
        <strong>变更本机收票目录</strong>
        <p>变更不会删除原目录中的任何文件，原目录已收录的发票与风险记录会保留在「本人历史」中；若新目录为原目录搬家，已收录的同内容原件不会误报重复。</p>
        <p class="sub">当前{{ state.recursive ? '包含' : '不含' }}多级子文件夹。离线待提交不代表已收录。</p>
        <div class="actions">
          <el-button :disabled="busy || state.pending > 0" @click="act('bind')">选择新收票文件夹</el-button>
          <el-checkbox v-model="recursive" :disabled="busy">新目录包含多级子文件夹</el-checkbox>
          <el-button text :disabled="busy" @click="act('status')">刷新本机状态</el-button>
        </div>
        <p v-if="state.pending" class="sub">原目录还有 {{ state.pending }} 个文件待提交，请等待提交完成后再变更目录。</p>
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
.status, .status-info, .status-actions, .bound-dir, .setup, .actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
.status { justify-content: space-between; border-block: 1px solid var(--si-hair-faint); padding-block: 10px; }
.status-main { display: grid; gap: 4px; min-width: 0; flex: 1 1 320px; }
.bound-dir { gap: 6px; min-width: 0; }
.dir-icon { flex: none; color: var(--si-brand); }
.dir-label { font: var(--si-font-meta); color: var(--si-ink-3); flex: none; }
.dir-path { font-family: var(--si-font-mono); font-size: 13px; color: var(--si-ink-1); background: var(--si-surface-2); padding: 2px 8px; border-radius: var(--si-radius-sm); overflow-wrap: anywhere; }
.status-actions { flex: none; gap: 4px; }
.status-actions :deep(.el-button) { margin-left: 0; }
.setup { padding: 16px; background: var(--si-card-2); border-radius: var(--si-radius-md); margin-top: 8px; }
.si-illus { width: 128px; }
.body { flex: 1 1 320px; }
strong { font: var(--si-font-h3); color: var(--si-ink-1); }
.sub { font: var(--si-font-meta); color: var(--si-ink-3); }
.actions { margin-top: 12px; }
.actions :deep(.el-button) { margin-left: 0; }
p { margin: 4px 0 0; }
</style>
