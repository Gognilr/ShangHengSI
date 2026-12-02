import type { InvoiceRow } from '@/api/invoice'
import type { InvoiceFace } from './faces'

export const faceKey = (face: InvoiceFace) => `${face.sourceId}/${face.page}`

export function rowCandidates(row: InvoiceRow, faces: readonly InvoiceFace[]) {
  const bySource = new Map<string, InvoiceFace[]>()
  for (const face of faces) {
    if (!row.sources?.some(ref => ref.source_id === face.sourceId && (ref.page === null || ref.page === face.page))) continue
    const group = bySource.get(face.sourceId) ?? []
    group.push(face)
    bySource.set(face.sourceId, group)
  }
  return [...bySource.values()]
}

export function defaultCandidate(candidates: InvoiceFace[][]) {
  return candidates.find(group => group[0]?.kind === 'pdf') ?? candidates[0]
}
