<script setup lang="ts">
import SiStack from '@/components/ui/SiStack.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import { nextTick, computed, watch, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox, type UploadUserFile } from 'element-plus'
import EmptyState from '@/components/EmptyState.vue'
import TableSkeleton from '@/components/TableSkeleton.vue'
import SettingSection from '@/components/SettingSection.vue'
import { useTableMaxHeight } from '@/utils/tableHeight'
import { ApiError } from '@/api/http'
import { lawsApi, type LawRow, type LawImport } from '@/api/laws'
import { lawsyncApi, type LawsyncSettings } from '@/api/admin'
import { useAuthStore } from '@/stores/auth'
import { useAutoSave } from '@/utils/autosave'
import SaveState from '@/components/SaveState.vue'
import { LAW_STATUS, LAWSYNC_INTERVAL, LAW_IMPORT_STATUS, LAW_IMPORT_KIND, LAW_SOURCE, LAW_FIELD, toOptions } from '@/utils/labels'
import { formatDate, formatDateTime } from '@/utils/time'

const auth = useAuthStore()
const canView = computed(() => auth.can('content.laws', 'sys.lawsync'))
const canSync = computed(() => auth.can('sys.lawsync'))
const rows = ref<LawRow[]>([])
const records = ref<LawImport[]>([])
const counts = ref<Record<string, number>>({})
const readable = ref<Record<string, number>>()
const coverage = computed(() => {
  const data = readable.value
  if (!data || error.value) return []
  return (['total', 'valid'] as const).map(key => {
    const all = counts.value[key]
    const found = data[key]
    return {
      label: key === 'total' ? '全库' : '现行有效', all, found,
      segments: [
        { key: 'available', label: '可阅读', value: found, color: 'var(--si-brand-2)' },
        { key: 'missing', label: '仅目录', value: all - found, color: 'var(--si-hair-strong)' },
      ],
    }
  })
})
const total = ref(0)
const reading = ref<LawRow | null>(null)
const readerOpen = ref(false)
const articles = ref<{ seq: number; text: string }[]>([])
const textLoading = ref(false)
const textError = ref('')
const keyword = ref('')
const activeMatch = ref(0)
const readerBody = ref<HTMLElement | null>(null)
let readRequest = 0

async function openLaw(row: LawRow) {
  const request = ++readRequest
  reading.value = row
  readerOpen.value = true
  articles.value = []
  keyword.value = ''
  textError.value = ''
  textLoading.value = true
  try {
    const result = await lawsApi.fulltext(row.id)
    if (request === readRequest) {
      articles.value = result.articles
      row.has_fulltext = result.articles.length > 0
    }
  } catch {
    if (request === readRequest) textError.value = '未能读取全文，请重试。'
  } finally {
    if (request === readRequest) textLoading.value = false
  }
}

const markedArticles = computed(() => {
  const term = keyword.value.trim()
  let count = 0
  const rows = articles.value.map(article => {
    if (!term) return { seq: article.seq, parts: [{ text: article.text, hit: 0 }] }
    const parts = []
    let start = 0
    let found = article.text.indexOf(term)
    while (found >= 0) {
      parts.push({ text: article.text.slice(start, found), hit: 0 }, { text: term, hit: ++count })
      start = found + term.length
      found = article.text.indexOf(term, start)
    }
    parts.push({ text: article.text.slice(start), hit: 0 })
    return { seq: article.seq, parts }
  })
  return { rows, count }
})

async function jumpMatch(position: number) {
  const count = markedArticles.value.count
  activeMatch.value = count ? ((position - 1 + count) % count) + 1 : 0
  await nextTick()
  readerBody.value?.querySelector(`[data-match="${activeMatch.value}"]`)?.scrollIntoView({ block: 'nearest' })
}
watch(markedArticles, () => void jumpMatch(1))

const filter = reactive({ q: '', category: '', status: '', fulltext: '', page: 1, page_size: 20 })
const enabled = ref(false)
const settingsLoaded = ref(false)
const loading = ref(false)
const loaded = ref(false)
const tableMax = useTableMaxHeight(420)
const saving = ref(false)
const error = ref('')
const detail = ref<LawImport | null>(null)
const detailOpen = ref(false)
const detailLoading = ref(false)
const detailError = ref('')
const uploadOpen = ref(false)
const kind = ref<'catalog' | 'fulltext'>('catalog')
const status = ref('')
const files = ref<UploadUserFile[]>([])
const uploadError = ref('')
const pending = computed(() => records.value.some(r => ['parsing', 'pending'].includes(r.status)))
const fulltextCount = computed(() => rows.value.filter(r => r.has_fulltext).length)
const err = (e: unknown) => e instanceof ApiError ? e.message : '请求失败，请稍后重试'
let timer: ReturnType<typeof setInterval> | null = null
let active = true
let reloadQueued = false

