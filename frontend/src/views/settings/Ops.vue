<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ApiError } from '@/api/http'
import { CACHE_LABELS, knownCategory, opsApi, ACTION_LABELS, knownAction, knownTarget, localAllow, SERVICE_LABELS, type HostService, type LogSummary, type OpsAction, type ServiceJob, type ServicePreview, type CacheCategory, type CachePreview, type CacheSummary, type OpsStatus, type PreviewRow } from '@/api/ops'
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
  try { const data=await opsApi.status(); if (seq===epoch) { status.value=data; if(data.host?.state==='available') void historyList(); else { log.value=null; cancelService() } } }
  catch { if (seq===epoch) { status.value=null; statusError.value='没有取得本次运行状态。请检查权限与连接，再刷新。' } }
  finally { if (seq===epoch) loading.value=false }
}
const rows=computed<SelectedRow[]>(()=>(preview.value?.categories ?? []).filter((r): r is SelectedRow => knownCategory(r.category) && measured(r.bytes) && measured(r.count) && typeof r.preview_token==='string' && !!r.preview_token))
const chosen=computed(()=>rows.value.filter(r=>selected.value.includes(r.category) && r.count>0))
const actual=computed(() => result.value?.categories.filter((r): r is typeof r & {category:CacheCategory} => knownCategory(r.category)) ?? [])
const sum=(items:SelectedRow[])=>items.reduce((n,r)=>n+r.bytes,0)
function discard() { preview.value=null; selected.value=[]; plan.value=[]; confirmOpen.value=false }
async function estimate() {
  if (!scope.value || estimating.value || executing.value || busyRun.value || serviceConfirm.value) return
  const seq=epoch; discard(); result.value=null; cacheError.value=''; estimating.value=true
  try { const p=await opsApi.preview(); if(seq===epoch) preview.value=p }
  catch { if(seq===epoch) cacheError.value='未取得可清理范围，没有执行清理。' }
  finally { if(seq===epoch) estimating.value=false }
}
function reviewPlan() {
  if (!scope.value || !chosen.value.length || executing.value || busyRun.value || serviceConfirm.value) return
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
// 宿主动作和登录会话共用权限；只保存当前账号最近一次已提交的任务编号，不保存预检令牌或日志。
const hostOn=computed(()=>status.value?.host?.state==='available')
const hostRows=computed(()=>(status.value?.host_services ?? []).filter(r=>knownTarget(r.id)))
const hostStates:Record<string,string>={running:'运行中',stopped:'已停止',missing:'未部署',disabled:'部署配置未启用',unknown:'状态未知'}
const healthLabels:Record<string,string>={healthy:'健康检查通过',unhealthy:'健康检查未通过',starting:'健康检查启动中',none:'无健康检查',unknown:'健康状态未知'}
const jobLabels:Record<string,string>={queued:'已排队',running:'执行中',succeeded:'执行成功',failed:'执行失败',interrupted:'执行中断',unconfirmed:'结果尚未确认'}
const codes:Record<string,string>={OK:'执行器已确认完成。',QUEUED:'等待执行器处理。',RUNNING:'执行器正在处理。',BUSY:'在途任务或其他维护正在运行。',NOT_DEPLOYED:'该服务未部署。',FAILED:'未成功完成。',INTERRUPTED:'任务中途停止，请核对当前服务状态。',UNAVAILABLE:'执行器暂不可达。',PENDING_CONFIRMATION:'未收到已完成的证据。'}
const jobs=ref<ServiceJob[]>([]), jobsError=ref(''), latest=ref<ServiceJob | null>(null), pendingId=ref('')
const absentReceipt=ref(false)
const busyPreview=ref(false), busyRun=ref(false), serviceConfirm=ref(false), logPending=ref(false)
const servicePlan=ref<ServicePreview | null>(null), serviceError=ref(''), logError=ref(''), log=ref<LogSummary | null>(null)
let jobTimer: ReturnType<typeof setTimeout> | undefined, pollRound=0, lookupSeq=0, logsSeq=0, executionSeq=0
const uuid=(s:unknown):s is string=>typeof s==='string' && /^[0-9a-f]{32}$/.test(s)
function storageKey() { return 'si.ops.last-job.'+scope.value }
function storeJob(id:string) { if (!scope.value || !uuid(id)) return; try { sessionStorage.setItem(storageKey(),id) } catch { /* 服务器近期记录仍在 */ } }
function savedJob() { try { const id=sessionStorage.getItem(storageKey()); return uuid(id) ? id : '' } catch { return '' } }
function displayTarget(id:string) { return knownTarget(id) ? SERVICE_LABELS[id] : '未识别服务' }
function displayAction(action:string) { return knownAction(action) ? ACTION_LABELS[action] : '未知动作' }
const jobFinal=(s:string)=>['succeeded','failed','interrupted'].includes(s)
function allowed(row:HostService) {
  const id=row.id
  if (!hostOn.value || !knownTarget(id) || id==='db' || !['running','stopped'].includes(row.state) || !Array.isArray(row.actions)) return []
  return row.actions.filter((a): a is OpsAction=>knownAction(a) && localAllow(id,a) && (row.state==='running' ? a!=='start' : a==='start'))
}
function jobBusy() { return !!pendingId.value && (!latest.value || !jobFinal(latest.value.state)) }
function guarded() { return !scope.value || !hostOn.value || jobBusy() || busyPreview.value || busyRun.value || estimating.value || executing.value }
function message(e:unknown) {
  if (!(e instanceof ApiError)) return '无法取得宿主回执。'
  return ({OPS_BUSY:'存在在途业务或另一项维护任务，本次操作未获准。请等任务收尾后再核对。',
    OPS_PREVIEW_STALE:'预检已失效。请刷新服务状态并重新预检。',OPS_NOT_DEPLOYED:'该服务未部署或当前状态不支持此动作。',
    OPS_AGENT_UNAVAILABLE:'宿主执行器暂不可达。',OPS_ACTION_DENIED:'不允许对该服务执行此动作。'} as Record<string,string>)[e.code]
    ?? (e.status===403?'没有执行此操作的权限。':'未取得可验证的宿主回执。')
}
async function readLogs(id:string) {
  if (!scope.value || !hostOn.value || !knownTarget(id) || !hostRows.value.some(r=>r.id===id && ['running','stopped'].includes(r.state))) return
  const seq=++logsSeq, n=epoch; logPending.value=true; log.value=null; logError.value=''
  try { const r=await opsApi.logs(id); if(seq===logsSeq && n===epoch) {
    if(r.target_id!==id || ![r.sampled_lines,r.errors,r.warnings,r.other].every(v=>Number.isSafeInteger(v)&&v>=0)) throw new Error('range')
    log.value=r
  }} catch { if(seq===logsSeq && n===epoch) logError.value='未取得日志摘要；不显示未经核验的原文。' }
  finally { if(seq===logsSeq && n===epoch) logPending.value=false }
}
async function historyList() {
  const n=epoch; if(!scope.value) return
  try { const r=await opsApi.jobs(); if(n===epoch) { jobs.value=r.items.filter(j=>uuid(j.job_id) && knownTarget(j.target_id) && knownAction(j.action)).slice(0,20); jobsError.value=''
    const attached=jobs.value.find(j=>j.state==='running' || j.state==='queued')
    if(!pendingId.value && attached) { void readJob(attached.job_id) }
  } }
  catch { if(n===epoch) jobsError.value='暂时无法读取最近维护记录。' }
}
function stopPoll() { clearTimeout(jobTimer); jobTimer=undefined }
function pollLater(id:string) {
  stopPoll()
  // 有界退避：断线不重放请求，在线事件、重新进入或人工查询均可继续读。
  if(!uuid(id) || !scope.value || pollRound>=12) return
  const delay=[1000,2000,4000,8000,15000,30000][Math.min(pollRound++,5)]!
  jobTimer=setTimeout(()=>void readJob(id),delay)
}
async function readJob(id:string) {
  if(!scope.value || !uuid(id) || (jobBusy() && pendingId.value!==id)) return
  const n=epoch, seq=++lookupSeq; stopPoll()
  if(pendingId.value!==id){ pendingId.value=id; latest.value=null; absentReceipt.value=false; pollRound=0 }
  try {
    const r=await opsApi.job(id)
    if(n!==epoch || seq!==lookupSeq || pendingId.value!==id) return
    if(r.job_id!==id || !knownTarget(r.target_id) || !knownAction(r.action) || !Object.hasOwn(jobLabels,r.state)) throw new Error('invalid receipt')
    latest.value=r; absentReceipt.value=false; jobsError.value=''
    if(jobFinal(r.state)) { void historyList() } else pollLater(id)
  } catch(e) { if(n===epoch && seq===lookupSeq && pendingId.value===id) { absentReceipt.value=e instanceof ApiError && e.status===404 && e.code==='OPS_JOB_NOT_FOUND'; jobsError.value='尚未取得执行结果；恢复连接后只查询原任务，不会再次执行。'; pollLater(id) } }
}
function stopTracking() {
  if(busyRun.value || !(absentReceipt.value || latest.value?.state==='unconfirmed')) return
  stopPoll();++lookupSeq;pendingId.value='';latest.value=null;absentReceipt.value=false;jobsError.value='';serviceError.value=''
  try { sessionStorage.removeItem(storageKey()) } catch { /* 不更改宿主任务 */ }
}
function reconnect() { if(scope.value && pendingId.value) { pollRound=0; void readJob(pendingId.value) } }
async function preflight(row:HostService,action:OpsAction) {
  if(guarded() || !knownTarget(row.id) || !allowed(row).includes(action)) return
  const n=epoch; busyPreview.value=true; serviceError.value=''; servicePlan.value=null
  try {
    const p=await opsApi.servicePreview(row.id,action)
    if(n!==epoch) return
    if(p.target_id!==row.id || p.action!==action || !uuid(p.job_id) || !p.preview_token || !Number.isFinite(Date.parse(p.expires_at))) throw new Error('invalid preview')
    servicePlan.value=p; serviceConfirm.value=true
  } catch(e){ if(n===epoch)serviceError.value=message(e) }
  finally { if(n===epoch)busyPreview.value=false }
}
function cancelService() { serviceConfirm.value=false;servicePlan.value=null }
function clearClosedPlan() { if(!serviceConfirm.value) servicePlan.value=null }
async function performService() {
  const p=servicePlan.value, row=hostRows.value.find(r=>r.id===p?.target_id)
  if(!serviceConfirm.value || !p || guarded()) return
  cancelService()
  if(!row || !allowed(row).includes(p.action) || Date.parse(p.expires_at)<=Date.now()) { serviceError.value='预检已失效。请重新预检。'; return }
  const n=epoch, op=++executionSeq
  busyRun.value=true; absentReceipt.value=false; storeJob(p.job_id);pendingId.value=p.job_id;latest.value=null;pollRound=0;serviceError.value=''
  try {
    const r=await opsApi.serviceExecute(p)
    if(n!==epoch || executionSeq!==op || pendingId.value!==p.job_id) return
    if(r.job_id!==p.job_id || r.action!==p.action || r.target_id!==p.target_id || !Object.hasOwn(jobLabels,r.state)) throw new Error('invalid ack')
    latest.value=r
    if(!jobFinal(r.state))pollLater(p.job_id)
    void historyList()
  } catch(e){
    if(n!==epoch || executionSeq!==op) return
    if(e instanceof ApiError && [400,403,409,422].includes(e.status)) {
      ++lookupSeq;stopPoll();pendingId.value='';latest.value=null;try{sessionStorage.removeItem(storageKey())}catch{/* 无法使用 storage */}
      serviceError.value=message(e)
    } else {
      serviceError.value='提交后未取得明确回执。只查询原任务，不会自动重复执行。'
      pollLater(p.job_id)
    }
  } finally { if(n===epoch && executionSeq===op)busyRun.value=false }
}
function hostReset() { absentReceipt.value=false; ++logsSeq;++lookupSeq;++executionSeq;stopPoll();pollRound=0; jobs.value=[]; latest.value=null; pendingId.value='';jobsError.value='';serviceError.value='';log.value=null;logError.value='';servicePlan.value=null;serviceConfirm.value=false;busyPreview.value=false;busyRun.value=false;logPending.value=false }
onMounted(()=>window.addEventListener('online',reconnect))
onBeforeUnmount(()=>{ window.removeEventListener('online',reconnect);hostReset() })

watch(scope,()=>{ ++epoch; hostReset(); discard(); result.value=null; status.value=null; statusError.value=''; cacheError.value=''; loading.value=false; executing.value=false; estimating.value=false; if(scope.value) {
  const saved=savedJob(); if(saved) { pendingId.value=saved; void readJob(saved) }
  void refresh()
} },{immediate:true})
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
        <p class="muted"><template v-if="!hostOn">未取得宿主机指标；</template>以上是应用和容器数据，不代表整台服务器。挂载同一磁盘的容量不能相加。</p>
      </template>
    </SettingSection>
    <SettingSection v-if="status" title="服务与本地模型" description="模型配置、文件校验和进程在线是不同的状态。这里不提供单模型加载或卸载。" stacked>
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
      <p v-if="!hostOn || status.diagnostics?.state!=='available'" class="muted">日志摘要未接入：当前只显示上述有限状态和证据，不读取或展示原始系统日志。</p>
    </SettingSection>
    <SettingSection v-if="hostOn || pendingId" title="宿主服务与维护" description="这里只提供执行器当前允许的动作。数据库只读；配置未启用或未部署的服务没有操作按钮。" stacked>
      <template v-if="hostOn && status">
        <dl class="metrics">
          <div><dt>宿主 CPU</dt><dd>{{ measure(status.host.cpu_percent,'%') }}</dd></div>
          <div><dt>宿主内存（已用 / 总量）</dt><dd>{{ bytes(status.host.memory_used_bytes) }} / {{ bytes(status.host.memory_total_bytes) }}</dd></div>
          <div><dt>宿主磁盘（可用 / 总量）</dt><dd>{{ bytes(status.host.disk_free_bytes) }} / {{ bytes(status.host.disk_total_bytes) }}</dd></div>
        </dl>
        <p class="muted">实体识别、向量检索、OCR 在应用或后台任务的进程中运行；需要重新加载时，应先等在途任务收尾，再受控重启所属服务。</p>
        <ul class="rows host-services"><li v-for="svc in hostRows" :key="svc.id">
          <div class="host-name"><b>{{ displayTarget(svc.id) }}</b><span>{{ hostStates[svc.state] ?? '状态未知' }}<template v-if="svc.state==='running'"> · {{ healthLabels[svc.health ?? 'unknown'] ?? '健康状态未知' }}</template></span></div>
          <div class="ctrls">
            <el-button v-if="status.diagnostics?.state==='available' && ['running','stopped'].includes(svc.state)" size="small" :disabled="logPending" :aria-label="'查看'+displayTarget(svc.id)+'日志摘要'" @click="readLogs(svc.id)">日志摘要</el-button>
            <el-button v-for="a in allowed(svc)" :key="a" size="small" :disabled="guarded() || confirmOpen || serviceConfirm" :aria-label="displayAction(a)+displayTarget(svc.id)" @click="preflight(svc,a)">{{ displayAction(a) }}</el-button>
          </div>
        </li></ul>
        <p v-if="!hostRows.length" class="muted">未取得已识别的服务，不能执行维护。</p>
        <SiNotice v-if="log" type="info" :closable="false" :title="displayTarget(log.target_id)+' · 脱敏日志摘要'" :description="'采样 '+log.sampled_lines+' 行：错误 '+log.errors+'，警告 '+log.warnings+'，其他 '+log.other+'。'+(log.truncated?'已按采样上限截断。':'')+'不返回日志原文。'" />
        <SiNotice v-if="logError" type="warning" :closable="false" :title="logError" />
      </template>
      <SiNotice v-if="serviceError" type="warning" :closable="false" :title="serviceError" />
      <div v-if="pendingId" class="receipt" role="status">
        <b>维护任务回执</b>
        <p v-if="latest">{{ displayAction(latest.action) }}{{ displayTarget(latest.target_id) }}：{{ jobLabels[latest.state] ?? '结果尚未确认' }}。{{ codes[latest.code ?? ''] ?? '' }}</p>
        <p v-else>尚未取得执行结果。断线后将只查询原任务，不会再次执行。</p>
        <el-button size="small" @click="reconnect">查询原任务</el-button>
        <template v-if="!busyRun && (absentReceipt || latest?.state==='unconfirmed')"><el-button link @click="stopTracking">结束本页跟踪</el-button><p class="muted">仅停止本页查询，不会撤销、重试或删除任务。仍可从维护记录查询。</p></template>
      </div>
      <p v-if="jobsError" class="muted" role="status">{{ jobsError }}</p>
      <div v-if="hostOn || jobs.length" class="job-history">
        <h3>最近维护记录</h3><el-button link @click="historyList">刷新维护记录</el-button>
        <ul v-if="jobs.length" class="rows"><li v-for="j in jobs" :key="j.job_id"><b>{{ displayAction(j.action) }}{{ displayTarget(j.target_id) }}</b><span>{{ jobLabels[j.state] ?? '结果尚未确认' }}</span><el-button size="small" link :disabled="jobBusy() && j.job_id!==pendingId" @click="readJob(j.job_id)">查询结果</el-button></li></ul>
        <p v-else-if="!jobsError" class="muted">暂无已返回的维护记录。</p>
      </div>
    </SettingSection>
    <el-dialog v-model="serviceConfirm" title="确认受控维护" width="min(480px, 94vw)" :close-on-click-modal="false" :destroy-on-close="true" @closed="clearClosedPlan">
      <template v-if="servicePlan">
        <p>将{{ displayAction(servicePlan.action) }}{{ displayTarget(servicePlan.target_id) }}。执行前公司服务器会再次核对权限、服务状态及在途任务；繁忙时不强制执行。</p>
        <p v-if="servicePlan.disconnect_expected || ['app','web'].includes(servicePlan.target_id)" class="warn-text">网页或桌面端可能短暂断线。恢复后会查询同一个维护任务，不会自动再发一次指令。</p>
        <p v-else-if="servicePlan.action==='stop'" class="warn-text">停止后，该服务暂时无法处理新任务，直至管理员重新启动。</p>
        <p class="muted">本次预检有效至 {{ formatDateTime(servicePlan.expires_at) }}（北京时间）。</p>
      </template>
      <template #footer><el-button @click="cancelService">取消</el-button><el-button type="primary" :disabled="!servicePlan || busyRun" @click="performService">确认执行</el-button></template>
    </el-dialog>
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
.host-name {display:grid;gap:3px;flex:1;min-width:11em}.host-name span {font:var(--si-font-caption);color:var(--si-ink-3)}
.ctrls {display:flex;align-items:center;flex-wrap:wrap;gap:6px}.receipt {padding:12px;margin-top:12px;background:var(--si-card-2);border:1px solid var(--si-hair);border-radius:var(--si-radius-md)}
.warn-text {color:var(--si-warn-ink)}.job-history h3 {display:inline-block;margin-right:12px}
.check-row p {margin:2px 0}.sr-only {position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
</style>
