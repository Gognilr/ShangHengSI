<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { opsApi, type ReleasePreflight, type LogSummary, type UpdateAssertions, type UpdateJob, type UpdatePreparation } from '@/api/ops'
import { ApiError } from '@/api/http'
import { formatDateTime } from '@/utils/time'
import SiNotice from '@/components/ui/SiNotice.vue'

const props=defineProps<{owner:string;open:boolean;report:ReleasePreflight|null;eligible:boolean;attested:boolean}>()
const shown=ref(false), available=ref(false), known=ref(false), history=ref<UpdateJob[]>([])
const tracked=ref(''), receipt=ref<UpdateJob|null>(null), fresh=ref(false), noReceipt=ref(false)
const progress=ref(''), error=ref(''), processing=ref(false), consent=ref<string[]>([])
const serviceLogs=ref<{label:string;summary:LogSummary|null}[]>([]), readingLogs=ref(false)
let logSeq=0
const preview=ref<UpdatePreparation|null>(null), continuation=ref(false), entered=ref('')
const labels:Record<UpdateJob['state'],string>={
  queued:'宿主已接收，等待执行',running:'宿主正在执行',manual_caddy:'已暂停：Caddy 配置须人工核对',
  succeeded:'升级、版本回读与健康检查通过',failed:'升级失败',interrupted:'升级中断',unconfirmed:'尚未取得宿主的明确结果',
}
const codes:Record<string,string>={
  PENDING_CONFIRMATION:'等待原任务回执。',QUEUED:'任务已入队。',RUNNING:'执行中，不以网页连接状态判断成败。',
  MANUAL_CADDY:'已暂停，不能仅凭网页勾选跳过配置复核。',OK:'宿主确认脚本结束、实际版本与健康检查通过，不替代业务验收。',
  FAILED:'未能完成，按手册检查服务与恢复路径。',BUSY:'其他维护或在途任务尚未收尾。',
  INTERRUPTED:'任务未正常结束，先核对当前部署。',EVIDENCE_CHANGED:'预检依据已变化，禁止使用旧确认。',UNAVAILABLE:'尚未取得可信宿主证据。',
}
const rechecks=[
  ['snapshot','可回退的 PVE 快照仍可用'],['window','停机窗口仍获业务批准'],['backup','已重新核对备份、密钥与恢复记录'],
  ['recovery','已重新核对恢复手册与 SSH 路径'],['caddy','已通过 SSH 人工核对、处理并验证全部 Caddy .new 配置'],
] as const
const uid=(v:unknown):v is string=>typeof v==='string'&&/^[a-f0-9]{32}$/.test(v)
const sha=(v:unknown):v is string=>typeof v==='string'&&/^[a-f0-9]{64}$/.test(v)
const version=(v:unknown):v is string=>typeof v==='string'&&/^(?:0|[1-9]\d{0,7})(?:\.(?:0|[1-9]\d{0,7})){2}(?:-rc[1-9]\d{0,7})?$/.test(v)
function ident(v:UpdateJob|UpdatePreparation){return !!v&&uid(v.job_id)&&uid(v.package_id)&&sha(v.sha256)&&version(v.to_version)&&version(v.from_version)}
const stateCodes:Record<UpdateJob['state'],string[]>={
  unconfirmed:['PENDING_CONFIRMATION','UNAVAILABLE'],queued:['QUEUED'],running:['RUNNING'],manual_caddy:['MANUAL_CADDY'],
  succeeded:['OK'],failed:['FAILED','BUSY','EVIDENCE_CHANGED','UNAVAILABLE'],interrupted:['INTERRUPTED','EVIDENCE_CHANGED','UNAVAILABLE'],
}
const validJob=(j:UpdateJob)=>ident(j)&&Object.hasOwn(stateCodes,j.state)&&stateCodes[j.state].includes(j.code)
const final=(j:UpdateJob)=>['failed','interrupted','succeeded'].includes(j.state)
const active=computed(()=>history.value.some(j=>!final(j)) || Boolean(tracked.value && (!fresh.value||!receipt.value||!final(receipt.value))))
const canStart=computed(()=>shown.value&&known.value&&available.value&&props.report&&props.eligible&&props.attested&&!active.value&&!processing.value)
const canResume=computed(()=>known.value&&available.value&&fresh.value&&receipt.value?.state==='manual_caddy'&&consent.value.length===rechecks.length&&!processing.value)
const confirmations=():UpdateAssertions=>({snapshot_confirmed:true,window_confirmed:true,backup_confirmed:true,recovery_confirmed:true})
const key='si.ops.release-job.'+props.owner // sessionStorage is origin-specific, only ID survives a reload.
let attempted='', alive=true, seq=0, readSeq=0, listSeq=0, round=0
let timer:ReturnType<typeof setTimeout>|undefined, expiry:ReturnType<typeof setTimeout>|undefined
function clearPlan(){clearTimeout(expiry);preview.value=null;entered.value='';continuation.value=false}
function close(v:boolean){if(!v&&!processing.value)clearPlan()}
function save(id:string){tracked.value=id;try{sessionStorage.setItem(key,id)}catch{/* Server history remains authoritative. */}}
function record(j:UpdateJob){history.value=[j,...history.value.filter(k=>k.job_id!==j.job_id)]}
function poll(){clearTimeout(timer);if(!alive||!tracked.value||round>=12||document.hidden||receipt.value&&(final(receipt.value)||receipt.value.state==='manual_caddy'))return
  timer=setTimeout(()=>{++round;void read(tracked.value)},Math.min(2000+round*2000,15000))}