async function load(silent = false) {
  if (loading.value) { reloadQueued = true; return }
  loading.value = true
  if (!silent && !loaded.value) error.value = ''
  try {
    const [list, imports, settings] = await Promise.all([
      canView.value ? lawsApi.list(filter) : Promise.resolve(null),
      canSync.value ? lawsApi.imports() : Promise.resolve(null),
      canSync.value ? lawsApi.settings() : Promise.resolve(null),
    ])
    if (!active) return
    if (list) {
      rows.value = list.items; total.value = list.total; counts.value = list.counts; readable.value = list.readable
    }
    if (imports) records.value = imports.items
    if (settings) { enabled.value = settings.refs_enabled; settingsLoaded.value = true }
    error.value = ''
    if (canSync.value && detailOpen.value && detail.value?.status === 'parsing') await loadDetail(detail.value.id)
  } catch (e) { error.value = `未能刷新法规库，当前列表可能已过期：${err(e)}。请刷新后重试。` }
  finally {
    loading.value = false
    loaded.value = true
    if (reloadQueued && active) { reloadQueued = false; void load() }
  }
}
async function search() { filter.page = 1; await load() }
async function saveSetting(value: string | number | boolean) {
  saving.value = true
  try { enabled.value = (await lawsApi.saveSettings(Boolean(value))).refs_enabled; ElMessage.success('已保存') }
  catch (e) { enabled.value = !Boolean(value); ElMessage.error(err(e)) }
  finally { saving.value = false }
}
async function editReplacement(row: LawRow) {
  try {
    const answer = await ElMessageBox.prompt('填写现行规定的标题，留空可清除。', '编辑替代法规', {
      inputValue: row.replaced_by ?? '', inputValidator: v => v.length <= 300 || '最多 300 字', confirmButtonText: '保存', cancelButtonText: '取消',
    })
    await lawsApi.update(row.id, answer.value); ElMessage.success('已保存'); await load()
  } catch (e) { if (e instanceof Error) ElMessage.error(err(e)) }
}
function openUpload(value: 'catalog' | 'fulltext') {
  kind.value = value; status.value = ''; files.value = []; uploadError.value = ''; uploadOpen.value = true
}
async function upload() {
  const selected = files.value.flatMap(f => f.raw ? [f.raw] : [])
  if (!selected.length || (kind.value === 'catalog' && !status.value)) { uploadError.value = '请选择文件和目录时效性'; return }
  if (kind.value === 'fulltext' && selected.length !== 1) { uploadError.value = '请选择一个全文 ZIP 压缩包'; return }
  if (kind.value === 'catalog' && selected.some(f => f.size > 5 * 1024 ** 2)) { uploadError.value = '每个目录文件最多 5 MB'; return }
  saving.value = true; uploadError.value = ''
  try {
    const result = await lawsApi.upload(kind.value, status.value, selected)
    uploadOpen.value = false; ElMessage.success('文件已上传，解析后请确认差异'); await load(); await loadDetail(result.id)
  } catch (e) { uploadError.value = err(e) }
  finally { saving.value = false }
}
let detailRequest = 0
async function loadDetail(id: string) {
  const request = ++detailRequest
  detail.value = null
  detailOpen.value = true; detailLoading.value = true; detailError.value = ''
  try {
    const result = await lawsApi.detail(id)
    if (request === detailRequest && result.id === id) detail.value = result
  } catch (e) { if (request === detailRequest) detailError.value = err(e) }
  finally { if (request === detailRequest) detailLoading.value = false }
}
async function decide(action: 'apply' | 'discard') {
  const selected = detail.value
  if (!selected || detailLoading.value || saving.value) return
  try {
    await ElMessageBox.confirm(action === 'apply' ? '确认将所列法规目录和全文差异写入法规库？' : '放弃本次更新及暂存全文？此操作无法恢复。',
      action === 'apply' ? '确认生效' : '放弃更新', { type: 'warning', confirmButtonText: action === 'apply' ? '确认生效' : '放弃', cancelButtonText: '取消' })
  } catch { return }
  saving.value = true
  try {
    if (detail.value?.id !== selected.id || !detailOpen.value) return
    detail.value = await lawsApi[action](selected.id)
    ElMessage.success(action === 'apply' ? '更新已生效' : '已放弃更新')
    await load()
  }
  catch (e) { detailError.value = err(e) }
  finally { saving.value = false }
}
// 时间线：待确认置顶，其余按时间倒序（接口已倒序）
const timeline = computed(() => [...records.value.filter(r => r.status === 'pending'), ...records.value.filter(r => r.status !== 'pending')])
async function quickDecide(r: LawImport, action: 'apply' | 'discard') {
  try {
    await ElMessageBox.confirm(action === 'apply' ? '确认将所列法规目录和全文差异写入法规库？' : '放弃本次更新及暂存全文？此操作无法恢复。',
      action === 'apply' ? '确认生效' : '放弃更新', { type: 'warning', confirmButtonText: action === 'apply' ? '确认生效' : '放弃', cancelButtonText: '取消' })
  } catch { return }
  saving.value = true
  try { await lawsApi[action](r.id); ElMessage.success(action === 'apply' ? '更新已生效' : '已放弃更新'); await load() }
  catch (e) { ElMessage.error(err(e)) }
  finally { saving.value = false }
}
function changeValue(key: string, value: unknown) {
  if (value == null || value === '') return '（空）'
  if (key === 'status') return LAW_STATUS[String(value)] ?? String(value)
  if (key === 'effective_on') return formatDate(String(value))
  return String(value)
}
// ---- 法规库自动更新与维护：统一由 sys.lawsync 控制 ----
const sync = ref<LawsyncSettings | null>(null)
const syncForm = reactive({ enabled: false, interval: 'monthly' as 'monthly' | 'weekly' })
const syncError = ref('')
const syncRunning = ref(false)
const syncSubmitting = ref(false)
const syncBusy = computed(() => syncRunning.value || syncSubmitting.value)
const syncUnknown = ref(false)
const queued = computed(() => syncRunning.value && sync.value?.queue_state === 'queued')
let syncTimer: ReturnType<typeof setInterval> | null = null
// 同一时间只有一个未完成的导入（解析中或待确认），任何来源都会挡住“立即同步”，须给出直达入口
const openImport = computed(() => records.value.find(r => ['parsing', 'pending'].includes(r.status)) ?? null)
const SYNC_FAIL: Record<string, string> = {
  BLOCKED: '官方网站拒绝访问，请稍后再试或改用手动导入',
  NETWORK: '无法连接国家法律法规数据库，请检查网络出口是否放行这两个域名',
  BAD_RESPONSE: '官方网站返回的内容无法识别，可改用手动导入',
  INTERNAL: '系统内部错误，可改用手动导入',
}
const syncResult = computed(() => {
  if (syncUnknown.value) return '未能确认同步状态，请刷新查看，勿重复提交'
  if (syncSubmitting.value) return '正在提交本批同步请求'
  if (queued.value) return '已排队，等待后台开始同步，可离开本页'
  if (syncRunning.value) return '正在读取官方目录与全文，可离开本页'
  if (!sync.value) return '正在读取状态'
  const s = sync.value?.last_status
  if (!s) return '尚未运行'
  if (!s.ok) return `同步失败：${SYNC_FAIL[s.reason ?? ''] ?? SYNC_FAIL.INTERNAL}`
  return openImport.value?.kind === 'sync' ? '已生成差异，等待确认' : '已生成过差异，请在同步时间线核对确认状态'
})
// 以后端的 running 为准：定时检查触发的同步也能在页面上看到进行中，并在结束时自动刷新
function watchSync() {
  if (active && !syncTimer) syncTimer = setInterval(() => { void loadSync(true) }, 3000)
}
let checkingSync = false
async function loadSync(silent = false) {
  if (checkingSync) return
  checkingSync = true
  try {
    const result = await lawsyncApi.get()
    if (!active) return
    syncUnknown.value = false; syncError.value = ''
    const wasRunning = syncRunning.value
    sync.value = result; syncRunning.value = result.running
    if (!silent) { Object.assign(syncForm, { enabled: result.enabled, interval: result.interval }); syncError.value = '' }
    if (result.running) { watchSync(); return }
    if (syncTimer) { clearInterval(syncTimer); syncTimer = null }
    if (wasRunning) {
      await load(true)
      void auth.refresh().catch(() => {})
      // 同步成功直接打开差异，免得到下方时间线里找
      if (!error.value && result.last_status?.ok && openImport.value?.kind === 'sync') void loadDetail(openImport.value.id)
    }
  } catch (e) {
    syncUnknown.value = true
    syncError.value = `读取同步状态失败：${err(e)}。请刷新页面后重试。`
  } finally { checkingSync = false }
}
async function saveSync() {
  if (!sync.value || (syncForm.enabled === sync.value.enabled && syncForm.interval === sync.value.interval)) return
  sync.value = await lawsyncApi.save(syncForm.enabled, syncForm.interval)
  syncRunning.value = sync.value.running; if (syncRunning.value) watchSync()
  await auth.refresh()
}
const syncSave = useAutoSave(saveSync)
async function changeSyncEnabled(value: string | number | boolean) {
  if (value) {
    // 开启后会访问外网，须明确确认；其余改动即保存
    try {
      await ElMessageBox.confirm('开启后，系统会定期访问国家法律法规数据库（flk.npc.gov.cn 及其全文文件存储 flkoss.obs-bj2.cucloud.cn），只下载公开的法规目录与全文，请求中不含任何任务数据。同步结果需确认后才生效。网络出口须放行这两个域名。', '开启法规库自动更新', { type: 'warning', confirmButtonText: '确认开启', cancelButtonText: '取消' })
    } catch { syncForm.enabled = false; return }
  }
  syncSave.schedule(0)
}
async function runSync() {
  if (syncBusy.value || syncUnknown.value || !sync.value?.enabled || pending.value) return
  syncSubmitting.value = true; syncError.value = ''
  try {
    const result = await lawsyncApi.run()
    if (!result.queued) { syncUnknown.value = true; return }
    sync.value.queue_state = 'queued'
    syncRunning.value = true
    watchSync()
  } catch (e) {
    if (e instanceof ApiError && e.code === 'LAWSYNC_RUNNING') { syncRunning.value = true; watchSync(); return }
    // 已有未处理的更新：刷新记录让“待处理”入口出现，不再只给一句提示
    if (e instanceof ApiError && e.code === 'LAW_IMPORT_PENDING') { await load(true); if (openImport.value) void loadDetail(openImport.value.id) }
    else {
      syncError.value = err(e)
      if (!(e instanceof ApiError) || !e.status || e.status >= 500) syncUnknown.value = true
    }
  } finally { syncSubmitting.value = false }
}
onMounted(() => {
  void load()
  if (canSync.value) void loadSync()
  timer = setInterval(() => { if (canSync.value && pending.value && !saving.value) void load(true) }, 3000)
})
onBeforeUnmount(() => { active = false; if (timer) clearInterval(timer); if (syncTimer) clearInterval(syncTimer) })
</script>

