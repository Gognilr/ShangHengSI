import type { BidPricing } from '@/api/bid'

type Row = BidPricing['bidders'][string]
export type TaxMode = 'gross' | 'net'
export function cents(value: string | null | undefined): bigint | null {
  if (!value) return null
  const m=/^(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:[.]([0-9]{1,2}))?$/.exec(value.trim())
  if (!m) return null
  return BigInt(m[0].split('.')[0]!.replaceAll(',',''))*100n+BigInt((m[1]??'').padEnd(2,'0'))
}
function rate(raw?: string) {
  const m=/^([0-9]{1,3})(?:[.]([0-9]{1,4}))?[%％]$/.exec(raw?.trim()??'')
  if (!m) return null
  const n=BigInt(m[1]!)*10000n+BigInt((m[2]??'').padEnd(4,'0'))
  return n<=1000000n ? n : null
}
export function isLotConflict(row?: Row) {
  return !!row?.not_compared?.includes('标段不同')
}
export function fileQuote(row?: Row) { return row?.manual_total ? row.file_total : row?.total }
export function quoteCents(row: Row | undefined, mode: TaxMode) {
  if (!row || row.manual_total || row.totals_found.length>1 || isLotConflict(row)) return null
  const total=cents(fileQuote(row))
  if (total===null) return null
  // 识别间接分项不等于已定位报价总价，只采用与已识别总额和口径相符的真实价税对。
  const from=row.tax_basis==='含税' ? 'gross' : row.tax_basis==='不含税' ? 'net' : null
  if (!from) return null
  if (from===mode) return total
  const matches=row.tax_pairs?.filter(p=>p.ok && cents(p[from])===total)??[]
  const values=[...new Set(matches.map(p=>cents(p[mode])).filter(v=>v!==null))]
  if (values.length===1) return values[0]!
  if (values.length>1 || row.tax_pairs?.length) return null
  const r=rate(row.tax_rate)
  if (r===null) return null
  const factor=1000000n+r
  const numerator=from==='net' ? total*factor : total*1000000n
  const denominator=from==='net' ? 1000000n : factor
  return (numerator+denominator/2n)/denominator
}
export function distinctRates(rows: Row[]) {
  return [...new Set(rows.flatMap(row=>[row.tax_rate,...(row.tax_pairs?.map(p=>p.rate)??[])]
    .flatMap(v=>{const n=rate(v); return n===null?[]:[n.toString()]})))]
}
export function moneyText(value: bigint | null) {
  return value===null ? null : (value/100n).toLocaleString('en-US')+'.'+String(value%100n).padStart(2,'0')
}
export function lowSide(rows: Record<string, Row>, id:string, mode:TaxMode) {
  const mine=rows[id], amount=quoteCents(mine,mode)
  if (!mine?.currency || mine.not_compared || amount===null) return null
  const same=Object.entries(rows).filter(([key,p])=>key!==id && !p.not_compared && p.currency===mine.currency)
  const rest=same.map(([,p])=>quoteCents(p,mode))
  if (rest.length<2 || rest.some(n=>n===null)) return null
  const sum=rest.reduce<bigint>((s,x)=>s+(x??0n),0n)
  if (sum<=0n || amount*BigInt(rest.length)*5n>=sum*4n) return null
  const discount=((sum-amount*BigInt(rest.length))*1000n+sum/2n)/sum
  return String(discount/10n)+'.'+String(discount%10n)+'%'
}
