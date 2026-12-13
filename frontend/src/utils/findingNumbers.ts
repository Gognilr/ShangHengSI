import type { Finding } from '@/api/runs'

/** 编号按该轮接口原顺序生成，画布、卡片及讨论共用，不能拿筛选后的下标重新编号。 */
export function findingNumbers(findings: readonly Finding[]) {
  const numbers = new Map<string, string>()
  findings.forEach((f, i) => numbers.set(f.id, String(i + 1).padStart(2, '0')))
  return (id: string) => numbers.get(id) ?? '—'
}

export type CarryFilter = '' | 'new' | 'persists' | 'resolved'
export function matchesCarry(f: Finding, filter: CarryFilter) {
  return !filter || (f.carry === 'unchanged' ? 'persists' : f.carry) === filter
}
