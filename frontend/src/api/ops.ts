import { http } from './http'

export const CACHE_LABELS = {
  invoice_mem: '过期发票批次',
  temp_originals: '过期临时原件',
  temp_residue: '过期解析残留',
} as const
export type CacheCategory = keyof typeof CACHE_LABELS
export function knownCategory(key: string): key is CacheCategory {
  return Object.hasOwn(CACHE_LABELS, key)
}

// 客户端只收窄服务端的白名单；不能靠新增按钮或改接口参数放宽宿主能力。
export const SERVICE_LABELS = {
  app:'应用服务', worker:'后台任务', web:'网页服务', converter:'文档转换', transcriber:'语音转写', translator:'本地翻译', db:'数据库',
} as const
export type OpsTarget = keyof typeof SERVICE_LABELS
export type OpsAction = 'start' | 'stop' | 'restart'
export const ACTION_LABELS: Record<OpsAction, string> = {start:'启动', stop:'停止', restart:'重启'}
export function knownTarget(id: string): id is OpsTarget { return Object.hasOwn(SERVICE_LABELS,id) }
export function knownAction(value: string): value is OpsAction { return Object.hasOwn(ACTION_LABELS,value) }
export function localAllow(id: OpsTarget, action: OpsAction) {
  return id !== 'db' && (action === 'restart' || id === 'transcriber' || id === 'translator')
}
export interface OnlineSummary {
  online_users: number
  web_users: number
  windows_users: number
  total_active_users: number
}
export interface OpsStatus {
  version: string; observed_at: string; uptime_seconds: number | null
  process: { cpu_seconds: number | null; cpu_percent: number | null; rss_bytes: number | null }
  memory: { used_bytes: number | null; limit_bytes: number | null }
  disks: { key: string; free_bytes: number | null; total_bytes: number | null }[]
  queue: { queued: number | null; running: number | null }
  services: { id: string; state: string; evidence: string }[]
  host: { state: string; cpu_percent?:number|null; memory_used_bytes?:number|null; memory_total_bytes?:number|null; disk_free_bytes?:number|null; disk_total_bytes?:number|null }
  host_services?: HostService[]
  models_available: boolean
  models: { id:string; purpose:string; version:string; status:string; verification:string }[]
  diagnostics: { state:string; reason:string }
  online_summary?: OnlineSummary
}
export interface HostService { id: string; state: string; health: string | null; actions: string[] }
export interface LogSummary { target_id: string; sampled_lines: number; errors: number; warnings: number; other: number; truncated: boolean }
export interface ServicePreview { action: OpsAction; target_id: OpsTarget; job_id: string; expires_at: string; preview_token: string; disconnect_expected: boolean }
export interface ServiceJob { action: string; target_id: string; job_id: string; state: string; code: string | null }
export interface CacheRow { category: string; count: number; bytes: number; impact: string }
export interface PreviewRow extends CacheRow { preview_token: string }
export interface CacheSummary { categories: CacheRow[]; total_bytes: number }
export interface CachePreview { categories: PreviewRow[]; total_bytes: number }
export interface StagedRelease {
  id:string; sha256:string; expected_bytes:number; received_bytes:number; state:'uploading'|'staged'; expires_at:string
}
export interface StagingList {items:StagedRelease[];chunk_bytes:number;max_bytes:number}
export interface ReleaseCheck {id:string;state:'pass'|'manual'|'blocked';code:string}
export interface ReleasePreflight {package_id:string;version:string;base_version:string|null;installed_version?:string|null;announcement?:string|null;sha256:string;state:'manual_review'|'blocked';remote_execution:false;checks:ReleaseCheck[];checked_at:string}
export interface UpdateAssertions {snapshot_confirmed:true;window_confirmed:true;backup_confirmed:true;recovery_confirmed:true}
export interface UpdateIdentity {job_id:string;package_id:string;from_version:string;to_version:string;sha256:string}
export interface UpdatePreparation extends UpdateIdentity {expires_at:string;preview_token:string;caddy_review:boolean}
export interface UpdateJob extends UpdateIdentity { state:'unconfirmed'|'queued'|'running'|'manual_caddy'|'succeeded'|'failed'|'interrupted';code:string }
export interface StagedDesktopInstaller {
  filename: string
  version: string
  size: number
  sha256: string
  modified_at: string
  publishable: boolean
  reason: string | null
}
export interface StagedDesktopList {
  available: boolean
  signing_ready: boolean
  staging_ready: boolean
  current_version: string | null
  items: StagedDesktopInstaller[]
}
export interface StagedServerPackage {
  filename: string
  version: string
  base_version: string | null
  incremental: boolean
  size: number
  sha256: string
  modified_at: string
  upgradable: boolean
  reason: string | null
}
export interface ServerUpgradeJob {
  job_id: string
  filename: string
  from_version: string
  to_version: string
  sha256: string
  state: 'running' | 'succeeded' | 'failed' | 'interrupted'
  stage: string
  message: string
  started_at: string
  finished_at: string | null
}
export interface StagedServerList {
  available: boolean
  staging_ready: boolean
  runner_ready: boolean
  current_version: string | null
  items: StagedServerPackage[]
  active_job: ServerUpgradeJob | null
  recent_jobs: ServerUpgradeJob[]
}
const base = '/admin/ops'
const releases=base+'/updates/packages'
export const opsApi = {
  desktopRelease: () => http.get<{ available: boolean; version: string | null }>(base + '/windows-release'),
  stagedDesktopReleases: () => http.get<StagedDesktopList>(base + '/windows-release/staged'),
  publishStagedDesktopRelease: (body: { filename: string; sha256: string; notes: string; password: string }) =>
    http.post<{ version: string; filename: string; sha256: string }>(base + '/windows-release/publish-staged', body, { silent401: true }),
  authorizeDesktopRelease: (body: { version: string; size: number; sha256: string; notes: string; password: string }) =>
    http.post<{ ticket: string }>(base + '/windows-release/authorize', body, { silent401: true }),
  stagedServerReleases: () => http.get<StagedServerList>(base + '/server-release/staged'),
  startServerUpgrade: (body: { filename: string; sha256: string; password: string }) =>
    http.post<ServerUpgradeJob>(base + '/server-release/upgrade', body, { silent401: true }),
  serverUpgradeJob: (jobId: string) =>
    http.get<ServerUpgradeJob>(base + '/server-release/jobs/' + encodeURIComponent(jobId)),
  updateCapability:()=>http.get<{available:boolean}>(base+'/updates/capability'),
  updateJobs:()=>http.get<{items:UpdateJob[]}>(base+'/updates/jobs'),
  updateJob:(id:string)=>http.get<UpdateJob>(base+'/updates/jobs/'+encodeURIComponent(id)),
  prepareUpdate:(id:string,checks:UpdateAssertions)=>http.post<UpdatePreparation>(releases+'/'+encodeURIComponent(id)+'/prepare',checks),
  executeUpdate:(p:UpdatePreparation,version:string)=>http.post<UpdateJob>(releases+'/'+encodeURIComponent(p.package_id)+'/execute',{preview_token:p.preview_token,confirm:true,version}),
  prepareContinuation:(id:string,checks:UpdateAssertions)=>http.post<UpdatePreparation>(base+'/updates/jobs/'+encodeURIComponent(id)+'/resume/prepare',{...checks,caddy_reviewed:true}),
  continueUpdate:(p:UpdatePreparation,version:string)=>http.post<UpdateJob>(base+'/updates/jobs/'+encodeURIComponent(p.job_id)+'/resume',{preview_token:p.preview_token,confirm:true,version}),
  packages:()=>http.get<StagingList>(releases),
  stage:(signature:string)=>http.post<StagedRelease>(releases,{signature}),
  append:(id:string,chunk:Blob,offset:number,signal:AbortSignal)=>http.putChunk<StagedRelease>(releases+'/'+encodeURIComponent(id)+'/content',chunk,offset,signal),
  discardPackage:(id:string)=>http.deleteConfirmed<void>(releases+'/'+encodeURIComponent(id)),
  preflight:(id:string)=>http.post<ReleasePreflight>(releases+'/'+encodeURIComponent(id)+'/preflight'),
  logs: (id: OpsTarget) => http.get<LogSummary>(base + '/logs/' + id),
  jobs: () => http.get<{items:ServiceJob[]}>(base + '/jobs'),
  job: (id:string) => http.get<ServiceJob>(base + '/jobs/' + encodeURIComponent(id)),
  servicePreview: (target_id:OpsTarget,action:OpsAction) => http.post<ServicePreview>(base + '/services/preview',{target_id,action}),
  serviceExecute: (p:ServicePreview) => http.post<ServiceJob>(base + '/services/execute',{
    action:p.action,target_id:p.target_id,confirm:true,preview_token:p.preview_token,
  }),
  status: () => http.get<OpsStatus>(base + '/status'),
  preview: () => http.get<CachePreview>(base + '/cache/preview'),
  cleanup: (categories: CacheCategory[], preview_tokens: Partial<Record<CacheCategory, string>>) =>
    http.post<CacheSummary>(base + '/cache/cleanup', {confirm:true, categories, preview_tokens}),
}