async function read(id:string){
  if(!uid(id)||!alive)return
  noReceipt.value=false
  if(tracked.value!==id){++logSeq;readingLogs.value=false;serviceLogs.value=[];clearPlan();consent.value=[];receipt.value=null;round=0}
  const n=++readSeq;save(id);fresh.value=false;shown.value=true
  try{const j=await opsApi.updateJob(id);if(!alive||n!==readSeq)return
    if(!validJob(j)||j.job_id!==id)throw Error('invalid receipt')
    if(receipt.value?.state!==j.state)consent.value=[]
    receipt.value=j;fresh.value=true;record(j);progress.value=''
  }catch(e){if(!alive||n!==readSeq)return;noReceipt.value=e instanceof ApiError&&e.status===404;progress.value='未取得原任务的最新回执。不要重试执行；恢复连接后只查询原任务。'}
  poll()
}
async function list(){
  if(!alive||processing.value)return
  const n=++listSeq;shown.value=true;known.value=false;available.value=false;clearPlan()
  try{
    const [gate,recent]=await Promise.all([opsApi.updateCapability(),opsApi.updateJobs()])
    if(!alive||n!==listSeq)return
    if(typeof gate.available!=='boolean'||!Array.isArray(recent.items)||!recent.items.every(validJob))throw Error('unknown')
    available.value=gate.available;history.value=recent.items;known.value=true;error.value=''
    const pending=recent.items.find(j=>!final(j))
    if(!tracked.value&&pending)save(pending.job_id)
  }catch{if(alive&&n===listSeq)error.value='未取得受控执行能力或任务记录；不能发起升级。'}
  if(alive&&n===listSeq&&tracked.value)await read(tracked.value)
}
function problem(e:unknown){
  if(e instanceof ApiError&&e.status===403)return '权限不足，未获得执行许可。'
  if(e instanceof ApiError&&e.status===409)return '宿主繁忙、快照令牌已失效，或部署/Caddy 证据已变化。核对记录后重新准备，不会自动重试。'
  return '未获得可信回执。请核对原任务及主机状态，不要重复提交。'
}
async function prepare(resume:boolean){
  if(resume?!canResume.value:!canStart.value)return
  const source=resume?receipt.value!:props.report!, expectedId=source.package_id, expectedSha=source.sha256
  const n=++seq;processing.value=true;error.value='';clearPlan()
  try{
    const p=resume?await opsApi.prepareContinuation(receipt.value!.job_id,confirmations()):await opsApi.prepareUpdate(expectedId,confirmations())
    if(!alive||n!==seq)return
    const ttl=Date.parse(p.expires_at)-Date.now()
    if(!ident(p)||(!resume && p.from_version!==props.report?.installed_version)||p.package_id!==expectedId||p.sha256!==expectedSha||typeof p.preview_token!=='string'||!p.preview_token||typeof p.caddy_review!=='boolean'||!Number.isFinite(ttl)||ttl<=0
      ||(resume?(p.job_id!==receipt.value?.job_id||p.to_version!==receipt.value?.to_version||!fresh.value||receipt.value?.state!=='manual_caddy'||consent.value.length!==rechecks.length)
          :(p.to_version!==props.report?.version||props.report?.sha256!==expectedSha||!props.attested||!props.eligible)))throw Error('changed')
    preview.value=p;continuation.value=resume
    expiry=setTimeout(()=>{clearPlan();error.value='二次确认已到期。重新核对并准备后才能提交。'},Math.min(ttl,2147483647))
  }catch(e){if(alive&&n===seq)error.value=problem(e)}finally{if(alive&&n===seq)processing.value=false}
}
async function submit(){
  const p=preview.value,resume=continuation.value,typed=entered.value
  if(!p||typed!==p.to_version||processing.value||Date.parse(p.expires_at)<=Date.now()||!(resume?canResume.value:canStart.value))return
  ++readSeq;++listSeq;clearTimeout(timer);++seq;processing.value=true;clearPlan();consent.value=[];error.value='';progress.value=''
  // Persist before transmitting. Even a lost HTTP response must resolve by querying the same job, never replaying.
  ++logSeq;readingLogs.value=false;serviceLogs.value=[];save(p.job_id);fresh.value=false;receipt.value=null;round=0
  try{
    const j=resume?await opsApi.continueUpdate(p,typed):await opsApi.executeUpdate(p,typed)
    if(!alive)return
    if(!validJob(j)||j.job_id!==p.job_id||j.package_id!==p.package_id||j.to_version!==p.to_version||j.sha256!==p.sha256)throw Error('invalid receipt')
    receipt.value=j;record(j)
  }catch(e){if(alive)error.value=problem(e)}
  finally{if(alive){processing.value=false;await read(p.job_id)}}
}
async function leaveMissing(){
  if(!noReceipt.value||processing.value)return
  clearTimeout(timer);++readSeq;clearPlan();tracked.value='';receipt.value=null;fresh.value=false;noReceipt.value=false
  try{sessionStorage.removeItem(key)}catch{/* Read-only history still available. */}
  progress.value='';await list()
}
async function getServiceLogs(){
  if(!tracked.value||!fresh.value||readingLogs.value)return
  const n=++logSeq;readingLogs.value=true
  const lines=await Promise.all((['app','web'] as const).map(async id=>{
    const label=id==='app'?'应用服务':'网页服务'
    try{const l=await opsApi.logs(id)
      if(l.target_id!==id||![l.sampled_lines,l.errors,l.warnings,l.other].every(v=>Number.isSafeInteger(v)&&v>=0)||l.errors+l.warnings+l.other!==l.sampled_lines)throw Error('shape')
      return {label,summary:l}
    }catch{return {label,summary:null}}
  }))
  if(alive&&n===logSeq){serviceLogs.value=lines;readingLogs.value=false}
}
function reconnect(){if(tracked.value&&!processing.value){round=0;void read(tracked.value)}}
function visible(){if(!document.hidden)reconnect()}
watch(()=>[props.report,props.eligible,props.attested],()=>{attempted='';if(!continuation.value)clearPlan()})
watch(()=>props.open,open=>{if(open&&!processing.value)void list()})
// 只自动签发短期预览令牌；没有逐项同意不准备，不替人填版本，不自动提交。
watch(canStart,ready=>{
  const r=props.report
  if(!ready||!r?.installed_version||preview.value||attempted===r.package_id)return
  attempted=r.package_id;void prepare(false)
},{flush:'post'})
onMounted(()=>{window.addEventListener('online',reconnect);document.addEventListener('visibilitychange',visible)
  try{const id=sessionStorage.getItem(key);if(uid(id)){save(id);void list()}}catch{/* Nothing tracked in this session. */}})
