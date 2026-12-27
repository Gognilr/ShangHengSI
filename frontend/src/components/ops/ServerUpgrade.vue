<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { platform } from '@/platform'
import { ApiError } from '@/api/http'
import { opsApi, type StagedRelease, type ReleasePreflight } from '@/api/ops'
import { useAuthStore } from '@/stores/auth'
import { formatDateTime } from '@/utils/time'
import ReleaseExecution from '@/components/ops/ReleaseExecution.vue'
import SettingSection from '@/components/SettingSection.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
const auth = useAuthStore()
const scope = computed(() => auth.can('sys.ops') ? auth.user?.id ?? '' : '')
let epoch=0
defineEmits<{ upgraded: [] }>()
const uuid=(s:unknown):s is string=>typeof s==='string' && /^[0-9a-f]{32}$/.test(s)
function bytes(v:number){ return new Intl.NumberFormat('zh-CN',{style:'unit',unit:'byte'}).format(v) }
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
watch(scope,()=>{++epoch;releaseReset()})
onBeforeUnmount(()=>{++epoch;releaseReset()})
</script>
<template>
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
            <label>离线发布包<input type="file" accept=".tar.gz,.tgz" aria-label="离线发布包" @change="pickRelease($event,false)"></label>
            <label v-if="!resumeId">配套签名文件<input type="file" accept=".sig" aria-label="配套签名文件" @change="pickRelease($event,true)"></label>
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
            <li>有权限的运维人员应独立核对 SSH 主机指纹、公钥信任与完整 SHA-256，确认快照、备份及停机窗口。记录本次任务和配置差异，不得覆盖现有运行目录。</li>
            <li>条件齐备后从本页提交同一份已签名包。SSH 用于独立核对、配置审阅与恢复，不直接运行解包脚本。</li>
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
</template>
<style scoped>
.rows{list-style:none;padding:0}.rows li,.ctrls{display:flex;gap:12px;align-items:center;flex-wrap:wrap}
.release-input,.check-row{display:grid;gap:8px;margin-block:8px}.check-row{display:flex}
.package-meta{display:grid;overflow-wrap:anywhere}.release-announcement{white-space:pre-line}
</style>
