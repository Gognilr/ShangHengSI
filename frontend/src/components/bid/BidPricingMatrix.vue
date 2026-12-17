<script setup lang="ts">
import { computed, inject, nextTick, ref, watch } from 'vue'
import { bidGroupLabel, type BidCell, type BidCheck, type BidFinding, type BidProject } from '@/api/bid'
import BidEvidence from './BidEvidence.vue'
import { amount, scale, useWidth } from './charts/chart'
import { bidderCoverageGap } from './bidCoverage'
import { distinctRates, fileQuote, lowSide, moneyText, quoteCents, type TaxMode } from './pricingBasis'
import { bidResultsKey } from './results'

const props = defineProps<{ project: BidProject; bidder: string }>()
const ctx = inject(bidResultsKey)!
const data = computed(() => ctx.data.value)
const pricing = computed(() => data.value?.pricing)
const bidders = computed(() => props.project.bidders.filter(b => !props.bidder || b.id === props.bidder))
const critical = computed(() => (data.value?.requirements ?? []).filter(r => r.group === 'veto' || r.group === 'substantive'))
const byCell = computed(() => new Map((data.value?.cells ?? []).map(c => [c.bidder_id + ':' + c.requirement_id, c])))
const price = (id: string) => pricing.value?.bidders[id]
const taxMode=ref<TaxMode>('gross')
const lotId=ref('')
const lots=computed(() => pricing.value?.lots??[])
const selectedLot=computed(()=>lots.value.find(l=>l.id===lotId.value))
const mixedRates = computed(() => !selectedLot.value && !!pricing.value && (!pricing.value.quote_mode || pricing.value.quote_mode==='fixed') && distinctRates(Object.values(pricing.value.bidders)).length>1)
const basisAvailable = computed(() => !selectedLot.value && !!pricing.value && (!pricing.value.quote_mode || pricing.value.quote_mode==='fixed') && Object.values(pricing.value.bidders).some(p=>quoteCents(p,'gross')!==null || quoteCents(p,'net')!==null))
const useTaxBasis=ref(false)
const basisActive=computed(()=>basisAvailable.value && (mixedRates.value||useTaxBasis.value))
function switchBasis(mode:TaxMode){taxMode.value=mode;useTaxBasis.value=true}
const lotCell = (id:string) => selectedLot.value?.bidders[id]
const quote = (id: string) => {
  const lot=lotCell(id)
  if (selectedLot.value) return lot?.participation === 'not_bid' ? '—（未投本包）' : (lot?.[taxMode.value] || null)
  return basisActive.value ? moneyText(quoteCents(price(id),taxMode.value)) : fileQuote(price(id))
}
function lowEvidence(id:string) {
  if(!pricing.value || selectedLot.value) return ''
  const guild=pricing.value.bidders
  const gross=lowSide(guild,id,'gross'), net=lowSide(guild,id,'net')
  return [guild[id]?.low_price ? '原检查已列低价线索' : '',gross?'含税低 '+gross : '',net?'不含税低 '+net : ''].filter(Boolean).join(' · ')
}
const multiple = (id: string) => (price(id)?.totals_found.length ?? 0) > 1
const checks = new Set(['row_calc','sum_rows','sum_total','tax_calc','uppercase'])

const arithmetic = computed(() => {
  const map = new Map<string, BidFinding[]>()
  const items = new Map((data.value?.items ?? []).map(item => [String(item.id), item.type]))
  for (const f of data.value?.conclusion.findings ?? []) {
    if (!f.item_id || !checks.has(items.get(String(f.item_id)) ?? '')) continue
    for (const id of f.bidder_ids) map.set(id, [...(map.get(id) ?? []), f])
  }
  return map
})
function complete(id: string) {
  return data.value?.state === 'done' && !bidderCoverageGap(props.project,data.value?.conclusion,id)
}
const arithmeticState = (id: string) => arithmetic.value.get(id)?.length ? arithmetic.value.get(id)!.length + ' 条需核对' :
  complete(id) && !!quote(id) && !multiple(id) && data.value?.conclusion.bidder_summaries[id]?.checks.some(c => c.key === 'pricing' && c.state === 'clear') ? '✓' : '待核原件'
