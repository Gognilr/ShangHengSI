<script setup lang="ts">
import SiNotice from '@/components/ui/SiNotice.vue'
// 文件审核首页（V34-A-03；澄明二版 6.6）：标题与一句说明 + 纸叠拖放区 + 按天的最近审核 5 条。
// 拖入、点选或粘贴文件才建会话（不在进入页面时建空会话），上传后进入该会话的审核视图；底层仍是“工作空间就是会话”。
import { computed, onMounted, ref, watch } from 'vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import { platform } from '@/platform'
import type { StorageMode } from '@/platform/contracts'
import { useAuthStore } from '@/stores/auth'
import { supplyOriginal } from '@/utils/originals'
import { useRouter } from 'vue-router'
import { Check, ChevronRight, Ellipsis, FileText, HardDrive, Server, Upload } from '@lucide/vue'
import { assistantApi, type HistoryItem } from '@/api/assistant'
import { ApiError } from '@/api/http'
import { usePasteFiles } from '@/composables/usePasteFiles'
import { useSessionsStore } from '@/stores/sessions'
import SiIllus from '@/components/brand/illus/SiIllus.vue'
import TripTimeline, { type TimelineItem } from '@/components/TripTimeline.vue'
import SiTrip from '@/components/ui/SiTrip.vue'
import { MAX_FILE_MB } from '@/api/tasks'
import { docTypeLabel, stanceLabel } from '@/utils/labels'
import { rowTrip, type Trip } from '@/utils/trip'

const router = useRouter(), sessions = useSessionsStore()
const DOC = '.docx,.pdf,.xlsx,.doc,.wps,.rtf,.xls,.et,.jpg,.jpeg,.png'
const picker = ref<HTMLInputElement>(), dragging = ref(false)
const uploading = ref<number | null>(null), error = ref('')
const recent = ref<HistoryItem[]>([])
const recentLoading = ref(true), recentFailed = ref(false)

const auth = useAuthStore()
const storageMode = ref<StorageMode>('server'), storageBusy = ref(false), storageReady = ref(!platform.isDesktop)
const modeOptions = [
  { value: 'server', label: '服务器保留', icon: Server, description: '公司服务器按规定保存原件，换一台电脑也能继续查看。' },
  { value: 'local', label: '本地保留', icon: HardDrive, description: '原件留在这台电脑，仍会上传到公司内网服务器处理。服务器仅在处理期间保留加密副本。' },
] as const
const retentionOpen = ref(false), pendingMode = ref<StorageMode>('server')
const retentionError = ref('')
function openRetention(mode: StorageMode) {
  if (storageReady.value && storageMode.value === mode) return
  pendingMode.value = mode
  retentionError.value = ''
  retentionOpen.value = true
}
async function saveRetention() {
  if (await preference(pendingMode.value)) retentionOpen.value = false
}
let prefSeq = 0
async function preference(next?: StorageMode) {
  if (!platform.isDesktop || !auth.user?.id) return
  const owner = auth.user.id, seq = ++prefSeq
  storageBusy.value = true
  try {
    if (next === 'local') {
      // 3.9.0 的写偏好 IPC 自带首次原生确认。仅服务端升级时不调用这个旧写入口。
      const info = await platform.app.getAppInfo()
      if (seq !== prefSeq || auth.user?.id !== owner) return false
      const version = info?.version.match(/^(\d+)\.(\d+)\.(\d+)$/)
      const [major, minor, patch] = version?.slice(1).map(Number) ?? [0, 0, 0]
      if (!(major > 3 || (major === 3 && (minor > 9 || (minor === 9 && patch >= 1))))) {
        retentionError.value = '当前 Windows 客户端版本较早或无法核实。请更新至 3.9.1 或更高版本后再切换本地保留；原设置未改动。'
        return false
      }
    }
    const {mode} = await platform.originals.preference(owner, next)
    if (seq !== prefSeq || auth.user?.id !== owner) return false
    storageMode.value = mode
    storageReady.value = true
    error.value = ''
    return true
  } catch {
    if (seq === prefSeq) {
      const message = '无法确认本机原件设置。请重新选择保留方式或重新登录桌面端。'
      if (next && retentionOpen.value) retentionError.value = message
      else error.value = message
    }
    return false
  }
  finally { if (seq === prefSeq) storageBusy.value = false }
}
watch(() => auth.user?.id, () => {
  ++prefSeq; storageBusy.value = false; storageReady.value = !platform.isDesktop; storageMode.value = 'server'; retentionOpen.value = false
  if (auth.user?.id) void preference()
}, {immediate: true})
async function choose() {
  if (uploading.value !== null || !storageReady.value || storageBusy.value) return
  if (storageMode.value !== 'local') { picker.value?.click(); return }
  if (!auth.user) return
  const owner = auth.user.id
  uploading.value = 0; error.value = ''
  try {
    const created = await assistantApi.create('chat', true)
    const bound = await platform.originals.upload(owner, created.id)
    if (bound.status === 'cancelled') { await assistantApi.remove(created.id); return }
    if (bound.status !== 'ready') throw new Error('原件未绑定，请确认文件仍可读取后再选。')
    if (auth.user?.id !== owner) return
    sessions.markReview(created.id)
    await router.push({path: `/assistant/${created.id}`, query: {mode:'review'}})
    void sessions.refresh()
  } catch (e) { error.value = e instanceof ApiError ? e.message : '本机原稿未能绑定。请重新选择或检查连接。' }
  finally { uploading.value = null }
}
async function upload(files: File[]) {
  if (!files.length || uploading.value !== null || storageBusy.value || !storageReady.value) return
  if (storageMode.value === 'local') { error.value = '本地保留需要绑定原稿。请点击「选择文件」，从系统文件窗口选择同一份原稿。'; return }
  if (files.some(f => /\.(mp3|m4a|wav|amr|aac|mp4)$/i.test(f.name))) { error.value = '录音请到“会议纪要”中处理'; return }
  error.value = ''; uploading.value = 0
  incoming.value = files.map(f => ({ name: f.name, size: sizeText(f.size) }))
  try {
    const created = await assistantApi.create('chat', true)
    await assistantApi.addFiles(created.id, files, (loaded, total) => { uploading.value = Math.round(loaded / total * 100) })
    sessions.markReview(created.id)
    await router.push({ path: `/assistant/${created.id}`, query: { mode: 'review' } })
    void sessions.refresh()
  } catch (e) { error.value = e instanceof ApiError ? e.message : '上传失败，请稍后重试'; incoming.value = [] }
  finally { uploading.value = null }
}
function picked(event: Event) { const input = event.target as HTMLInputElement, list = Array.from(input.files ?? []); input.value = ''; void upload(list) }
function drop(event: DragEvent) { dragging.value = false; dragDepth = 0; void upload(Array.from(event.dataTransfer?.files ?? [])) }
let dragDepth = 0
function dragEnter() { dragDepth += 1; dragging.value = true }
function dragLeave() { dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) dragging.value = false }
usePasteFiles(files => void upload(files), () => uploading.value === null)

