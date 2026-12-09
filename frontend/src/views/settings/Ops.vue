<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ApiError } from '@/api/http'
import { CACHE_LABELS, knownCategory, opsApi, type CacheCategory, type CachePreview, type CacheSummary, type OpsStatus, type PreviewRow } from '@/api/ops'
import { useAuthStore } from '@/stores/auth'
import { formatDateTime } from '@/utils/time'
import SettingSection from '@/components/SettingSection.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'

const auth = useAuthStore()
const scope = computed(() => auth.can('sys.ops') ? auth.user?.id ?? '' : '')
const status = ref<OpsStatus | null>(null), statusError = ref(''), loading = ref(false)
const preview = ref<CachePreview | null>(null), selected = ref<CacheCategory[]>([]), result = ref<CacheSummary | null>(null)
const estimating = ref(false), executing = ref(false), cacheError = ref(''), confirmOpen = ref(false)
type SelectedRow = PreviewRow & {category: CacheCategory}
const plan = ref<SelectedRow[]>([])
let epoch = 0
const EMPTY = '未取得'
const number = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 1})
function measured(v: unknown): v is number { return typeof v === 'number' && Number.isFinite(v) && v >= 0 }
function measure(v: number | null | undefined, unit = '') { return measured(v) ? number.format(v) + unit : EMPTY }
function bytes(v: number | null | undefined) {
  if (!measured(v)) return EMPTY
  const units = ['B','KiB','MiB','GiB','TiB']; let i = 0, n = v
  while (n >= 1024 && i < units.length - 1) { n /= 1024; ++i }
  return number.format(n) + ' ' + units[i]
}
function duration(s: number | null) {
  if (!measured(s)) return EMPTY
  return s < 60 ? measure(Math.floor(s), ' 秒') : s < 3600 ? measure(Math.floor(s / 60), ' 分钟') : s < 86400 ? measure(Math.floor(s / 3600), ' 小时') : measure(Math.floor(s / 86400), ' 天') + ' ' + measure(Math.floor(s % 86400 / 3600), ' 小时')
}
const disks: Record<string,string> = {files:'业务文件卷',temp_files:'临时工作卷',backup:'备份卷'}
const services: Record<string,string> = {app:'应用服务',web:'网页服务',worker:'后台任务',db:'数据库',converter:'文档转换',transcriber:'语音转写',translator:'本地翻译'}
const evidence: Record<string,string> = {
  API_REQUEST:'本次请求已被应用响应', DB_QUERY:'数据库实际查询成功', RECENT_JOB_HEARTBEAT:'近期任务心跳，不代表持续在线',
  SERVICE_HEARTBEAT:'近期服务心跳', MODEL_HEARTBEAT:'近期模型服务心跳', PROFILE_DISABLED:'部署配置未启用', NO_EXECUTOR:'未接入宿主执行器', NO_RECENT_EVIDENCE:'无近期可用证据',
}
const states: Record<string,string> = {running:'运行中',reachable:'可连接',observed:'近期有活动',unavailable:'未取得运行状态',disabled:'未启用'}
function serviceLabel(s: OpsStatus['services'][number]) {
  if (s.evidence==='PROFILE_DISABLED') return '未启用'
  if (s.evidence==='NO_EXECUTOR' || s.evidence==='NO_RECENT_EVIDENCE') return '未取得运行状态'
  return Object.hasOwn(evidence,s.evidence) && Object.hasOwn(states,s.state) ? states[s.state] : '状态未知'
}
const checks: Record<string,string> = {sha256_verified:'SHA-256 已校验',package_verified:'安装包已校验',container_verified:'容器已校验',manifest_only:'仅核对清单',unavailable:'未取得校验结果'}
const modelStates: Record<string,string> = {enabled:'配置已启用',disabled:'配置未启用',unavailable:'不可用'}
const values = computed(() => { const s=status.value; if (!s) return []; return [
  ['应用版本',s.version || EMPTY],['应用运行时间',duration(s.uptime_seconds)],['等待队列',measure(s.queue?.queued,' 项')],['执行中',measure(s.queue?.running,' 项')],
  ['应用进程 CPU（单核 = 100%）',measured(s.process?.cpu_percent) ? measure(s.process.cpu_percent,'%') : '待采样'],['累计 CPU 时间',measure(s.process?.cpu_seconds,' 秒')],['应用进程常驻内存',bytes(s.process?.rss_bytes)],
  ['容器内存（用量 / 限额）',bytes(s.memory?.used_bytes)+' / '+bytes(s.memory?.limit_bytes)],
]})
async function refresh() {
  if (!scope.value || loading.value) return
  const seq=epoch; loading.value=true; statusError.value=''
  try { const data=await opsApi.status(); if (seq===epoch) status.value=data }
  catch { if (seq===epoch) { status.value=null; statusError.value='没有取得本次运行状态。请检查权限与连接，再刷新。' } }
  finally { if (seq===epoch) loading.value=false }
}
const rows=computed<SelectedRow[]>(()=>(preview.value?.categories ?? []).filter((r): r is SelectedRow => knownCategory(r.category) && measured(r.bytes) && measured(r.count) && typeof r.preview_token==='string' && !!r.preview_token))
const chosen=computed(()=>rows.value.filter(r=>selected.value.includes(r.category) && r.count>0))
const actual=computed(() => result.value?.categories.filter((r): r is typeof r & {category:CacheCategory} => knownCategory(r.category)) ?? [])
const sum=(items:SelectedRow[])=>items.reduce((n,r)=>n+r.bytes,0)
function discard() { preview.value=null; selected.value=[]; plan.value=[]; confirmOpen.value=false }
async function estimate() {
  if (!scope.value || estimating.value || executing.value) return
  const seq=epoch; discard(); result.value=null; cacheError.value=''; estimating.value=true
  try { const p=await opsApi.preview(); if(seq===epoch) preview.value=p }
  catch { if(seq===epoch) cacheError.value='未取得可清理范围，没有执行清理。' }
  finally { if(seq===epoch) estimating.value=false }
}
function reviewPlan() {
  if (!scope.value || !chosen.value.length || executing.value) return
  plan.value=chosen.value.map(r=>({...r})); confirmOpen.value=true
}
async function cleanup() {
  if (!scope.value || executing.value || !confirmOpen.value || !plan.value.length) return
  const seq=epoch, items=plan.value.slice(), tokens:Partial<Record<CacheCategory,string>>={}
  for (const r of items) tokens[r.category]=r.preview_token
  executing.value=true; cacheError.value=''; confirmOpen.value=false
  try {
    const done=await opsApi.cleanup(items.map(r=>r.category),tokens)
    if (seq===epoch) result.value=done
  } catch (e) {
    if (seq===epoch) cacheError.value=e instanceof ApiError && e.status===409 && e.code==='OPS_CACHE_PREVIEW_STALE'
      ? '预估已失效。请重新预估，核对范围后再确认。'
      : '未取得清理回执，不能确认执行结果。请核对操作审计并重新预估，不要重复提交。'
  } finally { if(seq===epoch) { discard(); executing.value=false } }
}
watch(scope,()=>{ ++epoch; discard(); result.value=null; status.value=null; statusError.value=''; cacheError.value=''; loading.value=false; executing.value=false; estimating.value=false; if(scope.value) void refresh() },{immediate:true})
onBeforeUnmount(()=>{ ++epoch; discard() })
</script>

