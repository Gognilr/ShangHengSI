import type { BidConclusionData, BidProject } from '@/api/bid'

export const coverageGapKinds = new Set(['unread_file','pending_scan','empty_scan','low_scan_confidence','scan_limit'])
export function bidderCoverageGap(project: BidProject, conclusion: BidConclusionData | undefined, id: string) {
  const files = project.files.filter(f=>f.bidder_id===id)
  const bidder=project.bidders.find(b=>b.id===id)
  const summary=conclusion?.bidder_summaries[id]
  return !files.length || !summary || files.some(f=>f.state!=='done' || f.needs_password || !!f.warnings?.length)
    || !!(bidder?.ocr && bidder.ocr.done!==bidder.ocr.total)
    || [...(summary?.manual_actions??[]),...(conclusion?.project_summary.manual_actions??[])]
      .some(a=>coverageGapKinds.has(a.type) && (a.bidder_id===id || files.some(f=>f.id===a.file_id)))
    || summary.checks.some(check=>check.state==='insufficient' || check.state==='coverage_unknown')
}
