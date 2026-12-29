import { http } from './http'

export interface Party {
  id: string
  code: string
  name: string
  role_label: string
  country: string | null
  org_type: string | null
  is_our_party: boolean
  /** 原文中出现的写法，长的在前（V35-F-04）：第一项作名称显示，其余为简称 */
  surfaces?: string[]
}

export interface PartyUpdate {
  id: string
  is_our_party: boolean
  country: string
  org_type: string
}

/** 不确定项（原“疑似遗漏”；text、before、after 是本人原文，只能按纯文本显示）。 */
export interface Suspect {
  id: number
  loc: string
  reason: string
  /** pending：默认替换，术语记忆命中时保留；vector 仅兼容旧任务保留标记；ignore：用户保留原文 */
  decision: string
  /** 默认类别（NAME / TERM / REFNO），V31-S */
  category: string | null
  /** 当前替换成的代号；保留时为 null */
  placeholder: string | null
  kept_by: 'user' | 'memory' | 'vector' | null
  text: string
  before: string
  after: string
  occurrences: number
}

/** 已替换的片段；char_start / char_end 按 Unicode 字符（码点）计，与后端一致。 */
export interface RedactionItemPos {
  loc: string
  char_start: number
  char_end: number
  category: string
  placeholder: string
  can_revoke: boolean
  /** 识别来源；uncertain 为不确定项的默认替换（V31Q-37） */
  detected_by: string
}

/** 本机判断为普通词、已自动保留原文的位置（V321-B-02 三档之一），不替换、不写对照表 */
export interface AutoKept { loc: string; char_start: number; char_end: number; reason: string; category: string; text: string; before: string; after: string }
export interface RedactionInfo {
  /** {类别代码: 替换次数} */
  summary: Record<string, number>
  suspects: Suspect[]
  items: RedactionItemPos[]
  auto_kept?: AutoKept[]
}

/** 划选补充脱敏的位置与类别 */
export interface ManualInput { loc: string; char_start: number; char_end: number; category: UserCategory }

/** 确认脱敏页的十类；追问界面仍只提供既有三类。 */
export type UserCategory = 'ORG' | 'PERSON' | 'IM' | 'ACCOUNT' | 'IDNO' | 'REFNO' | 'ADDR' | 'AMOUNT' | 'PROJECT' | 'CUSTOM'
/** 不确定项“替换”可用的类别：手动补充的十类加默认类别 NAME、TERM。 */
export type SuspectCategory = UserCategory | 'NAME' | 'TERM'

/** 手动补充、疑似遗漏决定的错误提示（按错误码，其余用接口返回的 message）。 */
export const REDACTION_ERROR_MESSAGES: Record<string, string> = {
  INVALID_AMOUNT: '金额须为可解析的数字，请重新选择',
  NOT_REVOCABLE: '该替换项不能撤销，请刷新后核对',
  TERM_IN_PROMPT: '所选文字在审核提示中也会出现，设为敏感信息后将无法发送，请只选择具体的名称或编号',
  TASK_STATE_CONFLICT: '任务状态已变化，请刷新后再试',
  SUSPECT_NOT_FOUND: '该条不确定项已不存在，请刷新后再试',
  INVALID_SELECTION: '所选位置不正确',
  ALREADY_REDACTED: '所选文字已被遮住，点它可以改类别或范围',
  NOT_FOUND_IN_TEXT: '原文中没有找到这个写法，请照原文输入',
  PARTY_NOT_FOUND: '签约方已变化，请刷新后再试',
  SELECTION_LENGTH: '请选择 2–100 个字符',
  NOT_KEEPABLE: '这一处不能直接发送，请替换为代号',
}

/** 出口复检会拦下的一处（V31-U5F-02）。before / text / after 是本人原文的本机预览，只在页面显示。 */
export interface Leak {
  loc: string
  char_start: number
  char_end: number
  category: string
  label: string
  replace_category: UserCategory | null
  keepable: boolean
  before: string
  text: string
  after: string
  /** 命中在系统生成的附加内容中：主体说明 / 报价汇总 / 正文（跨行上下文）/ 日期说明 */
  section?: string | null
}
export interface LeakList { items: Leak[]; other: number }

export interface OutboundBlockItem {
  loc: string | null
  anchor_loc?: string
  file_id?: string
  cell?: string | null
  page?: number | null
  section: string
  label: string
  category: string
  action: 'locate_and_replace' | 'edit_source'
  edit_source: string
  request?: number
  request_start: number
  request_end: number
  char_start?: number
  char_end?: number
  replace_category?: UserCategory | null
  keepable: boolean
  before?: string
  text?: string
  after?: string
}

export interface OutboundBlock {
  recorded_at: string
  material_version: number
  material_changed?: boolean
  stage: 'submission' | 'gateway'
  delivery: 'not_sent' | 'partially_sent'
  sent_calls: number
  message: string
  items: OutboundBlockItem[]
}

