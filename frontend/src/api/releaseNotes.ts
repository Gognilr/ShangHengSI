import { http } from './http'

export interface ReleaseChange { title: string; detail: string; surface: 'all' | 'windows' }
export interface ReleaseNote { version: string; title: string; announce: boolean; changes: ReleaseChange[] }
interface ReleaseNotes { user_id: string; server_version: string; items: ReleaseNote[]; pending_version: string | null }

export const releaseNotesApi = {
  list: () => http.get<ReleaseNotes>('/auth/release-notes', undefined, { silent401: true }),
  acknowledge: (version: string) => http.post<void>(`/auth/release-notes/${encodeURIComponent(version)}/ack`, undefined, { silent401: true }),
}
