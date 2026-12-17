import { saveBlob } from '@/utils/save'
import { http } from './http'

export interface RevisionMark {
  start: number
  end: number
  kind: string
  raw: string
}

export interface RevisionPreviewItem {
  finding_id: string
  seq: number
  title: string
  severity: string
  category: string
  handling_status: string
  location: string | null
  loc: string | null
  applicable: boolean
  reason_code: string | null
  reason_text: string | null
  warnings: string[]
  quote: string | null
  context_before: string
  context_after: string
  replacement: string | null
  text_source: 'discussed' | 'suggested' | 'override' | 'none'
  has_marks: boolean
  marks: RevisionMark[]
  editable_for_marks: boolean
  conflict_with: string[]
  preview_token: string
  default_selected: boolean
}

export interface RevisionConflict {
  loc: string | null
  finding_ids: string[]
  reason: string
}

export interface RevisionPreviewResponse {
  run_id: string
  run_no: number
  file_seq: number
  file_name: string
  file_sha256: string
  output_filename: string
  items: RevisionPreviewItem[]
  conflicts: RevisionConflict[]
  applicable_count: number
  skipped_count: number
}

export interface RevisionGenerateItem {
  finding_id: string
  preview_token?: string
  text?: string | null
}

async function download(path: string) {
  const { blob, filename } = await http.getDownload(path)
  return saveBlob(blob, filename)
}

function revisionCount(headers: Headers, name: string) {
  const raw = headers.get(name)
  if (raw === null || !/^\d+$/.test(raw) || !Number.isSafeInteger(Number(raw))) throw new Error('未能确认工作稿写入数，已停止保存。')
  return Number(raw)
}

function countHeader(headers: Headers, name: string): number {
  const value = Number(headers.get(name))
  return Number.isFinite(value) ? value : 0
}

export const reportApi = {
  run: (runId: string) => download(`/runs/${runId}/report`),
  issueList: (runId: string) => download(`/runs/${runId}/issue-list`),
  local: (taskId: string) => download(`/tasks/${taskId}/report`),
  /** 标书初审问题清单（V35-E-01）：full 全部，clues 只含串标线索 */
  bid: (projectId: string, scope: 'full' | 'clues' | 'pricing_xlsx' | 'clarify_docx' = 'full') => download(`/bid/${projectId}/report?scope=${scope}`),
  async annotated(runId: string, fileSeq: number, includeChanges = true) {
    const { blob, filename, headers } = await http.getDownload(`/runs/${runId}/annotated?file_seq=${fileSeq}${includeChanges ? '' : '&include_changes=false'}`)
    const saveResult = await saveBlob(blob, filename)
    return {
      saveResult,
      total: countHeader(headers, 'X-SI-Total'),
      unanchored: countHeader(headers, 'X-SI-Unanchored'),
    }
  },
  /** V39-D-01：服务端预检合同修订条目（不修改原件，返回精确定位上下文、冲突与不可应用原因）。 */
  previewRevisions(runId: string, payload: { file_seq: number; finding_ids?: string[]; overrides?: Record<string, string> }) {
    return http.post<RevisionPreviewResponse>(`/runs/${runId}/revisions/preview`, payload)
  },
  /** V39-D-01：服务端内存生成标准 DOCX 原生修订版，仅返回二进制与计数，由调用方区分“已生成”与“已保存”。 */
  async generateRevisions(runId: string, payload: { file_seq: number; file_sha256: string; draft_mode?: 'clean' | 'tracked'; skip_blocked_adoptions?: boolean; items: RevisionGenerateItem[] }) {
    const { blob, filename, headers } = await http.postDownload(`/runs/${runId}/revisions/generate`, payload)
    return {
      blob,
      filename,
      applied: revisionCount(headers, 'X-SI-Applied'),
      skipped: revisionCount(headers, 'X-SI-Skipped'),
    }
  },
}