export interface ReviewCheckInput { use_template: boolean; model_id?: number; expected_material_version?: number }

export type AgentExportFormat = 'md' | 'txt'

export interface AgentExportOut {
  text: string
  filename: string
  chars: number
  blocked: boolean
  leak_count: number
  leaks: Leak[]
}

export interface RestoreExternalOut {
  text: string
  restored_count: number
  unresolved_codes: string[]
  date_shifted: boolean
}

export const redactionApi = {
  outboundBlock: (id: string) => http.get<OutboundBlock | null>(`/tasks/${id}/runs/outbound-block`),
  recheckReview: (id: string, body: ReviewCheckInput) =>
    http.post<{ passed: true }>(`/tasks/${id}/runs/outbound-block`, body),
  /** 撤销“已记住”的保留词（只删本人的记忆行，V321-E-07） */
  forgetKept: (taskId: string, hashes: string[]) => http.post<void>(`/tasks/${taskId}/redaction/forget-kept`, { hashes }),
  parties: (taskId: string) => http.get<{ items: Party[] }>(`/tasks/${taskId}/parties`),
  saveParties: (taskId: string, items: PartyUpdate[]) =>
    http.put<{ items: Party[] }>(`/tasks/${taskId}/parties`, { items }),
  redaction: (taskId: string) => http.get<RedactionInfo>(`/tasks/${taskId}/redaction`),
  /** ignore：保留原文；reset：改回默认替换；replace：按类别作为用户词条替换。 */
  decideSuspect: (taskId: string, suspectId: number, decision: 'replace' | 'ignore' | 'reset', category: SuspectCategory | null, remember = false) =>
    http.post<RedactionInfo>(`/tasks/${taskId}/redaction/suspects/${suspectId}`, { decision, category, ...(remember ? { remember: true } : {}) }),
  /** 每次最多 200 组，任一 id 不属于本任务时整批 404。 */
  batchSuspects: (taskId: string, ids: number[], decision: 'ignore' | 'reset') =>
    http.post<RedactionInfo>(`/tasks/${taskId}/redaction/suspects/batch`, { ids, decision }),
  manual: (taskId: string, body: ManualInput & { remember?: boolean; block_recorded_at?: string }) =>
    http.post<RedactionInfo>(`/tasks/${taskId}/redaction/manual`, body),
  revoke: (taskId: string, body: { loc: string; char_start: number; char_end: number }) =>
    http.post<RedactionInfo>(`/tasks/${taskId}/redaction/revoke`, body),
  /** 胶囊菜单：改类别、扩大或缩小范围（V35-F-04）；新位置与其他项重叠时并成一个新项 */
  adjust: (taskId: string, body: { loc: string; char_start: number; char_end: number; new_start: number; new_end: number; category?: UserCategory }) =>
    http.post<RedactionInfo>(`/tasks/${taskId}/redaction/adjust`, body),
  /** 签约方卡片：照原文写法加简称或改名称，登记为该方的变体（同一代号） */
  addAlias: (taskId: string, partyId: string, text: string) =>
    http.post<RedactionInfo>(`/tasks/${taskId}/parties/${partyId}/aliases`, { text }),
  removeAlias: (taskId: string, partyId: string, text: string) =>
    http.post<RedactionInfo>(`/tasks/${taskId}/parties/${partyId}/aliases/remove`, { text }),
  /** 删掉签约方：它的全部写法都不再遮住 */
  removeParty: (taskId: string, partyId: string) => http.delete<RedactionInfo>(`/tasks/${taskId}/parties/${partyId}`),
  /** 外发文本预览（代号版本），只能按纯文本显示。 */
  outbound: (taskId: string) => http.get<{ text: string; note: string | null; material_version: number }>(`/tasks/${taskId}/redaction/outbound`),
  leaks: (taskId: string) => http.get<LeakList>(`/tasks/${taskId}/redaction/leaks`),
  /** 确认这一处可以发送（只限电话、人名等重扫命中；已替换内容与金额不可豁免）。 */
  keepLeak: (taskId: string, body: { loc: string; char_start: number; char_end: number; block_recorded_at?: string }) =>
    http.post<LeakList>(`/tasks/${taskId}/redaction/leaks/keep`, body),
  /** 导出脱敏稿（供外部智能体使用）；出口复检有未处理项时返回 blocked=true。 */
  exportForAgent: (
    taskId: string,
    body: { format: AgentExportFormat; include_locs: boolean; include_header: boolean; action: 'preview' | 'copy' | 'download' },
  ) => http.post<AgentExportOut>(`/tasks/${taskId}/redaction/export`, body),
  /** 用本任务对照表在本机还原外部智能体返回的带代号文本。 */
  restoreExternal: (taskId: string, text: string) =>
    http.post<RestoreExternalOut>(`/tasks/${taskId}/redaction/restore`, { text }),
}