onBeforeUnmount(()=>{alive=false;++seq;++readSeq;++listSeq;clearTimeout(timer);clearPlan();window.removeEventListener('online',reconnect);document.removeEventListener('visibilitychange',visible)})
</script>

<template>
  <section v-if="open||shown" class="release-execution" aria-label="服务器受控升级">
    <el-button v-if="open||shown" :disabled="processing" @click="list">{{ shown?'刷新升级能力与记录':'查看受控升级与任务' }}</el-button>
    <template v-if="shown">
      <p v-if="known&&!available">此实例未启用受控升级；仍可预检或按手册经 SSH 人工处理。</p>
      <p v-if="known&&available&&!active">逐项核对现场条件后，系统会准备确认页。输入目标版本并确认前不会部署。</p>
      <p v-if="processing&&!tracked" role="status">正在核对宿主与本次授权依据…</p>
      <el-button v-if="known&&available&&report?.installed_version&&eligible&&attested&&!active&&!preview&&!processing" @click="prepare(false)">重新准备确认</el-button>
      <SiNotice v-if="error" type="warning" :closable="false" :title="error" />
      <div v-if="tracked" role="status" class="release-receipt">
        <h3>升级任务回执</h3>
        <p v-if="receipt">{{ receipt.from_version }} → {{ receipt.to_version }} · {{ fresh?'最新回执':'上次回执（尚未刷新）' }}：{{ labels[receipt.state] }}。{{ codes[receipt.code] }}</p>
        <p v-else>尚无可核实的执行结果。</p>
        <p v-if="progress">{{progress}}</p>
        <p>原任务 {{ tracked }} · 断线重连仅查询，不会重新提交升级或继续命令。</p>
        <el-button size="small" :disabled="processing" @click="reconnect">查询升级任务</el-button>
        <template v-if="noReceipt"><p>服务器未找到此编号；不能据此断言此前的提交未执行。请先独立核对宿主与维护记录。</p>
          <el-button link :disabled="processing" @click="leaveMissing">已核对，结束本页跟踪</el-button></template>
      </div>
      <div v-if="fresh&&receipt?.state==='manual_caddy'" class="review">
        <h3>人工核对 Caddy 配置后，继续原任务</h3>
        <p>通过独立 SSH 检查 <code>Caddyfile.new</code> 与 <code>caddy/*.new</code>；按手册决定保留或合并，验证生效配置，处理所有待核对文件。网页不接收配置原文，也不能替你勾销宿主的阻塞。</p>
        <fieldset><legend>继续前需重新逐项确认</legend>
          <label v-for="[k,label] in rechecks" :key="k"><input type="checkbox" v-model="consent" :value="k">{{label}}</label>
        </fieldset>
        <el-button v-if="known&&available" :disabled="!canResume" @click="prepare(true)">准备继续原任务</el-button>
      </div>
      <div v-if="fresh&&receipt" class="evidence">
        <el-button size="small" :loading="readingLogs" @click="getServiceLogs">查看当前服务日志摘要</el-button>
        <template v-if="serviceLogs.length"><p>当前服务近期采样，不是本任务的完整日志。只展示计数，不显示原文。</p>
          <ul><li v-for="entry in serviceLogs" :key="entry.label">{{entry.label}}：
            <template v-if="entry.summary">采样 {{entry.summary.sampled_lines}} 行，错误 {{entry.summary.errors}}，警告 {{entry.summary.warnings}}，其他 {{entry.summary.other}}。</template>
            <template v-else>未取得可信摘要。</template></li></ul>
        </template>
      </div>
      <p v-if="fresh&&receipt&&['failed','interrupted','unconfirmed'].includes(receipt.state)">先核实实际版本、服务与数据库健康。保留审计记录，按《运维说明》决定人工恢复；页面不会回滚、覆盖数据库或重试。</p>
      <details v-if="history.length"><summary>最近升级任务（{{history.length}}）</summary>
        <ul><li v-for="j in history" :key="j.job_id">{{j.from_version}} → {{j.to_version}} · {{labels[j.state]}} <el-button link :disabled="processing" @click="read(j.job_id)">查看任务 {{j.job_id.slice(0,8)}}</el-button></li></ul>
      </details>
    </template>
    <el-dialog :model-value="!!preview" :title="continuation?'确认继续原升级任务':'确认受控服务器升级'" width="min(520px,94vw)"
      :close-on-click-modal="false" :destroy-on-close="true" @update:model-value="close">
      <template v-if="preview">
        <p>当前版本 <b>{{preview.from_version}}</b> → 目标版本 <b>{{preview.to_version}}</b>。宿主将重新检查前置条件，在维护锁内执行；网页或桌面端可能短暂断线。</p>
        <p v-if="preview.caddy_review">配置有差异，将暂停交由人工通过 SSH 核对。没有自动覆盖或回滚。</p>
        <p>包 SHA-256：<code>{{preview.sha256}}</code><br>二次确认截至 {{formatDateTime(preview.expires_at)}}（北京时间）。</p>
        <label class="version">输入目标版本号以确认<el-input v-model="entered" aria-label="目标版本号" autocomplete="off" :maxlength="44"/></label>
      </template>
      <template #footer><el-button @click="clearPlan">取消</el-button><el-button type="primary" :disabled="processing||!preview||entered!==preview.to_version" @click="submit">{{continuation?'确认继续原任务':'确认提交升级'}}</el-button></template>
    </el-dialog>
  </section>
</template>
<style scoped>
.release-execution {margin-block:16px;display:grid;justify-items:start;gap:10px;color:var(--si-ink-1)}
.release-execution p,.release-execution h3 {margin:0}.release-receipt,.review {display:grid;gap:8px}
fieldset {border:1px solid var(--si-hair);border-radius:var(--si-radius-md);padding:10px}
fieldset label,.version {display:flex;gap:8px}.version {flex-direction:column}code {overflow-wrap:anywhere}
</style>