<template>
  <div v-if="scope" class="ops" role="region" aria-label="系统运维">
    <SettingSection title="公司服务器运行状态" description="来自当前应用进程、任务队列和容器。没有证据的项目不推断为正常。" stacked>
      <template #actions><el-button :loading="loading" @click="refresh">刷新状态</el-button></template>
      <SiNotice v-if="statusError" type="warning" :closable="false" :title="statusError" />
      <p v-if="loading && !status" role="status">正在读取状态…</p>
      <template v-if="status">
        <p class="muted">采样时间（北京时间）：{{ formatDateTime(status.observed_at) }}</p>
        <dl class="metrics"><div v-for="[label,val] in values" :key="label"><dt>{{ label }}</dt><dd>{{ val }}</dd></div></dl>
        <ul v-if="status.disks?.length" class="rows"><li v-for="d in status.disks" :key="d.key"><b>{{ disks[d.key] ?? '存储卷' }}</b><span>可用 {{ bytes(d.free_bytes) }} / 总计 {{ bytes(d.total_bytes) }}</span></li></ul>
        <p class="muted">未取得宿主机指标；以上数值不代表整台服务器。挂载同一磁盘的容量不能相加。</p>
      </template>
    </SettingSection>
    <SettingSection v-if="status" title="服务与本地模型" description="模型配置、文件校验和进程在线是不同的状态。这里不加载、卸载或重启服务。" stacked>
      <ul class="rows"><li v-for="(svc,i) in status.services" :key="i">
        <b>{{ services[svc.id] ?? '未识别服务' }}</b><SiBadge :tone="svc.state==='unavailable' ? 'warn' : 'neutral'">{{ serviceLabel(svc) }}</SiBadge>
        <span class="muted">{{ evidence[svc.evidence] ?? '无可验证证据' }}</span>
      </li></ul>
      <p v-if="!status.services?.length" class="muted">未取得服务状态。</p>
      <h3>本地模型清单</h3>
      <ul v-if="status.models_available && status.models?.length" class="rows"><li v-for="m in status.models" :key="m.id">
        <div class="model"><b>{{ m.purpose || m.id }}</b><span class="muted">{{ m.version || '版本未知' }}</span></div>
        <SiBadge :tone="m.status==='unavailable' ? 'warn' : 'neutral'">{{ modelStates[m.status] ?? '状态未知' }}</SiBadge><span>{{ checks[m.verification] ?? '校验状态未知' }}</span>
      </li></ul>
      <p v-else class="muted">{{ status.models_available ? '清单未列出本地模型。' : '未取得本地模型清单。' }}</p>
      <p class="muted">日志摘要未接入：当前只显示上述有限状态和证据，不读取或展示原始系统日志。</p>
    </SettingSection>
    <SettingSection title="过期缓存清理" description="先预估，再选择分类。系统只处理已过期、可再生且当下无任务引用的内容。" stacked>
      <template #actions><el-button :loading="estimating" :disabled="executing" @click="estimate">预估可清理空间</el-button></template>
      <p class="muted">不清理在途文件、业务原件、数据库、企业发票身份库或备份。</p>
      <SiNotice v-if="cacheError" type="warning" :closable="false" :title="cacheError" />
      <template v-if="preview">
        <p>当前预估：<b>{{ bytes(preview.total_bytes) }}</b>。请只勾选需要清理的分类。</p>
        <fieldset><legend class="sr-only">可清理分类</legend>
          <label v-for="r in rows" :key="r.category" class="check-row"><input v-model="selected" type="checkbox" :value="r.category" :disabled="executing || r.count===0" :aria-label="CACHE_LABELS[r.category]">
            <div><b>{{ CACHE_LABELS[r.category] }}</b><p class="muted">{{ r.impact }}</p></div><span>{{ r.count }} 项 · {{ bytes(r.bytes) }}</span>
          </label>
        </fieldset>
        <p v-if="!rows.some(r=>r.count>0)" class="muted">目前没有可清理的过期项。</p>
        <el-button :disabled="!chosen.length || executing" @click="reviewPlan">清理所选缓存</el-button>
      </template>
      <p v-if="executing" aria-live="polite">正在重新检查范围并执行清理，请勿重复提交。</p>
      <SiNotice v-if="result" type="success" :closable="false" :title="'清理完成，实际释放 '+bytes(result.total_bytes)" description="已记录操作审计。">
        <template #hits><p v-for="r in actual" :key="r.category">{{ CACHE_LABELS[r.category] }}：实际 {{ measure(r.count) }} 项，{{ bytes(r.bytes) }}</p></template>
      </SiNotice>
    </SettingSection>
    <el-dialog v-model="confirmOpen" title="确认清理所选缓存" width="min(460px, 94vw)" :close-on-click-modal="false" :destroy-on-close="true">
      <p>预估释放 {{ bytes(sum(plan)) }}。执行前会重新检查，已被使用的内容不会删除。</p>
      <ul><li v-for="r in plan" :key="r.category">{{ CACHE_LABELS[r.category] }}：{{ r.count }} 项，{{ bytes(r.bytes) }}。{{ r.impact }}</li></ul>
      <template #footer><el-button @click="confirmOpen=false">取消</el-button><el-button type="primary" :disabled="executing" @click="cleanup">确认清理</el-button></template>
    </el-dialog>
  </div>
