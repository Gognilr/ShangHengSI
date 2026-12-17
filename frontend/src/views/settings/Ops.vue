<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { platform } from '@/platform'
import { ApiError } from '@/api/http'
import { CACHE_LABELS, knownCategory, opsApi, ACTION_LABELS, knownAction, knownTarget, localAllow, SERVICE_LABELS, type HostService, type LogSummary, type OpsAction, type ServiceJob, type ServicePreview, type StagedRelease, type ReleasePreflight, type CacheCategory, type CachePreview, type CacheSummary, type OpsStatus, type PreviewRow } from '@/api/ops'
import { useAuthStore } from '@/stores/auth'
import { formatDateTime } from '@/utils/time'
import ReleaseExecution from '@/components/ops/ReleaseExecution.vue'
import DesktopPublication from '@/components/ops/DesktopPublication.vue'
import SendAnnouncement from '@/components/ops/SendAnnouncement.vue'
import SystemStatus from '@/components/settings/SystemStatus.vue'
import SettingSection from '@/components/SettingSection.vue'
import OpsModelRows from '@/components/ops/OpsModelRows.vue'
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
const modelServices = ['transcriber', 'translator'] as const
// 一个服务只渲染一次。容器证据决定动作；模型清单/心跳不能授权启停。
const serviceInventory = computed(() => Object.keys(SERVICE_LABELS).map(id => ({
  id, host: hostRows.value.find(r => r.id === id),
  app: status.value?.services.find(r => r.id === id),
})))
const modelGroup = (id: string) => id === 'transcriber' || id === 'translator'
const inventories = computed(() => [
  { label: '独立模型服务', entries: serviceInventory.value.filter(row => modelGroup(row.id)) },
  { label: '基础服务', entries: serviceInventory.value.filter(row => !modelGroup(row.id)) },
])
function modelMembers(id: string) {
  return (status.value?.models ?? []).filter(m => id === 'transcriber'
    ? m.id === 'asr' || m.id.startsWith('asr-')
    : id === 'translator' ? m.id === 'mt' || m.id.startsWith('mt-') : false)
}
const embedded = computed(() => (status.value?.models ?? []).filter(m =>
  !modelServices.some(id => modelMembers(id).some(x => x.id === m.id))))
function unavailableReason(id: string, row?: HostService) {
  if (!hostOn.value) return '未接通宿主执行器，请运维人员核对连接后刷新。'
  if (!row || row.state === 'unknown') return '未取得可信的运行状态；暂不能执行操作。'
  if (row.state === 'disabled') return '部署配置未启用。网页不能修改部署配置。'
  if (row.state === 'missing') return '未部署此服务，网页不能创建容器。'
  if (id === 'db') return '数据库仅供查看。'
  return '宿主未允许当前操作。'
}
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
    if(jobFinal(r.state)) { void refresh() } else pollLater(id)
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
    if(!jobFinal(r.state)) { pollLater(p.job_id); void historyList() }
    else void refresh()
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