<template>
  <div>
    <div class="panel setting-panel">
      <SiNotice v-if="error" :title="error" type="error" :closable="false" class="gap" />
      <SettingSection v-if="canView" title="全文收录" description="按法规版本统计已入库正文，不含待确认批次。">
        <div v-if="coverage.length" class="coverage">
          <div v-for="item in coverage" :key="item.label">
            <div class="scope"><span>{{ item.label }}可读</span><strong class="num">{{ item.found }} / {{ item.all }}</strong>
              <span>仅目录 <b class="num">{{ item.all - item.found }}</b></span></div>
            <SiStack v-if="item.all" :segments="item.segments" :pickable="false" :legend="false" />
          </div>
        </div>
        <span v-else>{{ loaded ? '未取得收录统计，请刷新后重试。' : '正在读取收录统计…' }}</span>
        <p v-if="canSync" class="scope-note">自动补全文只覆盖符合条件的现行有效版本。其他版本可手动导入官方全文。</p>
      </SettingSection>
      <SettingSection v-if="canSync" title="自动更新" description="定期从国家法律法规数据库拉取公开法规；变更确认后才生效。默认关闭。">
        <SiNotice v-if="syncError" :title="syncError" type="error" :closable="false" class="gap" />
        <el-form label-position="left" label-width="140px" @submit.prevent>
          <el-form-item label="自动更新"><el-switch v-model="syncForm.enabled" :disabled="!sync || syncBusy || syncUnknown" aria-label="法规库自动更新" @change="changeSyncEnabled" /></el-form-item>
          <el-form-item label="更新频率"><el-select v-model="syncForm.interval" :disabled="!sync || syncBusy || syncUnknown" aria-label="法规更新频率" @change="syncSave.schedule(0)"><el-option v-for="(label, value) in LAWSYNC_INTERVAL" :key="value" :value="value" :label="label" /></el-select><SaveState :status="syncSave.status.value" :message="syncSave.message.value" @retry="syncSave.retry()" /></el-form-item>
          <el-form-item label="上次运行">{{ formatDateTime(sync?.last_run_at) }}</el-form-item>
          <el-form-item label="运行结果"><span :class="{ bad: sync?.last_status && !sync.last_status.ok && !syncRunning }">{{ syncResult }}</span></el-form-item>
          <el-form-item v-if="openImport" label="待处理">
            <span class="pend-line">{{ formatDateTime(openImport.created_at) }} · {{ LAW_IMPORT_KIND[openImport.kind] }} · {{ LAW_IMPORT_STATUS[openImport.status] }}</span>
            <el-button type="primary" @click="loadDetail(openImport.id)">{{ openImport.status === 'pending' ? '查看并确认' : '查看进度' }}</el-button>
          </el-form-item>
          <el-form-item label=" ">
            <el-button :disabled="!sync?.enabled || syncBusy || syncUnknown || syncSave.status.value === 'saving' || !!openImport || !loaded || !!error" @click="runSync">{{ syncUnknown ? '状态待核实' : syncSubmitting ? '提交中' : queued ? '排队中' : syncRunning ? '同步中' : '立即同步一批' }}</el-button>
            <p class="scope-note">每批更新目录，最多尝试补入 200 部全文。确认生效后可继续同步下一批；仍符合条件的失败项会轮转重试。</p>
            <p v-if="!sync?.enabled" class="hint">先开启自动更新才能同步。</p>
            <p v-else-if="openImport && !syncRunning" class="hint">上面的更新确认生效或放弃后才能再次同步。</p>
          </el-form-item>
        </el-form>
      </SettingSection>
      <SettingSection v-if="canSync" title="审核时附带相关法条" description="审核时把检索到的法条原文一并发给模型。">
        <el-switch :model-value="enabled" :disabled="saving || loading || !settingsLoaded" aria-label="审核时附带相关法条" @change="saveSetting" />
        <p class="hint">开启后每次审核约多 5 千个 token，默认关闭，评测确认效果后再开启。</p>
      </SettingSection>
      <SettingSection v-if="canSync" title="导入目录与全文" description="导入官方导出的法规目录与全文，预览差异后确认生效。">
        <el-button :disabled="pending || saving" @click="openUpload('catalog')">导入目录</el-button><el-button :disabled="pending || saving" @click="openUpload('fulltext')">导入全文</el-button>
        <p v-if="pending" class="hint">有一项更新正在解析或等待确认，请处理后再导入。</p>
      </SettingSection>
      <SettingSection v-if="canSync" title="同步时间线" description="每次导入与自动同步一个节点；待确认的置顶，确认生效后才写入法规库。">
        <EmptyState v-if="!records.length" compact title="尚无导入或同步记录" />
        <ol v-else class="lawtl">
          <li v-for="r in timeline" :key="r.id" class="lawn" :class="{ pend: r.status === 'pending' }">
            <div class="lcard">
              <div class="lmain">
                <b>{{ formatDateTime(r.created_at) }} · {{ LAW_IMPORT_KIND[r.kind] }} · {{ LAW_IMPORT_STATUS[r.status] }}</b>
                <div class="cnt3"><span>新增<b class="num">{{ r.added }}</b></span><span>变化<b class="num">{{ r.changed }}</b></span><span>跳过<b class="num">{{ r.skipped }}</b></span></div>
                <div v-if="r.batch" class="cnt3">
                  <span>尝试全文<b class="num">{{ r.batch.matched + r.batch.failed }}</b></span>
                  <span>{{ r.status === 'applied' ? '当时入库' : '匹配' }}<b class="num">{{ r.batch.matched }}</b></span>
                  <span :class="{ failure: r.batch.failed }">失败<b class="num">{{ r.batch.failed }}</b></span>
                </div>
              </div>
              <el-button size="small" text @click="loadDetail(r.id)">查看明细</el-button>
              <template v-if="r.status === 'pending'">
                <el-button size="small" :disabled="saving" @click="quickDecide(r, 'discard')">放弃</el-button>
                <el-button size="small" type="primary" :disabled="saving" @click="quickDecide(r, 'apply')">确认生效</el-button>
              </template>
            </div>
          </li>
        </ol>
      </SettingSection>
      <SettingSection v-if="canView" v-loading="loading" title="法规列表" description="按标题、分类、时效性查找法规。" stacked>
      <div class="counts">
        <span v-for="o in toOptions(LAW_STATUS)" :key="o.value">{{ o.label }} <b class="num">{{ counts[o.value] ?? 0 }}</b></span>
        <span>全库总数 <b class="num">{{ counts.total ?? '—' }}</b></span>
      </div>
      <div class="filters">
        <el-input v-model="filter.q" clearable placeholder="搜索法规标题" aria-label="搜索法规标题" class="search" @keyup.enter="search" />
        <el-input v-model="filter.category" clearable placeholder="全部分类" aria-label="法规分类" class="category" @keyup.enter="search" />
        <el-select v-model="filter.status" clearable placeholder="全部时效性" aria-label="法规时效性" class="category" @change="search"><el-option v-for="o in toOptions(LAW_STATUS)" :key="o.value" :value="o.value" :label="o.label" /></el-select>
        <el-select v-model="filter.fulltext" clearable placeholder="全部收录状态" aria-label="收录状态" class="category" @change="search">
          <el-option label="可阅读" value="available" /><el-option label="仅目录" value="missing" />
        </el-select>
        <el-button @click="search">查询</el-button>
      </div>
      <TableSkeleton v-if="!loaded" :columns="['1fr', '80px', '80px', '100px', '100px', '60px', '120px', '80px', '90px']" />
      <el-table v-else :data="rows" :max-height="tableMax">
        <template #empty><EmptyState compact title="没有符合条件的法规" description="可调整筛选条件，或导入官方导出的目录。" /></template>
        <el-table-column label="法规名称" min-width="250"><template #default="{ row }"><el-button link class="law-name" @click="openLaw(row)">{{ row.title }}</el-button></template></el-table-column>
        <el-table-column prop="category" label="分类" min-width="80" />
        <el-table-column label="时效性" width="80"><template #default="{ row }"><SiBadge :tone="row.status === 'valid' ? 'ok' : row.status === 'repealed' ? 'danger' : row.status === 'amended' ? 'warn' : 'neutral'">{{ LAW_STATUS[row.status] }}</SiBadge></template></el-table-column>
        <el-table-column label="公布日期" width="100" class-name="num"><template #default="{ row }">{{ formatDate(row.published_on) }}</template></el-table-column>
        <el-table-column label="施行日期" width="100" class-name="num"><template #default="{ row }">{{ formatDate(row.effective_on) }}</template></el-table-column>
        <el-table-column label="全文" width="85"><template #default="{ row }">{{ row.has_fulltext ? '可阅读' : '仅目录' }}</template></el-table-column>
        <el-table-column label="替代法规" min-width="120"><template #default="{ row }">{{ row.replaced_by || '—' }}</template></el-table-column>
        <el-table-column label="来源" width="80"><template #default="{ row }">{{ LAW_SOURCE[row.source] }}</template></el-table-column>
        <el-table-column v-if="canSync" label="操作" width="90" fixed="right"><template #default="{ row }"><el-button link type="primary" @click="editReplacement(row)">编辑替代</el-button></template></el-table-column>
      </el-table>
      <div class="pagination"><span>查询结果 {{ total }} 条 · 本页可读 {{ fulltextCount }} / {{ rows.length }}</span><el-pagination v-model:current-page="filter.page" :page-size="20" :total="total" layout="prev, pager, next" @current-change="load()" /></div>
    </SettingSection>
    </div>
    <el-drawer v-model="readerOpen" :title="reading?.title" size="min(760px, 100vw)">
      <div v-if="textLoading" role="status">正在读取法规全文…</div>
      <div v-else-if="textError">
        <SiNotice type="error" :title="textError" />
        <el-button v-if="reading" @click="openLaw(reading)">重试</el-button>
      </div>
      <div v-else-if="!articles.length">
        <p>本机仅有此版本的目录，尚无已确认生效的正文。</p>
        <p v-if="canSync" class="hint">可导入同标题、同公布日期的官方全文 ZIP，再在同步时间线确认生效。已开启自动更新时，适用的现行法规也会分批补入。</p>
        <el-button v-if="canSync && !pending" @click="readerOpen = false; openUpload('fulltext')">导入法规全文</el-button>
        <p v-if="canSync && pending" class="hint">有一项更新尚未处理，请先在同步时间线查看。</p>
      </div>
      <template v-else>
        <div class="reader-tools">
          <el-input v-model="keyword" aria-label="搜索法规全文" placeholder="搜索全文" maxlength="100" clearable @keyup.enter="jumpMatch(activeMatch + 1)" />
          <span v-if="keyword.trim()" aria-live="polite">{{ activeMatch }} / {{ markedArticles.count }}</span>
          <el-button :disabled="!markedArticles.count" @click="jumpMatch(activeMatch - 1)">上一处</el-button>
          <el-button :disabled="!markedArticles.count" @click="jumpMatch(activeMatch + 1)">下一处</el-button>
        </div>
        <div ref="readerBody" class="reader-text">
          <p v-for="article in markedArticles.rows" :key="article.seq"><template v-for="(part, index) in article.parts" :key="index"><mark v-if="part.hit" :data-match="part.hit" :class="{ current: part.hit === activeMatch }">{{ part.text }}</mark><template v-else>{{ part.text }}</template></template></p>
        </div>
      </template>
    </el-drawer>
    <el-dialog v-model="uploadOpen" :title="kind === 'catalog' ? '导入法规目录' : '导入法规全文'" width="640px" :close-on-click-modal="!saving">
      <SiNotice v-if="uploadError" :title="uploadError" type="error" :closable="false" class="gap" />
      <el-form label-position="left" label-width="140px">
        <el-form-item v-if="kind === 'catalog'" label="目录时效性（必选）"><el-select v-model="status" placeholder="请选择时效性"><el-option v-for="o in toOptions(LAW_STATUS)" :key="o.value" :value="o.value" :label="o.label" /></el-select></el-form-item>
        <p class="hint">{{ kind === 'catalog' ? '请在官网按时效性筛选后导出，一次只导入一种时效性的文件，可多选文件' : '建议先导入常用的有效法律和司法解释全文；全部有效法规可在测试虚拟机评测后分批导入。ZIP 内文件名为法规标题_公布日期YYYYMMDD.docx 或 .doc。' }}</p>
        <el-upload v-model:file-list="files" :auto-upload="false" :multiple="kind === 'catalog'" :limit="kind === 'catalog' ? 10 : 1" :accept="kind === 'catalog' ? '.xls,.xlsx' : '.zip'" :disabled="saving" @exceed="ElMessage.error('文件数量超过本次导入限制')"><el-button>选择文件</el-button></el-upload>
      </el-form>
      <template #footer><el-button :disabled="saving" @click="uploadOpen = false">取消</el-button><el-button type="primary" :loading="saving" @click="upload">上传并预览差异</el-button></template>
    </el-dialog>
    <el-dialog v-model="detailOpen" title="法规库更新差异" width="640px" :close-on-click-modal="!saving">
      <div v-loading="detailLoading">
        <SiNotice v-if="detailError || detail?.error" :title="detailError || detail?.error || ''" type="error" :closable="false" />
        <template v-if="detail">
          <p>{{ LAW_IMPORT_KIND[detail.kind] }} · {{ LAW_IMPORT_STATUS[detail.status] }} · {{ formatDateTime(detail.created_at) }}</p>
          <SiNotice v-if="detail.status === 'parsing'" title="正在解析，请稍候；可关闭窗口，稍后查看。" type="info" :closable="false" />
          <p>新增 {{ detail.added }}，变化 {{ detail.changed }}，未变 {{ detail.unchanged }}，跳过 {{ detail.skipped }}</p>
          <template v-if="detail.batch">
            <p>本批尝试 {{ detail.batch.matched + detail.batch.failed }} 部全文，匹配 {{ detail.batch.matched }} 部，失败 {{ detail.batch.failed }} 部。</p>
            <p v-if="detail.batch.eligible != null">本轮同步前符合条件 {{ detail.batch.eligible }} 部，其中 {{ detail.batch.eligible - detail.batch.matched - detail.batch.failed }} 部未在本批尝试。</p>
            <p v-if="detail.batch.failed" class="failure">失败项未写入。后续同步会轮转重试仍符合条件的版本，也可手动导入同版本官方全文。</p>
            <p v-for="(item, i) in detail.diff?.fulltext_failed" :key="i">{{ item.title }} {{ formatDate(item.published_on ?? null) }}：{{ item.reason }}</p>
          </template>
          <template v-if="detail.diff">
            <h3>新增法规</h3><p v-for="(item, i) in detail.diff.added" :key="i">{{ item.title }} · {{ formatDate(item.published_on) }} · {{ LAW_STATUS[item.status ?? ''] }}</p>
            <h3>变化</h3><div v-for="(item, i) in detail.diff.changed" :key="i"><b>{{ item.title }}</b><p v-for="(values, key) in item.changes" :key="key">{{ LAW_FIELD[key] ?? key }}：{{ changeValue(key, values[0]) }} → {{ changeValue(key, values[1]) }}</p></div>
            <h3>匹配的全文</h3><p v-for="(item, i) in [...(detail.diff.matched ?? []), ...(detail.diff.fulltext ?? [])]" :key="i">{{ item.title }} · {{ item.articles }} 条{{ item.replace ? '（替换已有全文）' : '' }}</p>
            <h3>跳过与未匹配</h3><p v-for="(item, i) in detail.diff.skipped" :key="`s${i}`">第 {{ item.file }} 个文件，第 {{ item.row }} 行：{{ item.reason }}</p>
            <p v-for="(item, i) in detail.diff.unmatched" :key="`u${i}`">{{ item.file }}：{{ item.reason }}</p>
            <p v-if="detail.diff.duplicates" class="hint">重复条目 {{ detail.diff.duplicates }} 条，仅取首条。</p>
          </template>
        </template>
      </div>
      <template #footer><el-button :disabled="saving" @click="detailOpen = false">关闭</el-button><el-button v-if="detail && ['pending', 'failed'].includes(detail.status)" :loading="saving" @click="decide('discard')">放弃更新</el-button><el-button v-if="detail?.status === 'pending'" type="primary" :loading="saving" @click="decide('apply')">确认生效</el-button></template>
    </el-dialog>
  </div>