</template>

<style scoped>
.ops {display:grid;gap:20px;min-width:0;color:var(--si-ink-1);font:var(--si-font-body)}
.ops p {margin:8px 0}.ops h3 {margin:20px 0 8px;font:var(--si-font-h3)}.muted {color:var(--si-ink-3)}
.metrics {display:grid;grid-template-columns:repeat(auto-fit,minmax(156px,1fr));gap:12px;margin:12px 0}
.metrics div {padding:12px;border:1px solid var(--si-hair);border-radius:var(--si-radius-md);background:var(--si-card-2)}
dt {color:var(--si-ink-3);font:var(--si-font-caption)}dd {margin:5px 0 0;font:var(--si-font-h3);font-variant-numeric:tabular-nums}
.rows {padding:0;list-style:none}.rows li,.check-row {display:flex;align-items:center;flex-wrap:wrap;gap:8px 12px;padding:10px 0;border-bottom:1px solid var(--si-hair);overflow-wrap:anywhere}
.rows li:last-child,.check-row:last-child {border-bottom:0}.rows b {min-width:6em}.model {display:grid;gap:3px;min-width:10em}
fieldset {min-width:0;padding:0;margin:8px 0 16px;border:0}.check-row>div {flex:1;min-width:10em}.check-row input {accent-color:var(--si-brand)}
.check-row p {margin:2px 0}.sr-only {position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
</style>