// 离线包不在浏览器解压/验签。用户选中的 File 按服务端确认的偏移分段，绝不自动重放未知回执。
const releaseOpen=ref(false), objects=ref<StagedRelease[]>([]), listKnown=ref(false)
const releaseError=ref(''), releaseNote=ref(''), releaseBusy=ref<'list'|'upload'|'check'|'delete'|''>('')
const limits=ref({chunk:0,max:0}), resumeId=ref(''), removeId=ref('')
const localArchive=shallowRef<File|null>(null), localSignature=shallowRef<File|null>(null), inputKey=ref(0)
const report=ref<ReleasePreflight|null>(null), reviewed=ref<string[]>([])
let transfer:AbortController|undefined
const chunkLimit=32*1024*1024, totalLimit=12*1024**3
const checkNames={signature:'离线签名与 SHA-256',archive:'受控归档内容',version:'目标版本',base_images:'沿用的基础镜像',disk:'部署磁盘空间',backup:'备份状态',caddy:'Caddy 配置差异',pve_snapshot:'PVE 快照',maintenance_window:'停机窗口',recovery:'恢复指引'} as const
const reasons:Record<string,string>={SIGNATURE_VERIFIED:'签名可信，摘要与本包相符',ARCHIVE_VERIFIED:'受控归档结构已核对',VERSION_NEWER:'目标版本高于当前版本',VERSION_NOT_NEWER:'目标版本不高于当前版本',BASE_VERSION_MISMATCH:'无法沿用当前基础版本',HOST_EVIDENCE_MISSING:'尚未取得可信宿主证据',BASE_IMAGES_VERIFIED:'已核对沿用的基础镜像',BASE_IMAGES_MISSING:'缺少所需基础镜像',DISK_SUFFICIENT:'可用空间满足要求',DISK_INSUFFICIENT:'可用空间不足',BACKUP_VERIFIED:'已取得备份成功记录，仍需核对恢复可用性',BACKUP_NOT_VERIFIED:'未取得符合要求的备份记录',CADDY_UNCHANGED:'未发现需人工处理的配置差异',CADDY_REVIEW_REQUIRED:'存在配置差异、待处理 .new 或无法排除差异，须人工核对后重新预检',PVE_SNAPSHOT_REQUIRED:'现场创建并记录可回退的快照',WINDOW_CONFIRMATION_REQUIRED:'由业务负责人批准停机窗口',SSH_RECOVERY_GUIDE:'由有权限的运维人员核对恢复手册'}
const checkRows=computed(()=>Object.entries(checkNames).map(([id,label])=>{
  const found=report.value?.checks.filter(c=>c.id===id) ?? [], c=found.length===1?found[0]:undefined
  const known=c && Object.hasOwn(reasons,c.code) && ['pass','manual','blocked'].includes(c.state)
  return {id,label,state:known?c!.state:'blocked',reason:known?reasons[c!.code]:'未取得可核对的结论'}
}))
const shapeKnown=computed(()=>report.value?.checks.length===Object.keys(checkNames).length && report.value.checks.every(c=>Object.hasOwn(checkNames,c.id)))
const manualSteps=['pve_snapshot','maintenance_window','recovery']
const manualOnly=computed(()=>shapeKnown.value && report.value?.state==='manual_review' && report.value.remote_execution===false
  && checkRows.value.every(r=>r.state===(manualSteps.includes(r.id)?'manual':'pass')))
const caddyOnly=computed(()=>shapeKnown.value && report.value?.remote_execution===false && report.value?.state==='blocked' && checkRows.value.some(r=>r.id==='caddy'&&r.state==='blocked')
  && report.value.checks.some(c=>c.id==='caddy'&&c.code==='CADDY_REVIEW_REQUIRED')
  && checkRows.value.every(r=>r.id==='caddy' || (manualSteps.includes(r.id) ? r.state==='manual' : r.state==='pass')))