</template>

<style scoped>
.law-name { max-width: 100%; height: auto; white-space: normal; text-align: left; }
.reader-tools { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.reader-tools .el-input { flex: 1 0 180px; }
.reader-text { max-height: calc(100dvh - 190px); overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; }
.reader-text mark { color: var(--si-ink-1); background: var(--si-select-bg); }
.reader-text mark.current { outline: 1px solid var(--si-brand); }

h2 { font: var(--si-font-h2); margin: 0 0 16px; }
h3 { font: var(--si-font-h4); margin: 24px 0 12px; }
p { overflow-wrap: anywhere; white-space: pre-wrap; }
.counts, .section-head, .pagination { display: flex; align-items: center; flex-wrap: wrap; gap: 16px; }
.counts { margin-bottom: 24px; color: var(--el-text-color-secondary); }
.section-head h2 { margin: 0 auto 0 0; }
.section-head { margin-bottom: 16px; }
.filters { flex-wrap: wrap; }
.search { width: 240px; }
.category { width: 140px; }
.pagination { justify-content: space-between; margin-top: 16px; }
.lawtl { position: relative; margin: 0; padding: 0 0 0 26px; list-style: none; }
.lawtl::before { content: ''; position: absolute; left: 7px; top: 6px; bottom: 6px; width: 2px; background: var(--si-hair); }
.lawn { position: relative; margin-bottom: 10px; }
.lawn::before { content: ''; position: absolute; left: -24px; top: 18px; width: 12px; height: 12px; box-sizing: border-box; border: 3px solid var(--si-brand-2); border-radius: 50%; background: var(--si-surface-1); }
.lawn.pend::before { border-color: var(--si-warn); }
.lcard { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; padding: 12px 16px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-card); background: var(--si-surface-1); }
.lawn.pend .lcard { background: var(--si-warn-soft); border-color: var(--si-warn-line); }
.lmain { flex: 1 1 240px; min-width: 0; }
.lmain > b { color: var(--si-ink-1); font: var(--si-font-label); font-weight: 600; }
.cnt3 { display: flex; flex-wrap: wrap; gap: 4px 14px; margin-top: 4px; color: var(--si-ink-3); font: var(--si-font-meta); }
.cnt3 b { margin-left: 3px; color: var(--si-ink-1); }
.bad { color: var(--si-danger-ink); }
.coverage { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 248px), 1fr)); gap: 24px; }
.scope { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 12px; margin-bottom: 8px; }
.scope strong { color: var(--si-ink-1); font: var(--si-font-h3); font-family: var(--si-font-mono); }
.scope span:last-child { margin-left: auto; color: var(--si-ink-3); }
.scope-note { flex-basis: 100%; margin: 8px 0 0; color: var(--si-ink-3); font: var(--si-font-body); }
.failure, .failure b { color: var(--si-warn-ink); }
.pend-line { margin-right: 12px; color: var(--si-ink-2); }
</style>
