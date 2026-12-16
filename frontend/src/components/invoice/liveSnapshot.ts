import type { InvoiceRow } from '@/api/invoice'
import type { InvoiceFace } from './print/faces'

export function invoiceCents(raw: string | null | undefined): bigint | null {
  const amount = raw?.trim().match(/^([+-]?)(\d+)(?:\.(\d{1,2}))?$/)
  if (!amount) return null
  const cents = BigInt(amount[2]!) * 100n + BigInt((amount[3] ?? '').padEnd(2, '0'))
  return amount[1] === '-' ? -cents : cents
}
export function centsAmount(cents: bigint): string {
  const abs = cents < 0n ? -cents : cents
  return `${cents < 0n ? '-' : ''}${abs / 100n}.${String(abs % 100n).padStart(2, '0')}`
}
export function summarizeInvoiceRows(rows: readonly InvoiceRow[]) {
  let amountCount = 0, hinted = 0, cents = 0n
  for (const row of rows) {
    if (row.hints.length) hinted++
    const amount = invoiceCents(row.total)
    if (amount !== null) { cents += amount; amountCount++ }
  }
  return { count: rows.length, amountCount, total: amountCount ? centsAmount(cents) : null, hinted }
}

export function rowMatchesFace(row: InvoiceRow, face: InvoiceFace): boolean {
  return !!row.sources?.some(ref => ref.source_id === face.sourceId && (ref.page === null || ref.page === face.page))
}

/** 同一批次用服务器序号；追加批改编号时，凭已有票号或交叠来源保持移除意图。 */
export interface InvoiceRemoval { batch: string; row: InvoiceRow }
export function matchesRemoval(batch: string, row: InvoiceRow, removal: InvoiceRemoval): boolean {
  if (batch === removal.batch) return row.seq === removal.row.seq
  if (row.number && removal.row.number === row.number) return true
  return !!row.sources?.some(ref => removal.row.sources?.some(old =>
    old.source_id === ref.source_id && (old.page === null || ref.page === null || old.page === ref.page)))
}