const cell = (bid: string, rid: string) => byCell.value.get(bid + ':' + rid)
function state(id: string, c?: BidCell) {
  if (!c) return '待核原件'
  if (c.verdict === 'yes') return complete(id) && c.cite === 'verified' && c.locs.length ? '✓' : '待核原件'
  return ({ no: '疑似未响应', missing: '本机未找到', unclear: '待核原件', manual: '人工核对' } as const)[c.verdict]
}
const history = computed(() => bidders.value.flatMap(b => price(b.id)?.opening ? [{ b, entry:price(b.id)!.opening! }] : []))
const mixed = computed(() => Object.values(pricing.value?.bidders ?? {}).some(p => p.manual_total))
const converted=computed(()=>{
  const amounts=Object.entries(pricing.value?.bidders??{}).flatMap(([id,p])=>{const cents=quoteCents(p,taxMode.value);return p.currency && cents!==null ? [{id,currency:p.currency,cents}] : []})
  return new Set(amounts.map(a=>a.currency)).size===1 ? amounts : []
})
const displayMean=computed(()=>{
  if(!basisActive.value)return pricing.value?.compare?.mean
  const list=converted.value
  if(list.length<2)return null
  return moneyText((list.reduce((n,row)=>n+row.cents,0n)+BigInt(list.length)/2n)/BigInt(list.length))
})
function trialDeviation(id:string) {
  const list=converted.value, row=list.find(p=>p.id===id)
  if(!row || list.length<2) return null
  const sum=list.reduce((n,p)=>n+p.cents,0n)
  if (sum<=0n) return null
  const delta=row.cents*BigInt(list.length)-sum
  const magnitude=(((delta<0n?-delta:delta)*1000n)+sum/2n)/sum
  return (delta<0n?'-':delta>0n?'+':'')+String(magnitude/10n)+'.'+String(magnitude%10n)+'%'
}
const showChart = computed(() => !selectedLot.value && (basisActive.value ? converted.value.length>=2 : !mixed.value && (pricing.value?.compare?.n ?? 0) >= 2))
const chart = ref<HTMLElement>()
const width = useWidth(chart)
const points = computed(() => bidders.value.flatMap((b, i) => {
  const value = amount(quote(b.id)?.replace(/%/g, ''))
  const comparison = price(b.id)
  const included=basisActive.value ? converted.value.some(c=>c.id===b.id) : !!comparison?.vs_mean&&!comparison.not_compared
  return Number.isFinite(value) && included && !multiple(b.id)
    ? [{ id: b.id, value, name: b.code + ' ' + (b.short || b.name), label: b.short || b.code, i }] : []
}))
const mean = computed(() => amount(displayMean.value?.replace(/%/g, '')))
const thresholds = computed(() => basisActive.value ? [] : [...new Set(bidders.value.flatMap(b => {
  const sample = amount(price(b.id)?.low_price?.others_mean.replace(/%/g, ''))
  return Number.isFinite(sample) ? [sample * .8] : []
}))])
const x = computed(() => {
  const values = [mean.value, ...points.value.map(p => p.value), ...thresholds.value].filter(Number.isFinite)
  return scale(Math.min(...values), Math.max(...values), 36, Math.max(37, width.value - 36))
})
// Preserve bidder order when placing labels, but stack close points on individual rows.
const chartPoints = computed(() => {
  const levels: number[][] = []
  return points.value.map(p => {
    const at = x.value(p.value)
    let tier = levels.findIndex(row => row.every(q => Math.abs(q-at) >= 78))
    if (tier < 0) { tier = levels.length; levels.push([]) }
    levels[tier]!.push(at)
    return { ...p, tier, at }
  })
})
const axisY = computed(() => Math.max(54, 36 + 19 * Math.max(...chartPoints.value.map(p=>p.tier),0)))
const aligned = computed(() => pricing.value?.items.slice(0,300) ?? [])
const pairs = computed(() => (pricing.value?.pairs ?? []).filter(p => bidders.value.some(b => b.id === p.a) || bidders.value.some(b => b.id === p.b)))
const detail = ref<{ title: string; findings: BidFinding[] }>()
const focus = ref<HTMLElement>()
watch([() => props.project.id, () => props.bidder], () => { detail.value = undefined })
async function show(title: string, items: BidFinding[]) {
  detail.value = { title, findings: items }
  await nextTick()
  focus.value?.focus({ preventScroll: true })
  focus.value?.scrollIntoView({ block: 'nearest' })
}
function showClause(bid: string, r: BidCheck['requirements'][number]) {
  const id = 'cell:' + r.id + ':' + bid
  const record = data.value?.conclusion.findings.find(f => f.id === id)
  const current = cell(bid,r.id)
  const title = bidGroupLabel[r.group] + ' · 第 ' + r.seq + ' 条'
  return show(title, [record ?? {
    id, bidder_ids:[bid], title, category:bidGroupLabel[r.group], level:'hint', item_id:null,
    requirement_id:r.id, case_id:null, article:null, source:current?.source ?? 'manual', kind:'compliance', dismissed:false,
    places:(current?.locs ?? []).map(p => ({ ...p, bidder_id:bid })),
  }])
}
function openQuote(id: string) {
  const row = price(id)
  const source = row?.source
  if (source?.file_id && source.page && ctx.renderable.value[source.file_id]) ctx.openPage(source.file_id,source.page)
}
</script>

