import { computed, shallowReactive } from 'vue'
import { ApiError } from '@/api/http'
import { reportApi, type RevisionPreviewResponse, type RevisionPreviewItem } from '@/api/report'
import type { Finding, RunDetail } from '@/api/runs'
import type { TaskFile } from '@/api/tasks'
import { useAuthStore } from '@/stores/auth'
import { withOriginal } from '@/utils/originals'
import { saveBlob, type SaveResult } from '@/utils/save'
import type { OriginalSaveTarget } from '@/platform/contracts'

type Format = 'clean' | 'tracked'
interface Check {
  scope: string
  key: string
  manual: boolean
  blocked: string[]
  writable: number
}
interface RecordState {
  check?: Check
  cleanSaved?: string
  receipt?: { check: Check; mode: Format; result: SaveResult }
}

export function conflictWithChosen(item: RevisionPreviewItem, chosen: RevisionPreviewItem[]) {
  return item.conflict_with.some(id => chosen.some(other => other.finding_id === id))
}

export function receiptText({ check, mode, result }: NonNullable<RecordState['receipt']>) {
  const format = (check.manual ? '人工调整' : '') + (mode === 'clean' ? '清稿' : '留痕版')
  const skipped = check.blocked.length ? `，另有 ${check.blocked.length} 处未写入` : ''
  const delivery = result === 'downloaded' ? '已发起下载，请在下载记录中确认。'
    : result === 'saved' ? '已保存到本机，送审原件未变。' : '已取消本机保存。'
  return `公司服务器已生成${format}，写入 ${check.writable} 处${skipped}。${delivery}`
}

function changed(): never {
  throw new ApiError(409, 'DRAFT_CHANGED', '采纳条目或原稿已变化，请重新读取意见再核对。')
}

// 两个入口只在本页共享指纹、预检令牌和计数。父页以新对象替换改过的意见，
// 用弱引用编号分辨同数改文，不为保存状态复制、持久化或记录原文。
export function useRevisionReceipt(session: () => string, round: () => RunDetail | null,
  files: () => TaskFile[], target: (f: Finding) => number | undefined) {
  const auth = useAuthStore()
  const versions = new WeakMap<Finding, number>()
  const states = shallowReactive(new Map<string, RecordState>())
  let serial = 0
  const groups = computed(() => {
    const run = round(), ownerId = auth.user?.id, sessionId = session()
    if (!run || !ownerId || !auth.can('use.export') || !sessionId) return []
    return files().map(file => {
      const adopted = run.findings.filter(f => f.handling_status === 'adopted' && f.carry !== 'resolved' && target(f) === file.seq)
      const scope = JSON.stringify([ownerId, sessionId, run.id, file.id, file.seq, file.sha256, adopted.map(f => {
        if (!versions.has(f)) versions.set(f, ++serial)
        return [f.id, versions.get(f)]
      })])
      const state = states.get(file.id)
      const check = state?.check?.scope === scope ? state.check : undefined
      const receipt = state?.receipt?.check.scope === scope ? state.receipt : undefined
      const dirty = !check || state?.cleanSaved !== check.key
      return { file, scope, sessionId, ownerId, runId: run.id, adopted, check, receipt, dirty }
    })
  })
  type Group = (typeof groups.value)[number]
  function current(scope: string) {
    return groups.value.find(group => group.scope === scope)
  }
  function inspect(group: Group, preview: RevisionPreviewResponse, edits: Record<string, string> = {}): Check {
    const { file, scope, adopted } = group
    if (!current(scope) || preview.run_id !== group.runId || preview.file_seq !== file.seq ||
        !/^[a-f0-9]{64}$/i.test(preview.file_sha256) ||
        (file.sha256 && file.sha256.toLowerCase() !== preview.file_sha256.toLowerCase())) changed()
    const chosen = preview.items.filter(item => item.handling_status === 'adopted')
    const byId = new Map(chosen.map(item => [item.finding_id, item]))
    if (byId.size !== chosen.length || chosen.length !== adopted.length) changed()
    for (const f of adopted) {
      const item = byId.get(f.id)
      if (!item || !/^[a-f0-9]{64}$/i.test(item.preview_token)) changed()
      if (edits[f.id] !== undefined) {
        if (item.text_source !== 'override') changed()
      } else if (item.applicable) {
        // 被拒写的条文可能没有建议、保留了未还原位置等，不能因此拦住同稿的可写项。
        const discussed = f.use_discussed && f.discussed_text
        const expected = discussed || f.suggested_text || null
        if (item.replacement !== expected || item.text_source !== (discussed ? 'discussed' : expected ? 'suggested' : 'none')) changed()
      }
    }
    const blocked = chosen.filter(i => !i.applicable || conflictWithChosen(i, chosen)).map(i => i.finding_id)
    const manual = chosen.some(i => i.text_source === 'override')
    const key = JSON.stringify([scope, preview.file_sha256, chosen.map(i => i.preview_token), blocked])
    const check = { scope, key, manual, blocked, writable: chosen.length - blocked.length }
    const old = states.get(file.id)
    if (!manual && old?.check?.key !== key) states.set(file.id, { check })
    return check
  }
  async function generate(group: Group, preview: RevisionPreviewResponse, mode: Format, partial: boolean,
    edits: Record<string, string>, active: () => boolean, generated: () => void, beside?: OriginalSaveTarget) {
    const { file, scope, runId, sessionId } = group
    const check = inspect(group, preview, edits)
    if (!check.writable || (check.blocked.length && !(partial && mode === 'clean'))) changed()
    const items = preview.items.filter(i => i.handling_status === 'adopted').map(i => ({
      finding_id: i.finding_id, preview_token: i.preview_token, text: edits[i.finding_id] ?? null,
    }))
    const ensureCurrent = () => {
      const latest = current(scope)
      if (!active() || !latest || (!check.manual && latest.check?.key !== check.key)) changed()
    }
    const out = await withOriginal(sessionId, file, () => {
      ensureCurrent()
      return reportApi.generateRevisions(runId, { file_seq: file.seq, file_sha256: preview.file_sha256, draft_mode: mode,
        ...(partial ? { skip_blocked_adoptions: true } : {}), items })
    })
    ensureCurrent()
    if (out.applied !== check.writable || out.skipped !== check.blocked.length || !out.blob.size)
      throw new Error('公司服务器未完整生成工作稿，未保存。请重新核对。')
    generated()
    const result = await saveBlob(out.blob, out.filename, true, beside)
    ensureCurrent()
    const receipt = { check, mode, result }
    const saved = result === 'saved' && mode === 'clean' && !check.manual && !check.blocked.length
    states.set(file.id, { ...states.get(file.id), receipt, ...(saved ? { cleanSaved: check.key } : {}) })
    return receipt
  }
  function invalidate(scope: string) {
    const group = current(scope)
    if (group) states.delete(group.file.id)
  }
  return { groups, current, inspect, generate, invalidate }
}

export type RevisionBook = ReturnType<typeof useRevisionReceipt>