// 最近的审核：历史记录第一页中发起过审核的会话与旧审核任务，取前 5 条
async function loadRecent() {
  recentLoading.value = true
  recentFailed.value = false
  try { recent.value = (await assistantApi.history({ page: 1, type: 'review' })).items.slice(0, 5) }
  catch { recentFailed.value = true }
  finally { recentLoading.value = false }
}
onMounted(loadRecent)
// 每行（澄明二版 6.6）：按天的时间线，迷你往返线说进度，徽标只留结果的计数
const rows = computed<(TimelineItem & { row: HistoryItem })[]>(() => recent.value.map(row => {
  const trip = rowTrip(row)
  const finished = trip.state === 'done' || trip.state === 'partial'
  const badge = !finished ? null : row.high_count > 0 ? { text: `高 ${row.high_count}`, tone: 'danger' as const, dot: true }
    : row.latest_run_id && row.pending_count > 0 ? { text: `待处理 ${row.pending_count}`, tone: 'neutral' as const } : null
  const sub = [row.doc_type ? docTypeLabel(row.doc_type) : '', row.stance ? `${stanceLabel(row.stance)}立场` : '', row.run_count > 1 ? `第 ${row.run_count} 轮` : '', row.file_count > 1 ? `${row.file_count} 份文件` : ''].filter(Boolean).join(' · ')
  return { key: row.id, title: row.title, sub, trip, time: row.last_activity_at, mod: 'review' as const, badge, row }
}))
// 纸叠里正在上传的文件：从“读取”开始走
const incoming = ref<{ name: string; size: string }[]>([])
const incomingTrip = computed<Trip>(() => ({ mod: 'review', at: 0, state: 'run', note: uploading.value != null && uploading.value < 100 ? `上传 ${uploading.value}%` : '正在读取' }))
const sizeText = (n: number) => n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`
// “⋯ → 传新一稿”（V35-D-02）：选好文件后传进那次审核，直接认作主文件所在链最新一稿的下一稿，再打开该会话
const draftPicker = ref<HTMLInputElement>()
const draftTarget = ref<HistoryItem | null>(null)
async function pickDraft(row: HistoryItem) {
  if (uploading.value !== null) return
  try {
    const current = await assistantApi.get(row.id)
    const docs = current.files.filter(f => !f.media)
    let base = docs.find(f => f.is_main) ?? docs[0]
    const seen = new Set<string>()
    while (base && !seen.has(base.id)) { seen.add(base.id); const next = docs.find(f => f.prev_file_id === base!.id); if (!next) break; base = next }
    if (!base) return
    if (base.storage_mode === 'local' && platform.isDesktop && auth.user?.id) {
      uploading.value = 0
      const result = await platform.originals.upload(auth.user.id, row.id, base.id)
      if (result.status === 'ready') open(row)
      else if (result.status !== 'cancelled') error.value = '新稿未绑定，请重新选择。'
      return
    }
    draftTarget.value = row; draftPicker.value?.click()
  } catch { error.value = '无法读取本次审核的原件保留设置，请重试。' }
  finally { uploading.value = null }
}
async function draftPicked(event: Event) {
  const input = event.target as HTMLInputElement, file = input.files?.[0], row = draftTarget.value
  input.value = ''
  if (!file || !row || uploading.value !== null) return
  error.value = ''; uploading.value = 0
  try {
    const session = await assistantApi.get(row.id)
    const docs = session.files.filter(f => !f.media)
    let base = docs.find(f => f.is_main) ?? docs[0]
    for (let next = base && docs.find(f => f.prev_file_id === base!.id); next; next = docs.find(f => f.prev_file_id === base!.id)) base = next
    if (!base) throw new Error('这次审核里没有可对照的文件')
    if (base.storage_mode === 'local') await supplyOriginal(row.id, base.id, file, true)
    else await assistantApi.addFiles(row.id, [file], (loaded, total) => { uploading.value = Math.round(loaded / total * 100) }, [], base.id)
    sessions.markReview(row.id)
    await router.push({ path: `/assistant/${row.id}`, query: { mode: 'review' } })
  } catch (e) { error.value = e instanceof ApiError ? e.message : e instanceof Error ? e.message : '上传失败，请稍后重试' }
  finally { uploading.value = null }
}
function open(row: HistoryItem) {
  if (row.kind === 'session') void router.push({ path: `/assistant/${row.id}`, query: { mode: 'review' } })
  else void router.push(row.status === 'draft' ? { name: 'review-new', query: { task: row.id } } : { name: 'review-result', params: { taskId: row.id } })
}
</script>

<template>
  <div class="page review-home si-stagger">
    <header class="head">
      <h1 class="entry-title">文件审核</h1>
      <p class="entry-lede">文件由公司内网服务器读取和脱敏。需要外部 AI 审核时，经你确认后仅发送脱敏内容。</p>
    </header>
    <SiNotice v-if="error" type="error" :closable="false" :title="error" class="err" />
    <div v-if="platform.isDesktop" class="original-mode">
      <b id="retention-label">原件保留方式</b>
      <div class="mode-actions" role="group" aria-labelledby="retention-label">
        <button v-for="mode in modeOptions" :key="mode.value" type="button" class="mode-button"
          :class="{ selected: storageReady && storageMode === mode.value }" :aria-pressed="storageReady && storageMode === mode.value"
          :disabled="storageBusy || uploading !== null" @click="openRetention(mode.value)">
          <component :is="mode.icon" :size="16" :stroke-width="1.75" aria-hidden="true" />
          {{ mode.label }}
          <Check v-if="storageReady && storageMode === mode.value" :size="16" aria-hidden="true" />
        </button>
      </div>
    </div>
    <el-dialog v-if="platform.isDesktop" v-model="retentionOpen" title="选择原件保留方式" width="min(520px, 92vw)"
      append-to-body :close-on-click-modal="false" :close-on-press-escape="!storageBusy" :show-close="!storageBusy">
      <fieldset class="retention-options" :disabled="storageBusy">
        <legend class="sr-only">原件保留方式</legend>
        <label v-for="mode in modeOptions" :key="mode.value" class="retention-option" :class="{ selected: pendingMode === mode.value }">
          <input v-model="pendingMode" type="radio" name="original-retention" :value="mode.value">
          <component :is="mode.icon" :size="20" :stroke-width="1.75" aria-hidden="true" />
          <span>
            <b>{{ mode.label }}</b>
            <SiBadge v-if="mode.value === 'server'" tone="brand">默认 · 推荐</SiBadge>
            <span class="mode-description">{{ mode.description }}</span>
          </span>
        </label>
      </fieldset>
      <p class="mode-description">是否使用外部 AI 仍按本次审核的设置决定。</p>
      <SiNotice v-if="retentionError" type="error" :title="retentionError" />
      <template #footer>
        <el-button :disabled="storageBusy" @click="retentionOpen = false">取消</el-button>
        <el-button type="primary" :loading="storageBusy" @click="saveRetention">确认保留方式</el-button>
      </template>
    </el-dialog>
    <!-- 纸叠（二版 6.6）：拖入时最上一张抬起；松手后纸滑进来，下方出现这份文件的迷你往返线 -->
    <div class="pile si-hov" :class="{ dragging, busy: uploading !== null }" role="button" tabindex="0" :aria-disabled="uploading !== null || !storageReady || storageBusy" aria-label="选择要审核的文件"
      @click="choose()" @keydown.enter.self.prevent="choose()" @keydown.space.self.prevent="choose()" @dragenter.prevent="dragEnter" @dragover.prevent @dragleave="dragLeave" @drop.prevent="drop">
      <SiIllus kind="stack" :on="dragging || uploading !== null" class="pile-obj" />
      <div class="pile-b">
        <h2>{{ dragging ? '松开即可加入' : '把文件放到这叠纸上' }}</h2>
        <p class="ph">{{ storageMode === 'local' ? '点击选择文件，在当前电脑上绑定原稿。' : '也可以点击选择，或按 Ctrl+V 粘贴。一次可以放多份，会在同一次审核里一起看。' }}</p>
        <div class="pa"><el-button type="primary" size="large" :disabled="uploading !== null || !storageReady || storageBusy" @click.stop="choose()"><Upload :size="16" :stroke-width="1.75" />选择文件</el-button></div>
        <p class="pf">Word、PDF、扫描件、图片、Excel、WPS · 单个不超过 {{ MAX_FILE_MB }} MB</p>
        <TransitionGroup v-if="incoming.length" name="pile-in" tag="ul" class="pile-in" aria-live="polite">
          <li v-for="f in incoming" :key="f.name" class="pfile">
            <span class="mod-ic"><FileText :size="16" :stroke-width="1.75" /></span>
            <span class="pf-n"><b :title="f.name">{{ f.name }}</b><span class="num">{{ f.size }}</span></span>
            <SiTrip :trip="incomingTrip" />
          </li>
        </TransitionGroup>
      </div>
    </div>
    <input ref="picker" class="file-input" type="file" multiple :accept="DOC" @change="picked">
    <input ref="draftPicker" class="file-input" type="file" :accept="DOC" @change="draftPicked">
    <section class="recent" :aria-busy="recentLoading">
      <div class="recent-head"><h2>最近的审核</h2><router-link :to="{ name: 'history', query: { type: 'review' } }" class="all">全部历史<ChevronRight :size="14" :stroke-width="1.75" /></router-link></div>
      <p v-if="recentLoading" class="hint" role="status">正在读取最近的审核…</p>
      <div v-else-if="recentFailed" role="status" class="hint">暂时无法读取最近的审核。<el-button link type="primary" @click="loadRecent">重试</el-button></div>
      <p v-else-if="!rows.length" class="hint">暂无审核记录。</p>
      <TripTimeline v-else :items="rows" @open="it => open(it.row)">
        <template #actions="{ item }">
          <el-dropdown v-if="item.row.kind === 'session'" trigger="click" @command="() => pickDraft(item.row)">
            <button type="button" class="more" :aria-label="`${item.title} 的更多操作`"><Ellipsis :size="16" :stroke-width="1.75" /></button>
            <template #dropdown><el-dropdown-menu><el-dropdown-item command="draft">传新一稿</el-dropdown-item></el-dropdown-menu></template>
          </el-dropdown>
        </template>
      </TripTimeline>
    </section>
  </div>
</template>

<style scoped>
.original-mode { display:flex; align-items:center; flex-wrap:wrap; gap:12px; padding:8px 0 16px; color:var(--si-ink-1); font:var(--si-font-label); }
.mode-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.mode-button { display: inline-flex; align-items: center; gap: 8px; min-height: 36px; padding: 0 12px; border: 1px solid var(--si-hair-strong); border-radius: var(--si-radius-control); background: var(--si-surface-1); color: var(--si-ink-1); font: var(--si-font-label); cursor: pointer; }
.mode-button:hover, .retention-option:hover { background: var(--si-hover-bg); }
.mode-button:disabled { opacity: .6; cursor: default; }
.mode-button.selected, .retention-option.selected { color: var(--si-blue-ink); border-color: var(--si-brand-line); background: var(--si-blue-tint); }
.mode-button:focus-visible, .retention-option:has(:focus-visible) { outline: 2px solid var(--si-focus); outline-offset: 2px; }
.retention-options { display: grid; gap: 8px; min-width: 0; margin: 0; padding: 0; border: 0; }
.retention-option { display: flex; align-items: flex-start; gap: 12px; padding: 16px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-card); cursor: pointer; }
.retention-option input { margin: 4px 0 0; accent-color: var(--si-brand); }
.retention-option svg { flex: none; }
.retention-option b { margin-right: 8px; }
.mode-description { display: block; margin-top: 4px; color: var(--si-ink-3); font: var(--si-font-body); }
p.mode-description { margin: 12px 0 0; }
/* 入口页（澄明第七节模板 ②）：内容宽 960 */
.review-home { max-width: 960px; margin: 0 auto; padding: 48px 24px 64px; box-sizing: border-box; }
.head { margin-bottom: 24px; }
.entry-lede { margin-bottom: 0; }
.err { margin-bottom: 16px; }
.file-input { display: none; }
/* 纸叠：左插画 300、右说明；拖入时描边变衡青并带浅光晕 */
.pile { display: grid; grid-template-columns: 300px minmax(0, 1fr); gap: 32px; align-items: center; padding: 30px 32px 26px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-sheet); background: var(--si-surface-1); box-shadow: var(--si-shadow-1); cursor: pointer; transition: box-shadow var(--si-d3) var(--si-ease-out), border-color var(--si-d3) var(--si-ease-out); }
.pile:hover { box-shadow: var(--si-shadow-2); }
.pile:focus-visible { outline: 3px solid var(--si-ring); outline-offset: 2px; }
.pile.dragging { border-color: var(--si-brand-line); box-shadow: 0 0 0 4px var(--si-blue-tint), var(--si-shadow-2); }
.pile.busy { cursor: progress; }
.pile-obj { height: 170px; }
.pile h2 { margin: 0; color: var(--si-ink-1); font: var(--si-font-h2); font-size: calc(22px * var(--si-fs)); line-height: 1.4; }
.ph { margin: 6px 0 0; color: var(--si-ink-3); font: var(--si-font-body); }
.pa { display: flex; align-items: center; gap: 10px; margin-top: 18px; }
.pa :deep(.el-button > span) { gap: 6px; }
.pf { margin: 16px 0 0; color: var(--si-ink-3); font: var(--si-font-caption); }
.pile-in { display: flex; flex-direction: column; gap: 8px; margin: 12px 0 0; padding: 0; list-style: none; }
.pfile { display: flex; align-items: center; gap: 12px; padding: 10px 12px; border: 1px solid var(--si-hair-faint); border-radius: var(--si-radius-md); background: var(--si-card-2); }
.pile-in-enter-active { transition: transform 500ms var(--si-ease-out), opacity 500ms var(--si-ease-out); }
.pile-in-enter-from { opacity: 0; transform: translateY(-14px); }
html[data-fx="off"] .pile-in-enter-active { transition: none; }
.mod-ic { flex: none; display: grid; place-items: center; width: 32px; height: 32px; border-radius: var(--si-radius-control); background: var(--si-m-review-soft); color: var(--si-m-review); }
.pf-n { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.pf-n b { overflow: hidden; color: var(--si-ink-1); font: var(--si-font-label); font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
.pf-n span { color: var(--si-ink-3); font: var(--si-font-caption); }
.recent { margin-top: 44px; }
.recent-head { display: flex; align-items: baseline; justify-content: space-between; margin-bottom: 12px; }
.recent h2 { margin: 0; font: var(--si-font-h3); color: var(--si-ink-1); }
.all { display: inline-flex; align-items: center; gap: 2px; color: var(--si-ink-3); font: var(--si-font-label-sm); text-decoration: none; }
.all:hover { color: var(--si-blue-ink); }
.more { display: grid; place-items: center; width: 28px; height: 28px; border: 0; border-radius: var(--si-radius-sm); background: transparent; color: var(--si-ink-3); cursor: pointer; }
.more:hover { background: var(--si-hover-bg); color: var(--si-ink-1); }
@media (max-width: 900px) { .pile { grid-template-columns: minmax(0, 1fr); } .pile-obj { height: 120px; } }
</style>