<template>
  <section class="matrix si-card" aria-label="报价与关键项横表">
    <header><div><h3>报价与关键项</h3><p>按材料录入顺序对照。仅提供原件核对线索，不作价格排序或推荐。</p></div></header>
    <div v-if="basisAvailable || lots.length" class="tax-toolbar">
      <p v-if="mixedRates" class="warn"><b>混合税率提醒</b> · 保留原检查与两种可比较口径的低价线索，不作静默免检。</p>
      <p v-if="useTaxBasis && taxMode==='net'">当前为不含税内部试算口径，法定评标口径以招标文件为准。</p>
      <div class="tax-buttons"><button type="button" :aria-pressed="taxMode==='gross' && basisActive" @click="switchBasis('gross')">按含税价看</button>
        <button type="button" :aria-pressed="taxMode==='net'" @click="switchBasis('net')">按不含税试算</button></div>
      <label v-if="lots.length">标段 <select v-model="lotId"><option value="">项目口径</option><option v-for="lot in lots" :key="lot.id" :value="lot.id">{{ lot.name }}</option></select></label>
    </div>
    <div ref="chart" class="plot">
      <template v-if="showChart && points.length">
        <h4>{{ basisActive?(taxMode==='net'?'不含税试算分布':'含税口径分布'):'书面报价分布' }}</h4>
        <svg :viewBox="'0 0 ' + (width) + ' ' + (axisY + 13)" :height="axisY + 13" role="img" aria-label="各家文件报价位置、同口径均价和已触发异常低价提示对应参考线">
          <line :x1="23" :x2="width-23" :y1="axisY" :y2="axisY" class="axis" />
          <line v-if="Number.isFinite(mean)" :x1="x(mean)" :x2="x(mean)" y1="14" :y2="axisY + 5" class="mean" />
          <line v-for="v in thresholds" :key="v" :x1="x(v)" :x2="x(v)" y1="14" :y2="axisY + 5" class="threshold" />
          <g v-for="p in chartPoints" :key="p.id">
            <title>{{ p.name }}：{{ quote(p.id) }}</title>
            <line :x1="p.at" :x2="p.at" :y1="20 + p.tier * 19" :y2="axisY" class="tick" />
            <circle :cx="p.at" :cy="20 + p.tier * 19" r="3.5" />
            <text :x="p.at" :y="13 + p.tier * 19" text-anchor="middle">{{ p.label }}</text>
          </g>
        </svg>
        <p class="legend"><span>┄ 同口径均价 {{ displayMean }}</span><span v-if="thresholds.length" class="warn">┄ 已触发提示者的其他家均价 × 80%</span></p>
      </template>
      <p v-else-if="useTaxBasis || mixedRates">不同口径的金额不混入原比较标尺；未能确认总额或税率时不试算。</p>
      <p v-else-if="mixed" class="warn">旧项目的比较值含人工录入，不作为文件报价的分布或偏离依据。</p>
      <p v-else>未取得至少两家同口径书面报价的比较数据。</p>
    </div>
    <div class="scroll" tabindex="0" role="region" aria-label="各投标人报价和关键条款对照">
      <table>
        <thead><tr><th scope="col">核对项</th><th v-for="b in bidders" :key="b.id" scope="col" :title="b.name">{{ b.code }} {{ b.short || b.name }}</th></tr></thead>
        <tbody>
          <tr><th scope="row">{{ selectedLot || basisActive ? (taxMode==='net'?'不含税内部试算价':'含税口径报价') : pricing?.quote_mode && pricing.quote_mode !== 'fixed' ? '文件报价 / 费率' : '文件报价' }}</th><td v-for="b in bidders" :key="b.id">
            <button v-if="!selectedLot && price(b.id)?.source?.file_id && price(b.id)?.source?.page && ctx.renderable.value[price(b.id)!.source!.file_id!]" type="button"
              class="link" @click="openQuote(b.id)">{{ quote(b.id) || '查看报价原件' }}<small> · 原件</small></button>
            <strong v-else>{{ quote(b.id) || (selectedLot ? '未识别报价（待核原件）' : '未识别') }}</strong>
            <small v-if="!selectedLot && multiple(b.id)" class="danger">多处不同报价：{{ price(b.id)?.totals_found.join(' / ') }}</small>
            <small v-else-if="!quote(b.id)">请核对报价原件</small>
            <small v-if="!selectedLot && (price(b.id)?.tax_basis || price(b.id)?.tax_rate || price(b.id)?.tax_pairs?.length)">
              原件口径：{{ price(b.id)?.tax_basis || '未注明含税与否' }} {{ price(b.id)?.tax_rate || [...new Set(price(b.id)?.tax_pairs?.map(p => p.rate))].join(' / ') }}
            </small>
          </td></tr>
          <tr><th scope="row">{{ basisActive ? '偏离试算同口径均价' : '偏离均价' }}</th><td v-for="b in bidders" :key="b.id">
            <template v-if="basisActive && trialDeviation(b.id)">{{ trialDeviation(b.id) }}</template>
            <template v-else-if="!mixed && !mixedRates && !useTaxBasis && !selectedLot && price(b.id)?.vs_mean">{{ price(b.id)?.vs_mean }}<small v-if="price(b.id)?.low_price" class="warn">已列低价核对线索</small></template>
            <span v-else>未纳入比较</span>
          </td></tr>
          <tr v-if="mixedRates || useTaxBasis"><th scope="row">异常低价线索（双口径）</th><td v-for="b in bidders" :key="b.id"><span :class="{warn:lowEvidence(b.id)}">{{ lowEvidence(b.id) || '本次未列出；不代表无风险' }}</span></td></tr>
          <tr><th scope="row">材料覆盖完整性</th><td v-for="b in bidders" :key="b.id">{{ complete(b.id) ? '见检查范围' : '含未覆盖材料' }}</td></tr>
          <tr><th scope="row">报价算术与大小写</th><td v-for="b in bidders" :key="b.id">
            <button v-if="arithmetic.has(b.id)" class="link warn" type="button" @click="show('报价算术与大小写 · ' + (b.short || b.name), arithmetic.get(b.id)!)">{{ arithmeticState(b.id) }}</button>
            <span v-else-if="arithmeticState(b.id) === '✓'" class="quiet" aria-label="已覆盖范围未列异常">✓</span><span v-else class="warn">待核原件</span>
          </td></tr>
          <tr v-for="r in critical" :key="r.id"><th scope="row" :title="r.text"><small>{{ bidGroupLabel[r.group] }} · {{ r.seq }}</small><span class="clause">{{ r.text }}</span></th>
            <td v-for="b in bidders" :key="b.id">
              <button type="button" class="link" :class="{ quiet: state(b.id,cell(b.id,r.id)) === '✓' }"
                :aria-label="(b.short || b.name) + ' 第 ' + r.seq + ' 条：' + state(b.id,cell(b.id,r.id))"
                @click="showClause(b.id,r)">{{ state(b.id,cell(b.id,r.id)) }}</button>
            </td></tr>
        </tbody>
      </table>
    </div>
    <section v-if="detail" ref="focus" tabindex="-1" class="drill" aria-label="横表原件与摘录">
      <header><h4>{{ detail.title }}</h4><button class="link" type="button" @click="detail = undefined">收起原件与摘录</button></header>
      <BidEvidence v-for="item in detail.findings" :key="item.id" :entry="item" />
    </section>
    <details v-if="history.length">
      <summary>历史人工录入报价（只读）</summary>
      <p>与书面报价分开展示，仅供追溯，不参与本页的文件报价分布。</p>
      <ul class="pairs"><li v-for="{b,entry} in history" :key="b.id">{{ b.code }} {{ b.short || b.name }} · {{ entry.amount }}<template v-if="entry.upper"> · {{ entry.upper }}</template><template v-if="entry.note"> · {{ entry.note }}</template></li></ul>
    </details>
    <details v-if="aligned.length || pairs.length">
      <summary>分项报价对齐明细</summary>
      <p v-if="pricing && pricing.items.length > 300">仅显示前 300 条分项。</p>
      <div v-if="aligned.length" class="scroll" tabindex="0" role="region" aria-label="分项报价对齐表">
        <table><thead><tr><th scope="col">分项</th><th v-for="b in bidders" :key="b.id" scope="col">{{ b.code }} {{ b.short || b.name }}</th></tr></thead>
          <tbody><tr v-for="(v,i) in aligned" :key="i"><th scope="row">{{ v.name }}<small v-if="v.fixed">固定价分项</small></th>
            <td v-for="b in bidders" :key="b.id" :class="{ quiet: v.fixed }">{{ v.prices[b.id] ?? '—' }}</td></tr></tbody>
        </table>
      </div>
      <ul v-if="pairs.length" class="pairs">
        <li v-for="(p,i) in pairs" :key="i">{{ ctx.shorts.value[p.a] }} 与 {{ ctx.shorts.value[p.b] }} · 对齐 {{ p.aligned }} 项<template v-if="p.mean_ratio"> · 平均比值 {{ p.mean_ratio }}</template><template v-if="p.cv"> · 变异系数 {{ p.cv }}</template></li>
      </ul>
    </details>
  </section>