const onsite=[
  ['snapshot','已在 PVE 创建可回退快照，并记录其标识。'],
  ['backup','已核对最近备份、校验结果、对应密钥和恢复验证记录。'],
  ['window','已获业务停机窗口批准，通知使用方并确认在途任务已收尾。'],
  ['recovery','已核对恢复手册、回退负责人和独立 SSH 管理路径；遇 Caddy 差异先人工核对。'],
] as const
function clearPicks(){localArchive.value=null;localSignature.value=null;resumeId.value='';++inputKey.value}
function clearReport(){report.value=null;reviewed.value=[]}
function releaseReset(){transfer?.abort();transfer=undefined;releaseOpen.value=false;objects.value=[];listKnown.value=false;limits.value={chunk:0,max:0};releaseBusy.value='';releaseError.value='';releaseNote.value='';removeId.value='';clearPicks();clearReport()}
function validRelease(r:StagedRelease) {return !!r && uuid(r.id) && /^[0-9a-f]{64}$/.test(r.sha256) && Number.isSafeInteger(r.expected_bytes) && r.expected_bytes>0 && Number.isSafeInteger(r.received_bytes) && r.received_bytes>=0 && r.received_bytes<=r.expected_bytes && (r.state==='uploading' || (r.state==='staged' && r.received_bytes===r.expected_bytes))}
function record(r:StagedRelease) {objects.value=[r,...objects.value.filter(x=>x.id!==r.id)]}
async function listReleases(){
  if(!scope.value || releaseBusy.value) return
  releaseOpen.value=true;releaseBusy.value='list';releaseError.value='';releaseNote.value='';listKnown.value=false;clearReport()
  const n=epoch
  let sole:StagedRelease|undefined
  try {const list=await opsApi.packages();if(n!==epoch)return
    if(!Array.isArray(list.items)||!list.items.every(validRelease)||!Number.isSafeInteger(list.chunk_bytes)||list.chunk_bytes<=0||!Number.isSafeInteger(list.max_bytes)||list.max_bytes<=0) throw new Error('shape')
    objects.value=list.items;limits.value={chunk:Math.min(list.chunk_bytes,chunkLimit),max:Math.min(list.max_bytes,totalLimit)};listKnown.value=true
    if(objects.value.length===1 && objects.value[0]?.state==='staged') sole=objects.value[0]
    if(resumeId.value && !objects.value.some(r=>r.id===resumeId.value && r.state==='uploading')) clearPicks()
  } catch{if(n===epoch){objects.value=[];releaseError.value='未取得可用暂存列表。请检查权限和连接后刷新。'}}
  finally{if(n===epoch)releaseBusy.value=''}
  if(sole && n===epoch)await checkRelease(sole)
}
const archiveInput = ref<HTMLInputElement | null>(null)
const sigInput = ref<HTMLInputElement | null>(null)
function pickRelease(event:Event, sig:boolean) {
  const file=(event.target as HTMLInputElement).files?.[0] ?? null
  if(sig)localSignature.value=file;else localArchive.value=file
  clearReport();releaseNote.value='';releaseError.value=''
}
function resume(r:StagedRelease){if(releaseBusy.value || r.state!=='uploading')return;clearPicks();resumeId.value=r.id;clearReport();releaseError.value='';releaseNote.value='请重新选择同一份归档。将从服务器已确认的偏移继续，不会重新上传已接收的块。'}
function releaseProblem(e:unknown){
  if(e instanceof ApiError) {
    if(e.status===403) return '没有暂存或检查更新包的权限。'
    if(e.status===422) return '服务器拒绝此包：签名、文件摘要、格式或归档内容未通过核验。'
    if(e.status===503) return '未取得受信任公钥或可靠的部署证据，请联系密钥保管人或运维负责人。'
    if(e.status===409 || e.status===413) return '包状态、上传偏移或暂存配额不符。'
  }
  return '没有取得可验证的服务端回执。'
}
const canUpload=computed(()=>listKnown.value && !releaseBusy.value && !!localArchive.value && (!!resumeId.value || !!localSignature.value))
async function uploadRelease(){
  if(!scope.value || !canUpload.value || !localArchive.value)return
  const archive=localArchive.value, sig=localSignature.value, n=epoch, prev=objects.value.find(r=>r.id===resumeId.value)
  clearReport();releaseNote.value='';releaseError.value=''
  if(!archive.size || archive.size>limits.value.max){releaseError.value='归档为空或超过当前暂存上限。';return}
  if(resumeId.value && (!prev || prev.state!=='uploading' || prev.expected_bytes!==archive.size)){releaseError.value='所选归档大小与这次暂存记录不同。';return}
  const ctl=new AbortController();transfer=ctl;releaseBusy.value='upload';const done=platform.lifecycle.acquireBusyGuard('upload')
  let staged:StagedRelease|undefined
  try{
    let row=prev
    if(!row){
      if(!sig || sig.size<=0 || sig.size>4096 || !sig.name.toLowerCase().endsWith('.sig')){releaseError.value='请选择随包提供的 .sig 签名文件（最多 4 KiB），不要选择密钥。';return}
      const text=await sig.text();if(n!==epoch || ctl.signal.aborted)return
      let envelope:Record<string,unknown>
      try{envelope=JSON.parse(text)}catch{releaseError.value='签名文件须为发布工具生成的 JSON；不会上传密钥或其他文件。';return}
      if(!envelope || typeof envelope!=='object' || Array.isArray(envelope) || Object.keys(envelope).sort().join(',')!=='schema,sha256,signature,size_bytes'
        || envelope.schema!=='shanghengsi-server-release-v1' || typeof envelope.sha256!=='string' || !/^[0-9a-f]{64}$/.test(envelope.sha256) || envelope.size_bytes!==archive.size
        || typeof envelope.signature!=='string' || !/^[A-Za-z0-9+/]{86}==$/.test(envelope.signature)){
        releaseError.value='签名信封与所选归档不符。请选择原包及配套 .sig；不接受私钥或公钥。';return
      }
      row=await opsApi.stage(text)
      if(n!==epoch||ctl.signal.aborted)return
      if(!validRelease(row)||row.sha256!==envelope.sha256||row.expected_bytes!==archive.size)throw new Error('ack')
    }
    record(row);resumeId.value=row.id
    while(row.received_bytes<archive.size){
      const offset=row.received_bytes,end=Math.min(archive.size,offset+limits.value.chunk)
      const ack=await opsApi.append(row.id,archive.slice(offset,end),offset,ctl.signal)
      if(n!==epoch || ctl.signal.aborted)return
      if(!validRelease(ack)||ack.id!==row.id||ack.sha256!==row.sha256||ack.expected_bytes!==archive.size||ack.received_bytes!==end)throw new Error('offset')
      row=ack;record(row)
    }
    if(row.state!=='staged')throw new Error('not staged')
    clearPicks();staged=row
  }catch(e){if(n===epoch){listKnown.value=false;releaseError.value=releaseProblem(e)+'请先刷新暂存列表，再决定是否续传。不会自动重试。'}}
  finally{done();if(n===epoch){releaseBusy.value='';transfer=undefined}}
  if(staged && n===epoch)await checkRelease(staged)
}
async function checkRelease(r:StagedRelease){
  if(!scope.value||!listKnown.value||releaseBusy.value||r.state!=='staged')return
  const n=epoch;clearReport();releaseBusy.value='check';releaseError.value='';releaseNote.value=''
  try{const v=await opsApi.preflight(r.id);if(n!==epoch)return
    if(v.package_id!==r.id||v.sha256!==r.sha256||v.remote_execution!==false||!['manual_review','blocked'].includes(v.state)||!Array.isArray(v.checks)) throw new Error('shape')
    report.value=v
  }catch(e){if(n===epoch)releaseError.value=releaseProblem(e)+'未获可用预检报告，不应进行升级。'}
  finally{if(n===epoch)releaseBusy.value=''}
}
function closeRemove(visible:boolean){if(!visible)removeId.value=''}
async function deleteRelease(){
  const id=removeId.value
  if(!scope.value||!uuid(id)||releaseBusy.value || !listKnown.value)return
  const n=epoch;removeId.value='';releaseBusy.value='delete';releaseNote.value='';releaseError.value=''
  try {await opsApi.discardPackage(id);if(n===epoch){objects.value=objects.value.filter(r=>r.id!==id);if(resumeId.value===id)clearPicks();clearReport();releaseNote.value='已移除该暂存包，不影响现有服务。'}}
  catch(e){if(n===epoch){listKnown.value=false;releaseError.value=releaseProblem(e)+'请刷新暂存列表核对。'}}
  finally{if(n===epoch)releaseBusy.value=''}
}

