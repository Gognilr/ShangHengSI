import type { BidFinding, BidManualAction } from '@/api/bid'

export interface OriginalSource {file?:string|null;file_id?:string|null;page?:number|null;loc?:string|null;renderable?:boolean;text?:string}
export interface ReviewRow {
  key: string
  finding?: BidFinding
  action?: BidManualAction
}

// 只有同一份文件、同一页且关联到关键事项的低置信待办才提升；不能由置信度推断原件内容。
export function manualQueue(findings: BidFinding[], actions: BidManualAction[]) {
  const main: ReviewRow[] = findings.filter(f => !f.dismissed && f.kind !== 'clue').map(f => ({ key: f.id, finding: f }))
  const scans: ReviewRow[] = []
  const criticalPages = new Set(main.flatMap(r => (r.finding!.places ?? []).filter(p => p.page).map(p => JSON.stringify([p.file_id, p.page]))))
  for (const a of actions) if (a.type !== 'low_scan_confidence' && a.file_id && a.page) criticalPages.add(JSON.stringify([a.file_id, a.page]))
  const known = new Set(findings.filter(f => f.kind !== "clue").map(r => r.id))
  for (const a of actions) {
    // 一条响应缺口可能既是 finding 又列在人工待办，两者有确切主键时只显示一次。
    if (a.type === 'clause' && a.requirement_id && a.bidder_id && known.has(`cell:${a.requirement_id}:${a.bidder_id}`)) continue
    if (a.review_state === "dismissed") continue
    const key = a.key || JSON.stringify([a.type,a.file_id,a.page,a.image,a.loc,a.bidder_id,a.requirement_id,a.text,a.reason])
    if (known.has(key)) continue
    known.add(key)
    const group = a.type === 'low_scan_confidence' && !criticalPages.has(JSON.stringify([a.file_id, a.page])) ? scans : main
    group.push({key, action:a})
  }
  return { main, scans }
}

export type PairGroup = { key: string; ids: string[]; rank: number; rows: ReviewRow[] }
const priority = { priority: 0, review: 1, reference: 2 }
// 只收服务端已归属到两家的事实，不根据某个第三家构造间接关系。
export function pairQueue(findings: BidFinding[]) {
  const grouped = new Map<string, PairGroup>(), references: ReviewRow[] = []
  for (const f of findings.filter(f => !f.dismissed && f.kind === 'clue')) {
    const row = { key:f.id, finding:f }
    if ((f.priority && !f.case_id) || f.bidder_ids.length !== 2 || f.bidder_ids[0] === f.bidder_ids[1]) { references.push(row); continue }
    const key = JSON.stringify([...f.bidder_ids].sort())
    const rank = priority[f.priority ?? 'review']
    const group = grouped.get(key) ?? {key, ids:f.bidder_ids, rank, rows:[]}
    group.rank = Math.min(group.rank, rank)
    group.rows.push(row); grouped.set(key, group)
  }
  return { pairs:[...grouped.values()].sort((a,b) => a.rank - b.rank), references }
}
