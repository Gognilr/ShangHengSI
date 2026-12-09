import { ApiError, http } from '@/api/http'
import type { TaskFile } from '@/api/tasks'
import { platform } from '@/platform'
import type { OriginalAction, OriginalStatus } from '@/platform/contracts'
import { useAuthStore } from '@/stores/auth'

export type OriginalState = OriginalStatus | 'expired' | 'error'
export interface OriginalUpdate { ownerId: string; sessionId: string; fileId: string; state: OriginalState; restored?: boolean }
export const ORIGINAL_UPDATE = 'si:original-state'
export function signalOriginal(sessionId: string, fileId: string, state: OriginalState, restored = false) {
  window.dispatchEvent(new CustomEvent<OriginalUpdate>(ORIGINAL_UPDATE, {detail: {ownerId: useAuthStore().user?.id ?? '', sessionId, fileId, state, restored}}))
}
export async function nativeOriginal(sid: string, f: TaskFile, action: OriginalAction) {
  const owner = useAuthStore().user?.id
  if (!owner || !f.sha256 || f.storage_mode !== 'local') throw new Error('无法核对本机原件')
  return platform.originals.action(owner, sid, f.id, f.sha256, action)
}
export async function supplyOriginal(sid: string, fid: string, bytes: File, newDraft = false) {
  return http.postRaw<{file_id: string; sha256: string; storage_mode: 'local'}>(
    `/assistant/sessions/${encodeURIComponent(sid)}/files/${encodeURIComponent(fid)}/${newDraft ? 'new-local-draft' : 'reassociate'}`, bytes, newDraft)
}
// Only byte-consuming actions go through here. Node text, reports and metadata polling never touch the lease.
export async function withOriginal<T>(sid: string, f: TaskFile | undefined, operation: () => Promise<T>): Promise<T> {
  if (f?.storage_mode !== 'local') return operation()
  const owner = useAuthStore().user?.id
  const unavailable = (state: OriginalState): never => {
    if (useAuthStore().user?.id === owner) signalOriginal(sid, f.id, state)
    throw new ApiError(409, 'ORIGINAL_ACTION_REQUIRED', '请先在原文预览上方处理原件提示。历史报告不受影响。')
  }
  if (platform.isDesktop) {
    let state: OriginalState
    try { state = (await nativeOriginal(sid, f, 'status')).status } catch { state = 'error' }
    if (state !== 'ready') return unavailable(state)
  }
  if (!owner || useAuthStore().user?.id !== owner) return unavailable('error')
  try { return await operation() }
  catch (e) {
    if (!(e instanceof ApiError) || e.code !== 'TEMP_ORIGINAL_REQUIRED') throw e
    if (!platform.isDesktop) return unavailable('expired')
    let state: OriginalState
    try { state = (await nativeOriginal(sid, f, 'restore')).status } catch { state = 'error' }
    if (state !== 'ready' || useAuthStore().user?.id !== owner) return unavailable(state)
    signalOriginal(sid, f.id, 'ready')
    return operation() // restore was acknowledged; retry the original action just once.
  }
}