</template>

<style scoped>
.matrix { min-width:0; display:grid; gap:10px; padding:12px; color:var(--si-ink-2); }
header { display:flex; align-items:center; justify-content:space-between; gap:8px; }
h3,h4,p { margin:0; } h3,h4 { font:var(--si-font-h3); color:var(--si-ink-1); }
header p,.plot p,small,summary,.pairs { font:var(--si-font-meta); color:var(--si-ink-3); }
.plot svg { display:block; width:100%; max-width:100%; } .axis,.tick { stroke:var(--si-hair); } .mean { stroke:var(--si-ink-3); stroke-dasharray:4 4; }
.threshold { stroke:var(--si-warn); stroke-dasharray:4 4; } .plot text { fill:var(--si-ink-2); font:var(--si-font-caption); } .plot circle { fill:var(--si-brand); }
.legend { display:flex; flex-wrap:wrap; gap:8px 18px; }
.scroll { overflow:auto; min-width:0; max-width:100%; max-height:350px; border:1px solid var(--si-hair); border-radius:var(--si-radius-control); }
table { width:100%; border-collapse:separate; border-spacing:0; font:var(--si-font-meta); font-variant-numeric:tabular-nums; }
th,td { min-width:122px; max-width:240px; padding:8px 10px; border-bottom:1px solid var(--si-hair-faint); text-align:left; vertical-align:top; overflow-wrap:anywhere; }
th:first-child { position:sticky; left:0; z-index:1; width:160px; min-width:130px; max-width:160px; background:var(--si-surface-1); box-shadow:1px 0 var(--si-hair); }
thead th { position:sticky; top:0; z-index:2; background:var(--si-surface-1); } thead th:first-child { z-index:3; }
th small,td small,.clause { display:block; } .link small { display:inline; }
.clause { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.quiet { color:var(--si-ink-3); } .warn { color:var(--si-warn-ink); }.danger { color:var(--si-danger-ink); }
.link { border:0; padding:0; background:none; color:var(--si-blue-ink); cursor:pointer; font:inherit; text-align:left; }
.link.quiet { color:var(--si-ink-3); } .link.warn { color:var(--si-warn-ink); }
.link:focus-visible,.scroll:focus-visible,summary:focus-visible { outline:2px solid var(--si-focus); outline-offset:-2px; }
.drill { display:grid; gap:8px; } summary { cursor:pointer; } details[open] summary { margin-bottom:8px; }

.tax-toolbar {display:flex;align-items:center;flex-wrap:wrap;gap:6px 10px;padding:8px 10px;border-block:1px solid var(--si-hair);background:var(--si-surface-2);}
.tax-toolbar .warn {padding:4px 7px;background:var(--si-warn-soft);border-radius:var(--si-radius-tag);}
.tax-buttons {display:inline-flex;gap:4px;margin-inline-start:auto;}
.tax-buttons button {padding:3px 7px;border:1px solid var(--si-hair);border-radius:var(--si-radius-tag);background:var(--si-surface-1);color:var(--si-ink-2);cursor:pointer;}
.tax-buttons button[aria-pressed=true] {background:var(--si-zone-l);color:var(--si-blue-ink);border-color:var(--si-brand);}
@media(min-width:1024px){.matrix{display:flex;flex-direction:column;}.matrix .scroll{max-height:none;}.matrix > .scroll{flex:1 1 auto;min-height:6rem;}.drill,.matrix > details{flex:none;}}
</style>