watch(scope,()=>{ ++epoch; releaseReset(); hostReset(); discard(); result.value=null; status.value=null; statusError.value=''; cacheError.value=''; loading.value=false; executing.value=false; estimating.value=false; if(scope.value) {
  const saved=savedJob(); if(saved) { pendingId.value=saved; void readJob(saved) }
  void refresh()
} },{immediate:true})
onBeforeUnmount(()=>{ ++epoch; releaseReset(); discard() })
</script>

<template>
  <div class="ops" role="region" aria-label="系统运维">
    <SystemStatus v-if="auth.can('sys.data') && !scope" :key="auth.user?.id" />
    <template v-if="scope">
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
      <dl v-if="hostOn && status" class="metrics">
        <div><dt>宿主 CPU</dt><dd>{{ measure(status.host.cpu_percent,'%') }}</dd></div>
        <div><dt>宿主内存（已用 / 总量）</dt><dd>{{ bytes(status.host.memory_used_bytes) }} / {{ bytes(status.host.memory_total_bytes) }}</dd></div>
        <div><dt>宿主磁盘（可用 / 总量）</dt><dd>{{ bytes(status.host.disk_free_bytes) }} / {{ bytes(status.host.disk_total_bytes) }}</dd></div>
      </dl>
    </SettingSection>
    <SettingSection v-if="status || pendingId" title="服务与本地模型" stacked>
      <template v-if="status" #actions><el-button size="small" :loading="loading" @click="refresh">刷新状态</el-button></template>
      <template v-if="status">
        <div class="service-overview">
          <SiBadge :tone="hostOn ? 'ok' : 'warn'" dot>{{ hostOn ? '已接通宿主执行器' : '未接通宿主执行器 · 仅显示应用观测' }}</SiBadge>
          <span class="muted">采样 {{ formatDateTime(status.observed_at) }}（北京时间）</span>
        </div>
        <div class="service-inventory">
          <section v-for="group in inventories" :key="group.label" class="service-group" :aria-label="group.label">
            <div class="service-grid service-columns" aria-hidden="true">
              <strong>{{ group.label }}</strong><span>宿主状态</span><span>应用观测</span><span>维护</span>
            </div>
            <h3 class="compact-group-title">{{ group.label }}</h3>
            <ul class="service-rows">
              <li v-for="{id,host,app} in group.entries" :key="id" class="service-row">
                <div class="service-grid">
                  <b class="service-name">{{ displayTarget(id) }}</b>
                  <div class="service-field">
                    <span class="compact-label">宿主状态</span>
                    <SiBadge :tone="hostOn && host?.state === 'running' ? 'ok' : 'neutral'" dot>
                      {{ hostOn && host ? hostStates[host.state] ?? '状态未知' : '未取得' }}
                    </SiBadge>
                    <small v-if="hostOn && host?.state === 'running'">{{ healthLabels[host.health ?? 'unknown'] ?? '健康状态未知' }}</small>
                  </div>
                  <div class="service-field">
                    <span class="compact-label">应用观测</span>
                    <span>{{ app ? serviceLabel(app) : '未取得' }}</span>
                    <small v-if="app && app.evidence !== 'NO_EXECUTOR'">{{ evidence[app.evidence] ?? '无可验证证据' }}</small>
                  </div>
                  <div class="service-maint">
                    <span class="compact-label">维护</span>
                    <div v-if="hostOn && host" class="ctrls">
                      <el-button v-if="status.diagnostics?.state==='available' && ['running','stopped'].includes(host.state)" size="small" :disabled="logPending" :aria-label="'查看'+displayTarget(id)+'日志摘要'" @click="readLogs(id)">日志摘要</el-button>
                      <el-button v-for="a in allowed(host)" :key="a" size="small" :disabled="guarded() || confirmOpen || serviceConfirm" :aria-label="displayAction(a)+displayTarget(id)" @click="preflight(host,a)">{{ displayAction(a) }}</el-button>
                    </div>
                    <small v-if="id === 'db'">只读</small>
                    <small v-else-if="hostOn && (!host || !allowed(host).length)">{{ unavailableReason(id,host) }}</small>
                    <span v-else-if="!hostOn" aria-hidden="true">—</span>
                  </div>
                </div>
                <details v-if="modelMembers(id).length" class="service-models">
                  <summary>模型配置与校验（{{ modelMembers(id).length }} 项）</summary>
                  <OpsModelRows :models="modelMembers(id)" />
                </details>
              </li>
              <li v-if="group.label === '独立模型服务' && embedded.length" class="service-row embedded-models">
                <details class="service-models">
                  <summary>进程内模型（{{ embedded.length }} 项） · 仅查看配置与校验</summary>
                  <p class="muted">实体识别、向量检索和 OCR 共用进程，不能逐个启停。</p>
                  <OpsModelRows :models="embedded" />
                </details>
              </li>
            </ul>
          </section>
        </div>
        <p v-if="!status.models_available" class="muted">未取得本地模型配置与校验证据。</p>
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
    <SystemStatus v-if="auth.can('sys.data')" :key="auth.user?.id" storage-only />
    <DesktopPublication :key="scope" />
    <SendAnnouncement :key="'notices-' + scope" />
    <SettingSection title="离线更新包" description="暂存和预检不会安装。受控升级需要另行确认；桌面客户端更新使用独立通道。" stacked>
      <template #actions><el-button :disabled="!!releaseBusy" @click="listReleases">{{ releaseOpen ? '刷新暂存列表' : '管理离线更新包' }}</el-button></template>
      <template v-if="releaseOpen">
        <p v-if="releaseBusy==='list'" role="status">正在读取本人暂存的更新包…</p>
        <SiNotice v-if="releaseError" type="warning" :closable="false" :title="releaseError" />
        <p v-if="releaseNote" aria-live="polite">{{ releaseNote }}</p>
        <template v-if="listKnown">
          <h3>{{ resumeId ? '继续已有暂存' : '暂存新包' }}</h3>
          <p class="muted">选择服务器包与 Ed25519 配套 .sig；不是 Windows 代码签名，不上传密钥。上限 {{ bytes(limits.max) }}。此处不解压或运行更新包。</p>
          <fieldset :key="inputKey" class="release-input" :disabled="!!releaseBusy">
            <legend class="sr-only">选择离线发布材料</legend>
            <div class="file-field">
              <span class="file-label">离线发布包</span>
              <div class="file-picker">
                <input ref="archiveInput" class="sr-only" type="file" accept=".tar.gz,.tgz" aria-label="离线发布包" @change="pickRelease($event,false)">
                <el-button size="small" :disabled="!!releaseBusy" @click="archiveInput?.click()">{{ localArchive ? '重新选择' : '选择发布包' }}</el-button>
                <span class="file-name" :class="{ empty: !localArchive }">
                  {{ localArchive ? `${localArchive.name}（${bytes(localArchive.size)}）` : '未选择文件（.tar.gz / .tgz）' }}
                </span>
              </div>
            </div>
            <div v-if="!resumeId" class="file-field">
              <span class="file-label">配套签名文件</span>
              <div class="file-picker">
                <input ref="sigInput" class="sr-only" type="file" accept=".sig" aria-label="配套签名文件" @change="pickRelease($event,true)">
                <el-button size="small" :disabled="!!releaseBusy" @click="sigInput?.click()">{{ localSignature ? '重新选择' : '选择签名文件' }}</el-button>
                <span class="file-name" :class="{ empty: !localSignature }">
                  {{ localSignature ? `${localSignature.name}（${bytes(localSignature.size)}）` : '未选择文件（.sig）' }}
                </span>
              </div>
            </div>
          </fieldset>
          <div class="ctrls"><el-button type="primary" :disabled="!canUpload" @click="uploadRelease">{{ resumeId ? '继续上传' : '暂存更新包' }}</el-button>
            <el-button v-if="resumeId" :disabled="!!releaseBusy" link @click="clearPicks">改选新包</el-button>
          </div>
          <p v-if="releaseBusy==='upload'" role="status">正分块上传到公司服务器；列表显示已确认接收量。</p>
          <h3>本人暂存的包</h3>
          <p v-if="!objects.length" class="muted">暂无更新包。</p>
          <ul class="rows"><li v-for="r in objects" :key="r.id">
            <div class="package-meta"><b>{{ r.sha256.slice(0,12) }}… <span>{{ r.state==='staged'?'已收全 · 尚须预检':'上传未完成' }}</span></b>
              <span>{{ bytes(r.received_bytes) }} / {{ bytes(r.expected_bytes) }} · {{ formatDateTime(r.expires_at) }} 到期</span>
              <details><summary>完整 SHA-256</summary><code>{{ r.sha256 }}</code></details>
            </div>
            <div class="ctrls"><el-button v-if="r.state==='staged'" size="small" :disabled="!!releaseBusy" @click="checkRelease(r)">运行预检</el-button>
              <el-button v-else size="small" :disabled="!!releaseBusy" @click="resume(r)">选择此包续传</el-button>
              <el-button size="small" :disabled="!!releaseBusy" @click="removeId=r.id">移除暂存包</el-button></div>
          </li></ul>
        </template>
        <p v-if="releaseBusy==='check'" role="status">正在核对签名、版本、归档内容与部署前置条件…</p>
        <div v-if="report" class="preflight">
          <SiNotice :type="manualOnly?'info':'warning'" :closable="false" :title="manualOnly?'技术预检已返回，仍须现场核对':caddyOnly?'Caddy 配置待核对，不能直接启动服务':'预检有阻塞，不能进入部署'" description="没有安装、重启或更改现有部署。预检不是发布授权。" />
          <h3>服务器 {{ report.installed_version || '当前版本未核实' }} → {{ report.version || '目标版本未知' }}</h3>
          <p class="release-announcement">{{ report.announcement || '此包未随附本版升级公告，请核对发布说明。' }}</p>
          <p>目标版本 {{ report.version || '未知' }} · 基础版本 {{ report.base_version || '未指定' }} · 检查于 {{ formatDateTime(report.checked_at) }}</p>
          <ul class="rows"><li v-for="c in checkRows" :key="c.id"><b>{{ c.label }}</b><SiBadge :tone="c.state==='pass'?'ok':c.state==='manual'?'neutral':'warn'">{{ c.state==='pass'?'已核对':c.state==='manual'?'现场核对':'阻塞' }}</SiBadge><span>{{ c.reason }}</span></li></ul>
          <h3>人工部署前必核对</h3>
          <p class="muted">以下勾选仅供本次核对，不会创建快照、补做备份、批准停机或触发执行。</p>
          <fieldset><legend class="sr-only">现场核对清单</legend><label v-for="[key,label] in onsite" :key="key" class="check-row"><input v-model="reviewed" type="checkbox" :value="key">{{ label }}</label></fieldset>
          <p v-if="caddyOnly">先核对配置。仅当宿主支持受控暂停并能复核完整配置时，才可准备此次升级。</p>
          <p v-else-if="!manualOnly">先处理上方阻塞并重新预检；不要据此包开始部署。</p>
          <p v-else-if="reviewed.length<onsite.length">仍有 {{ onsite.length-reviewed.length }} 项现场条件待核对。</p>
          <p v-else>本页清单已勾选，尚未执行升级。由负责人另行决定是否进入已批准的停机窗口。</p>
        </div>
        <details><summary>SSH 人工操作与恢复指引</summary>
          <ol class="handoff"><li>先看随发布材料附带的《运维说明》第 11 节「升级」和第 10 节「恢复与恢复失败怎么办」。预检有阻塞、签名不可信或未获现场授权时不要开始。</li>
            <li>有权限的运维人员应独立核对 SSH 主机指纹、公钥信任与完整 SHA-256，确认快照、备份及停机窗口。将同一份已验证的包解至新的受控目录，不覆盖现有运行目录。</li>
            <li>条件齐备后，按手册通过 SSH 人工运行 <code>scripts/upgrade.sh</code>，指向当前部署目录。保留脚本的快照确认与升级前备份，不跳过保护步骤。</li>
            <li>若出现 <code>Caddyfile.new</code> 或 <code>caddy/*.new</code>，暂停后续操作，人工核对并验证配置。健康检查失败时保留现状与日志，按恢复手册处理，不自动覆写数据库。</li></ol>
        </details>
      </template>
      <ReleaseExecution :key="scope" :owner="scope" :open="releaseOpen" :report="report"
        :eligible="Boolean(manualOnly || caddyOnly)" :attested="reviewed.length===onsite.length" />
    </SettingSection>
    <el-dialog :model-value="!!removeId" title="移除这份暂存包？" width="min(440px, 94vw)" :close-on-click-modal="false" @update:model-value="closeRemove">
      <p>仅删除本人在专用暂存区的包（SHA-256 前缀 {{ objects.find(r=>r.id===removeId)?.sha256.slice(0,12) }}）。不删除已部署版本或备份；如需再用，请重新上传。</p>
      <template #footer><el-button @click="removeId=''">取消</el-button><el-button type="primary" @click="deleteRelease">确认移除</el-button></template>
    </el-dialog>
    <el-dialog v-model="serviceConfirm" title="确认受控维护" width="min(480px, 94vw)" :close-on-click-modal="false" :destroy-on-close="true" @closed="clearClosedPlan">
      <template v-if="servicePlan">
        <p v-if="modelGroup(servicePlan.target_id)" class="warn-text">
          本次维护影响整个{{ displayTarget(servicePlan.target_id) }}服务<template v-if="modelMembers(servicePlan.target_id).length">及其 {{ modelMembers(servicePlan.target_id).length }} 个模型组件</template>，不是对某一个组件的操作。
        </p>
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
    </template>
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
.release-input {display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px;max-width:680px}.package-meta {display:grid;gap:4px}
.file-field {display:grid;gap:6px;padding:10px 12px;border:1px solid var(--si-hair);border-radius:var(--si-radius-md);background:var(--si-card-2)}
.file-label {font:var(--si-font-caption);font-weight:600;color:var(--si-ink-2)}
.file-picker {display:flex;align-items:center;flex-wrap:wrap;gap:8px;min-width:0}
.file-name {flex:1;min-width:0;font-size:13px;color:var(--si-ink-1);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.file-name.empty {color:var(--si-ink-3)}
.package-meta {min-width:12em;flex:1}.package-meta span {color:var(--si-ink-3);font:var(--si-font-caption)}
.release-announcement {white-space:pre-line;overflow-wrap:anywhere}.preflight {margin:20px 0}details {margin:8px 0}summary {cursor:pointer;color:var(--si-brand)}
.handoff {padding-inline-start:1.5em}.handoff li {margin:8px 0}.package-meta code {overflow-wrap:anywhere}
.service-overview { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; }
.service-overview .muted { font: var(--si-font-meta); }
.service-inventory { display: grid; gap: 12px; container-type: inline-size; }
.service-group { border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); overflow: hidden; min-width: 0; }
.service-grid { display: grid; grid-template-columns: minmax(8em, 1fr) minmax(7em, .9fr) minmax(7em, 1.1fr) minmax(9em, 1.35fr); align-items: start; gap: 8px 12px; }
.service-columns { padding: 9px 12px; background: var(--si-card-2); color: var(--si-ink-2); font: var(--si-font-meta); }
.service-columns strong, .service-name { color: var(--si-ink-1); font: var(--si-font-label); }
.service-rows { margin: 0; padding: 0; list-style: none; }
.service-row { padding: 10px 12px; border-top: 1px solid var(--si-hair-faint); }
.service-field, .service-maint { display: grid; justify-items: start; gap: 3px; min-width: 0; overflow-wrap: anywhere; }
.service-field small, .service-maint small { color: var(--si-ink-3); font: var(--si-font-meta); }
.service-maint :deep(.el-button) { margin: 0; }
.service-models { margin: 8px 0 0; padding: 6px 8px; border-radius: var(--si-radius-control); background: var(--si-surface-2); }
.service-models > summary { font: var(--si-font-meta); }
.embedded-models .service-models { margin: 0; }
.compact-label, .ops .compact-group-title { display: none; }
@container (max-width: 620px) {
  .service-grid { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 6px 10px; }
  .service-columns { display: none; }
  .ops .compact-group-title { display: block; margin: 0; padding: 8px 12px; background: var(--si-card-2); }
  .service-name, .service-maint { grid-column: 1 / -1; }
  .compact-label { display: block; font: var(--si-font-meta); color: var(--si-ink-3); }
}
.ctrls {display:flex;align-items:center;flex-wrap:wrap;gap:6px}.receipt {padding:12px;margin-top:12px;background:var(--si-card-2);border:1px solid var(--si-hair);border-radius:var(--si-radius-md)}
.warn-text {color:var(--si-warn-ink)}.job-history h3 {display:inline-block;margin-right:12px}
.check-row p {margin:2px 0}.sr-only {position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
</style>
