<script setup lang="ts">
import { platform } from '@/platform'
import { useAuthStore } from '@/stores/auth'
import OriginalBadge from '@/components/result/OriginalBadge.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import DialogBackHeader from '@/components/ui/DialogBackHeader.vue'
import { computed, nextTick, ref, onBeforeUnmount, onMounted, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { assistantApi, confirmationTask, type MessageSource, type Session, type SessionFile, type SourceDetail } from '@/api/assistant'
import ResultCanvas from '@/components/result/ResultCanvas.vue'
import { saveBlob } from '@/utils/save'
import { useSessionRead } from '@/composables/useSessionRead'
import TranscriptEditor from './TranscriptEditor.vue'
import MediaRow from './MediaRow.vue'
import LocalCheckList from '@/components/result/LocalCheckList.vue'
import ZoneHeader from '@/components/ui/ZoneHeader.vue'
import type { Stance } from '@/api/tasks'
import { ApiError } from '@/api/http'
import { assistantStatusLabel, statusTag } from '@/utils/labels'
import EmptyState from '@/components/EmptyState.vue'
import WorkFolderBar from '@/components/WorkFolderBar.vue'
import { FileText } from '@lucide/vue'
import SiScanDoc from '@/components/brand/SiScanDoc.vue'
import ConfirmWorkbench from '@/components/ConfirmWorkbench.vue'
import RedactionExportDialog from '@/components/RedactionExportDialog.vue'
// V31-U5：不再常驻右栏，改为标题栏“文件 N”打开的抽屉；确认、校对与上传由输入框直接调用（defineExpose）
const props = defineProps<{ session: Session; open: boolean; reviewMode?: boolean; continueQuestion?: boolean }>()
const emit = defineEmits<{ refresh: []; 'update:open': [value: boolean]; 'review-confirm': []; 'attachments-confirmed': []; 'cancel-waiting': [] }>()
const upload = ref<HTMLInputElement>(), busy = ref(false), error = ref(''), confirmOpen = ref(false), outboundOpen = ref(false), outbound = ref(''), agentExportOpen = ref(false)
const transcriptFile = ref<SessionFile | null>(null)
const currentTranscript = computed(() => props.session.files.find(f => f.id === transcriptFile.value?.id) ?? transcriptFile.value)
const uploadProgress = ref<number | null>(null), localOpen = ref(false)
const { read: loadLocal, items: findings, error: localError, loadKey, invalidate } = useSessionRead()
const audioExts = ['mp3','m4a','wav','amr','aac','mp4']
const docAccept = '.docx,.pdf,.xlsx,.doc,.wps,.rtf,.xls,.et,.jpg,.jpeg,.png', audioAccept = '.mp3,.m4a,.wav,.amr,.aac,.mp4'
const accept = computed(() => docAccept + (props.session.asr_enabled && props.session.purpose === 'meeting' ? ',' + audioAccept : ''))
// 从模板卡片或输入区“加入录音”打开时只收录音
const pickAccept = ref('')
// 本页加入的文件解析 / 转写完成后，直接打开校对或确认脱敏，不让用户自己去找按钮（V31Q-92）
const guided = ref(false)
const certain = computed(() => findings.value.filter(f => f.check_code !== 'L-INFO'))
const unverified = computed(() => findings.value.length - certain.value.length)
const counts = computed(() => ['high','medium','low'].map(level => certain.value.filter(f => f.severity === level).length))
// 文件抽屉未展开时，交给结果页按需读取；打开时与结果列表共用同一份进行中或已成功的校验。
watch([() => props.open, loadKey], ([open], prev) => {
  if (!open || !['active','awaiting_confirm'].includes(props.session.status)) return
  if (!prev?.[0] && localError.value) {
    invalidate() // 首次加载失败后重新打开抽屉时重置错误，由递增后的 loadKey 统一触发重读
    return
  }
  void loadLocal().catch(() => { /* 错误由抽屉单独展示 */ })
}, { immediate: true })
const now = ref(Date.now()), parsingStart = ref(Date.now())
watch(() => props.session.status, status => {
  if (status === 'parsing') {
    const started = new Date(props.session.last_activity_at).getTime()
    parsingStart.value = Number.isFinite(started) ? started : Date.now()
  }
}, { immediate: true })
const timer = setInterval(() => { now.value = Date.now() }, 1000)
onBeforeUnmount(() => clearInterval(timer))
const elapsed = computed(() => Math.max(0, Math.floor((now.value - parsingStart.value) / 1000)))
const pending = computed(() => props.session.files.filter(file => !file.confirmed_at))
const canUpload = computed(() => !busy.value && props.session.status === 'active' && !props.session.generating && !props.session.review_running && !props.session.original_deleted && props.session.files.length < 10)
const canStance = computed(() => props.session.status === 'active' && !props.session.files.some(file => file.confirmed_at) && !props.session.original_deleted)
const task = computed(() => confirmationTask(props.session))
// 这些操作大多从输入框、审核页直接调用，抽屉没开时错误写在抽屉里看不到，同时弹出提示
function fail(message: string) {
  error.value = message
  if (!props.open) ElMessage.error(message)
}
async function perform(action: () => Promise<unknown>) {
  if (busy.value) return
  busy.value = true; error.value = ''
  try { await action(); emit('refresh') }
  catch (e) { fail(e instanceof ApiError ? e.message : '处理失败，请重试') }
  finally { busy.value = false }
}
const ownerAuth = useAuthStore()
const localSession = computed(() => props.session.files.some(f => !f.media && f.storage_mode === 'local'))
async function addList(files: File[]) {
  if (localSession.value) { fail(platform.isDesktop ? '请点「加入文件」从系统窗口绑定原稿，不会将拖入的文件改为服务器保留。' : '此审核的原件由桌面端保留。请在桌面端加入附件，或从原件提示临时提供匹配原稿。'); return }
  if (files.length > 5 || files.length + props.session.files.length > 10) { fail('每次最多加入 5 个文件，会话合计最多 10 个文件'); return }
  for (const file of files) {
    const ext = file.name.split('.').pop()?.toLowerCase() ?? ''
    if (audioExts.includes(ext) && props.session.purpose !== 'meeting') { fail('录音请到“会议纪要”中处理'); return }
    if (!accept.value.split(',').includes('.' + ext)) { fail('不支持该文件格式'); return }
    if (audioExts.includes(ext) && !props.session.asr_enabled) { fail('录音转写未启用，请联系管理员'); return }
    if (file.size > (audioExts.includes(ext) ? 500 : 30) * 1024 * 1024) { fail(audioExts.includes(ext) ? '录音单个不能超过 500 MB' : '文档单个不能超过 30 MB'); return }
  }
  if (files.filter(f => audioExts.includes(f.name.split('.').pop()?.toLowerCase() ?? '')).length > 1) { fail('一次最多加入 1 个录音'); return }
  if (files.length && canUpload.value) {
    uploadProgress.value = 0
    try { await perform(() => assistantApi.addFiles(props.session.id, files, (loaded,total) => { uploadProgress.value = Math.round(loaded / total * 100) })); if (!error.value && !props.reviewMode) guided.value = true }  // 审核视图里确认页内嵌在页面中，不弹全屏（V321-E-06）
    finally { uploadProgress.value = null }
  }
}
async function added(event: Event) {
  const input = event.target as HTMLInputElement, files = Array.from(input.files ?? [])
  input.value = ''; pickAccept.value = ''
  await addList(files)
}
async function remove(file: SessionFile) {
  const message = file.confirmed_at
    ? `移除“${file.original_name}”后，后续提问不再使用它；已有的问答和代号对照保留，历史回复仍能还原。`
    : `将移除“${file.original_name}”及其解析与脱敏数据，无法恢复。`
  try { await ElMessageBox.confirm(message, '从会话移除文件', { type: 'warning', confirmButtonText: '移除', cancelButtonText: '取消' }) }
  catch { return }
  await perform(() => assistantApi.removeFile(props.session.id, file.id))
}
async function stance(value: Stance) { await perform(() => assistantApi.patch(props.session.id, { stance: value })) }
async function showOutbound() {
  await perform(async () => { const data = await assistantApi.outbound(props.session.id); outbound.value = data.text; outboundOpen.value = true })
}
async function retryMedia(file: SessionFile) { await perform(() => assistantApi.retranscribe(props.session.id, file.id)) }
async function downloadTranscript(file: SessionFile) { await perform(async () => { const data = await assistantApi.transcript(props.session.id, file.id); await saveBlob(data.blob, data.filename) }) }
function confirmed() {
  confirmOpen.value = false
  if (!props.continueQuestion) ElMessage.success('脱敏已保存，可在输入框发送提问')
  emit('attachments-confirmed')
}
function setConfirmOpen(value: boolean) {
  confirmOpen.value = value
  if (!value) emit('cancel-waiting')
}
watch(() => props.reviewMode, review => {
  if (review) { confirmOpen.value = false; guided.value = false }
})
watch(() => props.session.status, status => {
  if (!guided.value || status !== 'awaiting_confirm') return
  guided.value = false
  openConfirm()
})
async function pick(kind: 'doc' | 'audio') {
  if (!canUpload.value) return
  if (localSession.value) {
    const owner = ownerAuth.user?.id
    if (!platform.isDesktop || !owner) { fail('请在桌面端向这次本地保留审核加入附件。'); return }
    await perform(async () => {
      const result = await platform.originals.upload(owner, props.session.id)
      if (result.status !== 'ready' && result.status !== 'cancelled') fail('文件未绑定，请检查原稿后重试。')
    })
    return
  }
  pickAccept.value = kind === 'audio' ? audioAccept : ''
  await nextTick(); upload.value?.click()
}
function openTranscript(file: SessionFile) { transcriptFile.value = file }
function openConfirm() {
  if (props.reviewMode) {
    emit('update:open', false)
    emit('review-confirm')
    return
  }
  const audio = pending.value.find(f => f.media?.stage === 'done')
  if (audio) transcriptFile.value = audio; else confirmOpen.value = true
}
// 回复依据（V321-E-13）：原文段落在只读画布中定位并闪烁高亮；知识库、法条在“依据”抽屉中显示原文
const readerOpen = ref(false), reader = ref<InstanceType<typeof ResultCanvas>>()
const nodeLoader = (_id: string, fid: string) => assistantApi.nodes(props.session.id, fid)
const rawLoader = (_id: string, fid: string) => assistantApi.raw(props.session.id, fid)
async function locate(loc: string) {
  readerOpen.value = true
  await nextTick()
  await reader.value?.locate(loc)
}
// 依据就地浮在被点的锚点旁（一条法条或片段很短，不用整列抽屉遮住讨论与原文）；点外面或 Esc 关闭
const sourceOpen = ref(false), sourceLoading = ref(false), sourceError = ref(''), source = ref<SourceDetail | null>(null), sourceLabel = ref('')
const sourceAnchor = ref<HTMLElement>()
let sourceVersion = 0
async function showSource(mid: number, item: MessageSource, anchor: HTMLElement) {
  const version = ++sourceVersion
  if (sourceOpen.value && sourceAnchor.value === anchor) { sourceOpen.value = false; return }
  sourceAnchor.value = anchor; sourceOpen.value = true; sourceLabel.value = item.label; source.value = null; sourceError.value = ''; sourceLoading.value = true
  try { const data = await assistantApi.source(props.session.id, mid, item.ref); if (version === sourceVersion) source.value = data }
  catch (e) { if (version === sourceVersion) sourceError.value = e instanceof ApiError ? e.message : '依据读取失败，请重试' }
  finally { if (version === sourceVersion) sourceLoading.value = false }
}
const sourceKind = { para: '原文', kb: '公司知识库', law: '法条' } as const
function closeOutside(event: Event) {
  const target = event.target as Element | null
  if (sourceOpen.value && !target?.closest('.source-pop') && !sourceAnchor.value?.contains(target)) sourceOpen.value = false
}
function closeOnEscape(event: KeyboardEvent) { if (event.key === 'Escape' && sourceOpen.value) { sourceOpen.value = false; sourceAnchor.value?.focus() } }
onMounted(() => { document.addEventListener('mousedown', closeOutside, true); document.addEventListener('keydown', closeOnEscape) })
onBeforeUnmount(() => { document.removeEventListener('mousedown', closeOutside, true); document.removeEventListener('keydown', closeOnEscape) })
defineExpose({ pick, openConfirm, openTranscript, remove, addList, uploadProgress, retryMedia, locate, showSource })
</script>
<template>
  <div class="file-host">
  <el-drawer :model-value="open" title="本会话的文件" size="360px" append-to-body @update:model-value="emit('update:open', $event)">
  <div class="files" @dragover.prevent @drop.prevent="canUpload && addList(Array.from($event.dataTransfer?.files ?? []))">
    <div class="file-heading"><h2>文件（{{ session.files.length }}）</h2><el-button size="small" :disabled="!canUpload" :loading="busy" @click="pick('doc')">加入文件</el-button><input ref="upload" class="file-input" type="file" multiple :accept="pickAccept || accept" @change="added"></div>
    <div v-if="uploadProgress !== null" role="status"><el-progress :percentage="uploadProgress" /><p class="hint">正在上传 {{ uploadProgress }}%</p></div>
    <WorkFolderBar v-if="!localSession" :disabled="!canUpload" @add="addList" />
    <p v-if="session.purpose !== 'meeting'" class="hint">录音请到“会议纪要”中处理</p>
    <p v-if="!canUpload" class="hint">{{ session.original_deleted ? '原件已按保留期限删除，本会话只能查看' : session.status !== 'active' ? '处理完成后可以继续加入文件' : session.generating ? '回复完成后可以继续加入文件' : session.review_running ? '审核进行中，完成后可以继续加入文件' : busy ? '正在处理，请稍候' : '每会话最多 10 个文件' }}</p>
    <SiNotice v-if="error" :title="error" type="error" :closable="false" />
    <template v-if="session.status === 'parsing' && session.files.some(f => !f.media)"><h3>正在本机解析文件</h3><div class="scan-wrap"><SiScanDoc :active="true" /></div><p class="hint num">已用 {{ elapsed }} 秒</p><p class="hint">在本机读取正文并识别敏感信息，可以离开页面稍后继续。</p></template>
    <SiNotice v-if="session.error_message" :title="session.error_message" type="error" :closable="false" />
    <div v-for="file in session.files" :key="file.id" class="file-row">
      <span class="file-badge">{{ file.media ? '音频' : file.ext.toUpperCase() }}</span><div class="file-info"><div class="file-name">{{ file.original_name }} <OriginalBadge v-if="reviewMode && !file.media" :mode="file.storage_mode" /></div><MediaRow v-if="file.media" :file="file" :busy="busy" @transcript="transcriptFile = file" @retry="retryMedia(file)" @download="downloadTranscript(file)" /><SiBadge v-else :tone="statusTag(file.confirmed_at ? 'confirmed' : session.status).type" :plain="statusTag(file.confirmed_at ? 'confirmed' : session.status).effect === 'plain'">{{ file.confirmed_at ? '已确认' : assistantStatusLabel(session.status) }}</SiBadge><p v-for="warning in file.warnings" :key="warning" class="warning">{{ warning }}</p></div>
      <el-button v-if="!file.in_review && session.status !== 'parsing' && !session.generating && !session.review_running" link type="danger" :disabled="busy" @click="remove(file)">移除</el-button>
    </div>
    <EmptyState v-if="!session.files.length" compact :icon="FileText" title="还没有文件" description="加入文件后，在本机解析与脱敏。" />
    <el-button v-if="session.status === 'awaiting_confirm'" type="primary" @click="openConfirm">确认脱敏（{{ pending.length }} 个文件）</el-button>
    <SiNotice v-if="localError" :title="localError" type="error" :closable="false" />
    <div v-if="findings.length" class="session-settings"><ZoneHeader kind="local" :count="certain.length" /><p>高 {{ counts[0] }} · 中 {{ counts[1] }} · 低 {{ counts[2] }}</p><p v-if="unverified" class="hint">无法核验 {{ unverified }} 项</p><el-button link @click="localOpen = true">查看</el-button><p class="hint">发给模型的只有不含金额的摘要</p></div>
    <div class="session-settings"><h3>会话设置</h3><label>我方立场</label><el-select :model-value="session.stance" :disabled="!canStance || busy" @change="stance"><el-option label="销售" value="sales" /><el-option label="采购" value="purchase" /><el-option label="其他" value="other" /></el-select><p class="hint">第一个文件确认后不能修改立场</p><p>本会话代号 <span class="num">{{ session.code_count }}</span> 个</p><el-button :disabled="busy || session.status === 'parsing'" @click="showOutbound">查看外发文本</el-button><el-button v-if="ownerAuth.can('use.export') && session.files.length" :disabled="busy || session.status === 'parsing'" @click="agentExportOpen = true">导出脱敏稿 / 还原</el-button><p class="hint">发给模型的只有脱敏后的文字，回复在本机还原</p></div>
  </div>
  </el-drawer>
    <el-drawer append-to-body v-model="localOpen" title="本地校验" size="560px" destroy-on-close><LocalCheckList :loader="loadLocal" :load-key="loadKey" readonly-locations /></el-drawer>
    <el-dialog append-to-body :model-value="!!transcriptFile" fullscreen destroy-on-close :close-on-click-modal="false" @update:model-value="!$event && (transcriptFile = null)"><template #header="{ close }"><DialogBackHeader :title="`校对逐字稿 · ${currentTranscript?.original_name ?? ''}`" back="返回对话" @close="close" /></template><div class="transcript-frame"><TranscriptEditor v-if="currentTranscript && transcriptFile" :session="session" :file="currentTranscript" @refresh="emit('refresh')" @confirm="transcriptFile = null; confirmOpen = true" /></div></el-dialog>
    <el-dialog append-to-body :model-value="confirmOpen" fullscreen destroy-on-close :close-on-click-modal="false" @update:model-value="setConfirmOpen"><template #header="{ close }"><DialogBackHeader title="确认脱敏" back="返回对话" @close="close" /></template><div class="confirmation"><ConfirmWorkbench :task="task" mode="assistant" :continue-question="continueQuestion" @cancel-waiting="emit('cancel-waiting')" @confirmed="confirmed" @stale="emit('refresh')" /></div></el-dialog>
    <el-dialog append-to-body v-model="outboundOpen" title="查看外发文本" width="960px"><pre>{{ outbound }}</pre></el-dialog>
    <RedactionExportDialog v-if="ownerAuth.can('use.export')" v-model="agentExportOpen" :task-id="session.id" />
    <el-dialog append-to-body v-model="readerOpen" fullscreen :close-on-click-modal="false"><template #header="{ close }"><DialogBackHeader title="查看原文" back="返回对话" @close="close" /></template><div class="reader-frame"><ResultCanvas ref="reader" :key="`${session.id}:${session.material_version}`" :task="task" :note="null" :annotations="[]" :local-locs="[]" selected-finding-id="" :raw-highlight="[]" :ask-enabled="false" :node-loader="nodeLoader" :raw-loader="rawLoader" /></div></el-dialog>
    <el-popover :visible="sourceOpen" :virtual-ref="sourceAnchor" virtual-triggering placement="bottom-start" :width="380" popper-class="source-pop">
      <div v-loading="sourceLoading" class="source-body" role="dialog" :aria-label="source ? sourceKind[source.kind] : '依据'">
        <SiNotice v-if="sourceError" :title="sourceError" type="error" :closable="false" />
        <template v-else-if="source"><p class="source-kind">{{ sourceKind[source.kind] }}</p><p class="source-title">{{ source.title }}</p><p class="source-text">{{ source.text }}</p><div v-if="source.kind !== 'law'" class="source-foot"><span class="hint">本机原文，发给模型的是脱敏后的文字</span></div></template>
        <p v-else-if="!sourceLoading" class="hint">{{ sourceLabel }}</p>
      </div>
    </el-popover>
  </div>
</template>
<style scoped>
.files { min-height: 0; }
.scan-wrap { display: flex; justify-content: center; margin: 16px 0; }
.file-heading { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
h2 { font: var(--si-font-h2); margin: 0; }
h3 { font: var(--si-font-h3); }
.file-input { display: none; }
.file-row { display: flex; align-items: flex-start; gap: 8px; padding: 16px 0; border-bottom: 1px solid var(--el-border-color-lighter); }
.file-info { flex: 1; min-width: 0; }
.file-name { overflow-wrap: anywhere; font: var(--si-font-body); }
.file-badge { flex: none; border-radius: var(--el-border-radius-base); background: var(--el-fill-color-light); padding: 4px 8px; font: var(--si-font-caption); }
.warning { color: var(--el-color-warning); font: var(--si-font-caption); }
.session-settings { margin-top: 24px; padding-top: 24px; border-top: 1px solid var(--el-border-color-light); }
.session-settings label { display: block; margin-bottom: 8px; }
.confirmation { height: calc(100vh - 110px); max-width: 1600px; margin: auto; }
.transcript-frame { height: calc(100vh - 100px); }
.reader-frame { height: calc(100vh - 100px); max-width: 1200px; margin: auto; }
.source-body { min-height: 48px; }
.source-kind { margin: 0; font: var(--si-font-caption); color: var(--si-blue); }
.source-title { margin: 2px 0 8px; font: var(--si-font-body); font-weight: 600; color: var(--el-text-color-primary); }
.source-text { margin: 0; max-height: 240px; overflow-y: auto; white-space: pre-wrap; overflow-wrap: anywhere; font: var(--si-font-body); color: var(--si-text-reading); }
.source-foot { display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-top: 10px; padding-top: 8px; border-top: 1px solid var(--el-border-color-lighter); font: var(--si-font-meta); }
pre { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 65vh; overflow-y: auto; font: var(--si-font-body); }
</style>
