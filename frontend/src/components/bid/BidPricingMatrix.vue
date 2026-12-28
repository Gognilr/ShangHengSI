<script setup lang="ts">
import { computed, inject, nextTick, ref, watch } from 'vue'
import { bidGroupLabel, type BidCell, type BidCheck, type BidFinding, type BidProject } from '@/api/bid'
import BidEvidence from './BidEvidence.vue'
import { amount, scale, useWidth } from './charts/chart'
import { bidderCoverageGap } from './bidCoverage'
import { distinctRates, fileQuote, isLotConflict, lowSide, moneyText, quoteCents, type TaxMode } from './pricingBasis'
import { bidResultsKey } from './results'

const props = defineProps<{ project: BidProject; bidder: string }>()
const ctx = inject(bidResultsKey)!
const data = computed(() => ctx.data.value)
const pricing = computed(() => data.value?.pricing)
const bidders = computed(() => props.project.bidders.filter(b => !props.bidder || b.id === props.bidder))
// 按项目录入顺序固定分配三色（A 浅雾蓝 / B 浅灰紫 / C 浅雾绿，循环），切换筛选不换色；底色只区分公司不代表好坏。
const colToneMap = computed(() => new Map(props.project.bidders.map((b, i) => [b.id, (['col-a', 'col-b', 'col-c'] as const)[i % 3]!])))
const colTone = (id: string) => colToneMap.value.get(id) ?? 'col-a'

const critical = computed(() => (data.value?.requirements ?? []).filter(r => r.group === 'veto' || r.group === 'substantive'))
const byCell = computed(() => new Map((data.value?.cells ?? []).map(c => [c.bidder_id + ':' + c.requirement_id, c])))
const price = (id: string) => pricing.value?.bidders[id]
const taxMode = ref<TaxMode>('gross')
const lotId = ref('')
const lots = computed(() => pricing.value?.lots ?? [])
const selectedLot = computed(() => lots.value.find(l => l.id === lotId.value))
const lotConflict = computed(() => Object.values(pricing.value?.bidders ?? {}).some(p => isLotConflict(p)))
const scopeBlocked = computed(() => Object.values(pricing.value?.bidders ?? {}).some(p => !!p.not_compared))
const mixedRates = computed(() => !selectedLot.value && !scopeBlocked.value && !!pricing.value && (!pricing.value.quote_mode || pricing.value.quote_mode === 'fixed') && distinctRates(Object.values(pricing.value.bidders)).length > 1)
const basisAvailable = computed(() => !selectedLot.value && !lotConflict.value && !!pricing.value && (!pricing.value.quote_mode || pricing.value.quote_mode === 'fixed') && Object.values(pricing.value.bidders).some(p => quoteCents(p, 'gross') !== null || quoteCents(p, 'net') !== null))
const useTaxBasis = ref(false)
const basisActive = computed(() => basisAvailable.value && (mixedRates.value || useTaxBasis.value))
function switchBasis(mode: TaxMode) { taxMode.value = mode; useTaxBasis.value = true }
const lotCell = (id: string) => selectedLot.value?.bidders[id]
const quote = (id: string) => {
  const lot = lotCell(id)
  if (selectedLot.value) return lot?.participation === 'not_bid' ? '—（未投本包）' : (lot?.[taxMode.value] || null)
  return basisActive.value ? moneyText(quoteCents(price(id), taxMode.value)) : fileQuote(price(id))
}
const rawFileQuote = (id: string) => fileQuote(price(id))
const taxLabel = (id: string) => {
  const p = price(id)
  if (!p) return ''
  const rate = p.tax_rate || [...new Set(p.tax_pairs?.map(t => t.rate) ?? [])].join(' / ')
  return [p.tax_basis || '', rate].filter(Boolean).join(' · ')
}
const taxUncertain = (id: string) => !selectedLot.value && (mixedRates.value || useTaxBasis.value) && !quote(id)
function uncomparedReason(id: string) {
  const row = price(id)
  if (!row) return '未识别报价'
  if (row.not_compared) return row.not_compared
  if (multiple(id)) return '多处不同报价，未纳入比较'
  if (!quote(id)) {
    if (mixedRates.value || useTaxBasis.value) {
      return !row.tax_basis && !row.tax_rate && !row.tax_pairs?.length ? '未纳入比较（税口径不明）' : '未纳入比较（税率或口径不全）'
    }
    return '未识别报价，未纳入比较'
  }
  return '未纳入比较'
}
function lowEvidence(id: string) {
  if (!pricing.value || selectedLot.value) return ''
  const guild = pricing.value.bidders
  const gross = lowSide(guild, id, 'gross'), net = lowSide(guild, id, 'net')
  return [guild[id]?.low_price ? '原检查已列低价线索' : '', gross ? '含税低 ' + gross : '', net ? '不含税低 ' + net : ''].filter(Boolean).join(' · ')
}
const multiple = (id: string) => (price(id)?.totals_found.length ?? 0) > 1
const checks = new Set(['row_calc', 'sum_rows', 'sum_total', 'tax_calc', 'uppercase'])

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
  return data.value?.state === 'done' && !bidderCoverageGap(props.project, data.value?.conclusion, id)
}
const arithmeticState = (id: string) => arithmetic.value.get(id)?.length ? arithmetic.value.get(id)!.length + ' 条需核对'
  : complete(id) && !!quote(id) && !multiple(id) && data.value?.conclusion.bidder_summaries[id]?.checks.some(c => c.key === 'pricing' && c.state === 'clear') ? '本次未列异常' : '待核原件'
const cell = (bid: string, rid: string) => byCell.value.get(bid + ':' + rid)
function state(id: string, c?: BidCell) {
  if (!c) return '待核原件'
  if (c.verdict === 'yes') return complete(id) && c.cite === 'verified' && c.locs.length ? '✓' : '待核原件'
  return ({ no: '疑似未响应', missing: '本机未找到', unclear: '待核原件', manual: '人工核对' } as const)[c.verdict]
}
const history = computed(() => bidders.value.flatMap(b => price(b.id)?.opening ? [{ b, entry: price(b.id)!.opening! }] : []))
const mixed = computed(() => Object.values(pricing.value?.bidders ?? {}).some(p => p.manual_total))
const converted = computed(() => {
  if (lotConflict.value) return []
  const amounts = Object.entries(pricing.value?.bidders ?? {}).flatMap(([id, p]) => { const cents = quoteCents(p, taxMode.value); return p.currency && cents !== null ? [{ id, currency: p.currency, cents }] : [] })
  return new Set(amounts.map(a => a.currency)).size === 1 ? amounts : []
})
const comparableCount = computed(() => basisActive.value ? converted.value.length : (pricing.value?.compare?.n ?? 0))
const subtitleText = computed(() => {
  const parts = ['按材料录入顺序对照']
  if (selectedLot.value) parts.push(`当前标段：${selectedLot.value.name}`)
  else if (comparableCount.value >= 2) parts.push(`${comparableCount.value} 家可按${basisActive.value ? (taxMode.value === 'net' ? '不含税试算' : '含税口径') : '书面口径'}比较`)
  else parts.push('不作价格排序或推荐')
  if (mixedRates.value) parts.push('含混合税率，保留双口径线索')
  return parts.join(' · ')
})

// 自动汇总「本屏先核」提示：先列税口径不明/多报价，再列异常关键条款
const focusSummary = computed(() => {
  const notes: string[] = []
  for (const b of bidders.value) {
    const nm = `${b.code.replace(/[（）()]/g, '')} ${b.short || b.name}`
    if (multiple(b.id)) notes.push(`${nm}的多处不同报价`)
    else if (taxUncertain(b.id) || !quote(b.id)) notes.push(`${nm}的报价与税口径`)
    else if (arithmetic.value.has(b.id)) notes.push(`${nm}的报价算术与大小写`)
  }
  for (const r of critical.value) {
    for (const b of bidders.value) {
      const st = state(b.id, cell(b.id, r.id))
      if (st === '疑似未响应' || st === '本机未找到') {
        const nm = `${b.code.replace(/[（）()]/g, '')} ${b.short || b.name}`
        notes.push(`${nm}的第 ${r.seq} 条（${st}）`)
      }
    }
  }
  return notes.slice(0, 4).join('、')
})

const displayMean = computed(() => {
  if (!basisActive.value) return pricing.value?.compare?.mean
  const list = converted.value
  if (list.length < 2) return null
  return moneyText((list.reduce((n, row) => n + row.cents, 0n) + BigInt(list.length) / 2n) / BigInt(list.length))
})
function trialDeviation(id: string) {
  const list = converted.value, row = list.find(p => p.id === id)
  if (!row || list.length < 2) return null
  const sum = list.reduce((n, p) => n + p.cents, 0n)
  if (sum <= 0n) return null
  const delta = row.cents * BigInt(list.length) - sum
  const magnitude = (((delta < 0n ? -delta : delta) * 1000n) + sum / 2n) / sum
  return (delta < 0n ? '-' : delta > 0n ? '+' : '') + String(magnitude / 10n) + '.' + String(magnitude % 10n) + '%'
}
const showChart = computed(() => !selectedLot.value && (basisActive.value ? converted.value.length >= 2 : !mixed.value && (pricing.value?.compare?.n ?? 0) >= 2))
const chart = ref<HTMLElement>()
const width = useWidth(chart)
const points = computed(() => bidders.value.flatMap((b, i) => {
  const value = amount(quote(b.id)?.replace(/%/g, ''))
  const comparison = price(b.id)
  const included = basisActive.value ? converted.value.some(c => c.id === b.id) : !!comparison?.vs_mean && !comparison.not_compared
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
const chartPoints = computed(() => {
  const levels: number[][] = []
  return points.value.map(p => {
    const at = x.value(p.value)
    let tier = levels.findIndex(row => row.every(q => Math.abs(q - at) >= 78))
    if (tier < 0) { tier = levels.length; levels.push([]) }
    levels[tier]!.push(at)
    return { ...p, tier, at }
  })
})
const axisY = computed(() => Math.max(54, 36 + 19 * Math.max(...chartPoints.value.map(p => p.tier), 0)))
const itemQuery = ref('')
const itemPage = ref(1)
const pageSize = 50
const allItems = computed(() => pricing.value?.coverage ? pricing.value.items : [])
const filteredItems = computed(() => {
  const q = itemQuery.value.trim().toLocaleLowerCase()
  return allItems.value.filter(r => (!props.bidder || r.sources?.[props.bidder]) &&
    (!q || [r.name, r.basis, r.reason, ...Object.values(r.sources ?? {})].join(' ').toLocaleLowerCase().includes(q)))
})
const lastPage = computed(() => Math.max(1, Math.ceil(filteredItems.value.length / pageSize)))
watch([itemQuery, () => props.bidder, () => props.project.id, allItems], () => { itemPage.value = 1 })
const aligned = computed(() => filteredItems.value.slice((itemPage.value - 1) * pageSize, itemPage.value * pageSize))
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
  const current = cell(bid, r.id)
  const title = bidGroupLabel[r.group] + ' · 第 ' + r.seq + ' 条'
  return show(title, [record ?? {
    id, bidder_ids: [bid], title, category: bidGroupLabel[r.group], level: 'hint', item_id: null,
    requirement_id: r.id, case_id: null, article: null, source: current?.source ?? 'manual', kind: 'compliance', dismissed: false,
    places: (current?.locs ?? []).map(p => ({ ...p, bidder_id: bid })),
  }])
}
function openQuote(id: string) {
  const row = price(id)
  const source = row?.source
  if (source?.file_id && source.page && ctx.renderable.value[source.file_id]) ctx.openPage(source.file_id, source.page)
}
const canOpenQuote = (id: string) => {
  const s = price(id)?.source
  return !selectedLot.value && !!s?.file_id && !!s.page && !!ctx.renderable.value[s.file_id]
}
</script>

<template>
  <section class="matrix si-card" aria-label="报价与关键项横表">
    <header class="m-head">
      <div class="m-titles">
        <h3>报价与关键项</h3>
        <p>{{ subtitleText }}</p>
        <p v-if="useTaxBasis && taxMode === 'net'" class="net-tip">当前为不含税内部试算口径，法定评标口径以招标文件为准。</p>
      </div>
      <div v-if="basisAvailable || lots.length" class="m-controls">
        <div v-if="basisAvailable" class="tax-buttons">
          <button type="button" :aria-pressed="taxMode === 'gross' && basisActive" @click="switchBasis('gross')">按含税价看</button>
          <button type="button" :aria-pressed="taxMode === 'net'" @click="switchBasis('net')">按不含税试算</button>
        </div>
        <label v-if="lots.length" class="lot-pick">
          <select v-model="lotId" aria-label="切换标段口径">
            <option value="">项目口径</option>
            <option v-for="lot in lots" :key="lot.id" :value="lot.id">{{ lot.name }}</option>
          </select>
        </label>
      </div>
    </header>

    <div class="scroll matrix-scroll" tabindex="0" role="region" aria-label="各投标人报价和关键条款对照">
      <table class="tri-table" :style="{ '--bidder-cols': Math.max(1, bidders.length) }">
        <colgroup>
          <col class="col-item" />
          <col v-for="b in bidders" :key="b.id" class="col-bidder" />
        </colgroup>
        <thead>
          <tr>
            <th scope="col" class="sticky-col">核对项</th>
            <th v-for="b in bidders" :key="b.id" scope="col" :class="['bidder-col', 'col-hd', colTone(b.id)]" :title="b.name">
              <span class="bh-code">{{ b.code.replace(/[（）()]/g, '') }}</span>
              <span class="bh-name">{{ b.short || b.name }}</span>
              <span v-if="taxUncertain(b.id) || multiple(b.id)" class="bh-warn">· 待确认口径</span>
            </th>
          </tr>
        </thead>
        <tbody>
          <tr class="quote-row">
            <th scope="row" class="sticky-col">
              {{ selectedLot || basisActive ? (taxMode === 'net' ? '不含税试算价' : '含税口径报价') : pricing?.quote_mode && pricing.quote_mode !== 'fixed' ? '文件报价 / 费率' : '文件报价' }}
            </th>
            <td v-for="b in bidders" :key="b.id" :class="['bidder-col', 'quote-cell', colTone(b.id)]">
              <template v-if="quote(b.id)">
                <strong class="quote-big num">{{ quote(b.id) }}</strong>
                <button v-if="canOpenQuote(b.id)" type="button" class="link quote-src" @click="openQuote(b.id)">
                  原件页 · 第 {{ price(b.id)!.source!.page }} 页 ↗
                </button>
              </template>
              <template v-else>
                <strong class="quote-big warn">— 未确认</strong>
                <span class="quote-reason">
                  <template v-if="rawFileQuote(b.id)">原件报价 {{ rawFileQuote(b.id) }} · 未注明含税与否</template>
                  <template v-else-if="selectedLot">未识别报价（待核原件）</template>
                  <template v-else>未识别报价，请核对原件</template>
                </span>
                <button v-if="canOpenQuote(b.id)" type="button" class="link quote-src" @click="openQuote(b.id)">
                  原件页 · 第 {{ price(b.id)!.source!.page }} 页 ↗
                </button>
              </template>
              <small v-if="!selectedLot && multiple(b.id)" class="danger">多处不同报价：{{ price(b.id)?.totals_found.join(' / ') }}</small>
            </td>
          </tr>
          <tr v-if="!selectedLot">
            <th scope="row" class="sticky-col">原件税口径</th>
            <td v-for="b in bidders" :key="b.id" :class="['bidder-col', colTone(b.id)]">
              <span v-if="taxLabel(b.id)">{{ taxLabel(b.id) }}</span>
              <span v-else class="warn">未注明</span>
            </td>
          </tr>
          <tr>
            <th scope="row" class="sticky-col">{{ basisActive ? '同口径比较（偏离均价）' : '偏离均价' }}</th>
            <td v-for="b in bidders" :key="b.id" :class="['bidder-col', colTone(b.id)]">
              <template v-if="basisActive && trialDeviation(b.id)">{{ trialDeviation(b.id) }}（已纳入）</template>
              <template v-else-if="!mixed && !mixedRates && !useTaxBasis && !selectedLot && price(b.id)?.vs_mean">
                {{ price(b.id)?.vs_mean }}<small v-if="price(b.id)?.low_price" class="warn">已列低价核对线索</small>
              </template>
              <span v-else :class="taxUncertain(b.id) ? 'warn' : 'quiet'">{{ uncomparedReason(b.id) }}</span>
            </td>
          </tr>
          <tr v-if="mixedRates || useTaxBasis">
            <th scope="row" class="sticky-col">异常低价线索（双口径）</th>
            <td v-for="b in bidders" :key="b.id" :class="['bidder-col', colTone(b.id)]">
              <span :class="{ warn: lowEvidence(b.id), quiet: !lowEvidence(b.id) }">{{ lowEvidence(b.id) || '本次未列出；不代表无风险' }}</span>
            </td>
          </tr>
          <tr>
            <th scope="row" class="sticky-col">报价算术与大小写</th>
            <td v-for="b in bidders" :key="b.id" :class="['bidder-col', colTone(b.id)]">
              <button v-if="arithmetic.has(b.id)" class="link warn" type="button" @click="show('报价算术与大小写 · ' + (b.short || b.name), arithmetic.get(b.id)!)">{{ arithmeticState(b.id) }} ↗</button>
              <span v-else-if="arithmeticState(b.id) === '本次未列异常'" class="quiet">本次未列异常</span>
              <span v-else class="warn">待核原件</span>
            </td>
          </tr>
          <tr v-for="r in critical" :key="r.id">
            <th scope="row" class="sticky-col" :title="r.text">
              <small>{{ bidGroupLabel[r.group] }} · {{ r.seq }}</small>
              <span class="clause">{{ r.text }}</span>
            </th>
            <td v-for="b in bidders" :key="b.id" :class="['bidder-col', colTone(b.id)]">
              <button type="button" class="link" :class="{ quiet: state(b.id, cell(b.id, r.id)) === '✓', warn: ['疑似未响应', '本机未找到'].includes(state(b.id, cell(b.id, r.id))) }"
                :aria-label="(b.short || b.name) + ' 第 ' + r.seq + ' 条：' + state(b.id, cell(b.id, r.id))"
                @click="showClause(b.id, r)">{{ state(b.id, cell(b.id, r.id)) }}<template v-if="state(b.id, cell(b.id, r.id)) !== '✓'"> ↗</template></button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="focusSummary" class="focus-banner" role="status">
      <b>本屏先核</b>
      <span>{{ focusSummary }}。</span>
    </div>

    <section v-if="detail" ref="focus" tabindex="-1" class="drill" aria-label="横表原件与摘录">
      <header><h4>{{ detail.title }}</h4><button class="link" type="button" @click="detail = undefined">收起原件与摘录</button></header>
      <BidEvidence v-for="item in detail.findings" :key="item.id" :entry="item" />
    </section>

    <div class="folds-box">
      <details class="fold-item">
        <summary><span>查看同口径报价分布</span><span class="fold-note">不作价格排名或推荐</span></summary>
        <div ref="chart" class="plot">
          <template v-if="showChart && points.length">
            <svg :viewBox="'0 0 ' + width + ' ' + (axisY + 13)" :height="axisY + 13" role="img" aria-label="各家文件报价位置、同口径均价和已触发异常低价提示对应参考线">
              <line :x1="23" :x2="width - 23" :y1="axisY" :y2="axisY" class="axis" />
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
      </details>

      <details v-if="pricing" class="fold-item">
        <summary><span>查看分项报价对齐明细</span><span class="fold-note">按需展开原件与数据</span></summary>
        <div class="fold-body">
          <p v-if="!pricing?.coverage" class="quiet">旧版记录缺少逐行口径与完整分母，请重新执行报价检查。</p>
          <template v-else>
            <p class="quiet">共识别 {{ pricing.coverage.total }} 项，不可比 {{ pricing.coverage.incomparable }} 项；筛选命中 {{ filteredItems.length }} 项，本页 {{ aligned.length }} 项，后续 {{ Math.max(0, filteredItems.length - itemPage * pageSize) }} 项。导出包含全部已识别分项。</p>
            <label>查找分项 <input v-model="itemQuery" type="search" placeholder="名称、口径或来源" /></label>
            <button type="button" :disabled="itemPage === 1" @click="itemPage--">上一页</button>
            <span aria-live="polite">{{ itemPage }} / {{ lastPage }}</span>
            <button type="button" :disabled="itemPage >= lastPage" @click="itemPage++">下一页</button>
          </template>
          <div v-if="aligned.length" class="scroll matrix-scroll" tabindex="0" role="region" aria-label="分项报价对齐表">
            <table class="tri-table" :style="{ '--bidder-cols': Math.max(1, bidders.length) }">
              <thead><tr><th scope="col" class="sticky-col">分项</th><th v-for="b in bidders" :key="b.id" scope="col" :class="['bidder-col', 'col-hd', colTone(b.id)]">{{ b.code }} {{ b.short || b.name }}</th></tr></thead>
              <tbody><tr v-for="(v, i) in aligned" :key="i"><th scope="row" class="sticky-col">{{ v.name }}<small>{{ v.basis }}</small><small v-if="v.reason">{{ v.reason }}</small><small v-if="v.fixed">固定价分项</small></th>
                <td v-for="b in bidders" :key="b.id" :class="['bidder-col', colTone(b.id), { quiet: v.fixed }]">{{ v.prices[b.id] ?? (v.sources?.[b.id] ? '未识别单价' : '未匹配') }}<small v-if="v.sources?.[b.id]">{{ v.sources[b.id] }}</small></td></tr></tbody>
            </table>
          </div>
          <ul v-if="pricing?.coverage && pairs.length" class="pairs">
            <li v-for="(p, i) in pairs" :key="i">{{ ctx.shorts.value[p.a] }} 与 {{ ctx.shorts.value[p.b] }} · 同口径有效单价 {{ p.aligned }} 项<template v-if="p.mean_ratio"> · 规律样本 {{ p.n }} 项，平均比值 {{ p.mean_ratio }}</template><template v-if="p.cv"> · 变异系数 {{ p.cv }}</template></li>
          </ul>
        </div>
      </details>

      <details v-if="history.length" class="fold-item">
        <summary><span>查看历史人工录入报价（只读）</span><span class="fold-note">仅供追溯，不参与分布</span></summary>
        <ul class="pairs"><li v-for="{ b, entry } in history" :key="b.id">{{ b.code }} {{ b.short || b.name }} · {{ entry.amount }}<template v-if="entry.upper"> · {{ entry.upper }}</template><template v-if="entry.note"> · {{ entry.note }}</template></li></ul>
      </details>
    </div>
  </section>
</template>

<style scoped>
.matrix { min-width: 0; display: flex; flex-direction: column; gap: 14px; padding: 18px 22px 14px; color: var(--si-ink-2); }
.m-head { display: flex; align-items: flex-start; justify-content: space-between; flex-wrap: wrap; gap: 10px 16px; }
.m-titles { min-width: 0; }
h3, h4, p { margin: 0; }
.m-titles h3 { font: var(--si-font-h2); color: var(--si-ink-1); }
.m-titles p { margin-top: 3px; font: var(--si-font-meta); color: var(--si-ink-3); }
.net-tip { color: var(--si-warn-ink); }
.m-controls { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.tax-buttons { display: inline-flex; gap: 6px; }
.tax-buttons button, .lot-pick select { height: 32px; padding: 0 12px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-control); background: var(--si-surface-1); color: var(--si-ink-2); font: var(--si-font-meta); cursor: pointer; }
.tax-buttons button:hover { background: var(--si-surface-2); }
.tax-buttons button[aria-pressed="true"] { background: var(--si-brand); border-color: var(--si-brand); color: var(--si-white); font-weight: 600; }

.scroll { overflow: auto; min-width: 0; max-width: 100%; border: 1px solid var(--si-hair); border-radius: var(--si-radius-control); background: var(--si-surface-1); }
.matrix-scroll { background: var(--si-bid-col-gap); padding: 0 0 6px; }
.tri-table { table-layout: fixed; width: max(100%, calc(184px + var(--bidder-cols, 3) * 210px)); border-collapse: separate; border-spacing: 6px 0; font: var(--si-font-meta); font-variant-numeric: tabular-nums; }
.col-item { width: 184px; }
.col-bidder { width: 210px; }
.tri-table th, .tri-table td { padding: 11px 14px; border-bottom: 1px solid var(--si-hair-faint); text-align: left; vertical-align: top; overflow-wrap: anywhere; word-break: break-word; background: var(--si-surface-1); }
.sticky-col { position: sticky; left: 0; z-index: 2; width: 184px; min-width: 150px; max-width: 184px; background: var(--si-surface-1); box-shadow: 2px 0 0 var(--si-bid-col-gap); font-weight: 500; color: var(--si-ink-2); }
thead th { position: sticky; top: 0; z-index: 3; }
thead th.sticky-col { z-index: 4; color: var(--si-ink-3); }
.col-hd { border-top-left-radius: var(--si-radius-sm); border-top-right-radius: var(--si-radius-sm); border-bottom: 1px solid var(--si-hair); font: var(--si-font-label); color: var(--si-ink-1); }
.bh-code { display: inline-block; margin-inline-end: 6px; padding: 0 6px; border-radius: var(--si-radius-tag); background: var(--si-surface-1); color: var(--si-ink-2); font: var(--si-font-code-sm); font-weight: 600; }
.bh-name { font-weight: 600; }
.bh-warn { margin-inline-start: 6px; font: var(--si-font-caption); color: var(--si-warn-ink); font-weight: 500; }

/* 三色分列：每家企业表头到底同色系，列间以浅灰凹缝隔开，不跨列渐变；报价行只加深本列 */
.tri-table .bidder-col.col-a { background: var(--si-bid-col-a); }
.tri-table .bidder-col.col-a.col-hd { background: var(--si-bid-col-a-hd); }
.tri-table .bidder-col.col-a.quote-cell { background: var(--si-bid-col-a-hi); border-bottom-color: var(--si-hair); }
.tri-table .bidder-col.col-b { background: var(--si-bid-col-b); }
.tri-table .bidder-col.col-b.col-hd { background: var(--si-bid-col-b-hd); }
.tri-table .bidder-col.col-b.quote-cell { background: var(--si-bid-col-b-hi); border-bottom-color: var(--si-hair); }
.tri-table .bidder-col.col-c { background: var(--si-bid-col-c); }
.tri-table .bidder-col.col-c.col-hd { background: var(--si-bid-col-c-hd); }
.tri-table .bidder-col.col-c.quote-cell { background: var(--si-bid-col-c-hi); border-bottom-color: var(--si-hair); }
.tri-table tbody tr:last-child .bidder-col { border-bottom-left-radius: var(--si-radius-sm); border-bottom-right-radius: var(--si-radius-sm); border-bottom: 0; }
.tri-table tbody tr:last-child th { border-bottom: 0; }

.quote-cell { padding-block: 14px; }
.quote-big { display: block; font-size: calc(21px * var(--si-fs)); font-weight: 700; line-height: 1.25; color: var(--si-ink-1); letter-spacing: -0.01em; }
.quote-big.warn { font-size: calc(19px * var(--si-fs)); color: var(--si-warn-ink); }
.quote-src { display: block; margin-top: 5px; font: var(--si-font-caption); }
.quote-reason { display: block; margin-top: 5px; font: var(--si-font-caption); color: var(--si-ink-3); }

th small, td small, .clause { display: block; }
.clause { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.quiet { color: var(--si-ink-3); }
.warn { color: var(--si-warn-ink); font-weight: 500; }
.danger { color: var(--si-danger-ink); }
.link { border: 0; padding: 0; background: none; color: var(--si-blue-ink); cursor: pointer; font: inherit; text-align: left; }
.link:hover { text-decoration: underline; }
.link.quiet { color: var(--si-ink-3); }
.link.warn { color: var(--si-warn-ink); font-weight: 600; }
.link:focus-visible, .scroll:focus-visible, summary:focus-visible { outline: 2px solid var(--si-focus); outline-offset: -2px; }

.focus-banner { display: flex; align-items: baseline; gap: 10px; padding: 10px 14px; border-radius: var(--si-radius-control); background: var(--si-zone-l); font: var(--si-font-meta); color: var(--si-ink-2); }
.focus-banner b { flex: none; color: var(--si-blue-ink); font-weight: 600; }

.drill { display: grid; gap: 8px; padding: 12px 14px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-control); background: var(--si-surface-1); }
.drill > header { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.drill > header h4 { font: var(--si-font-h4); color: var(--si-ink-1); }

.folds-box { margin-top: auto; display: flex; flex-direction: column; }
.fold-item { border-top: 1px solid var(--si-hair-faint); }
.fold-item summary { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 4px; cursor: pointer; font: var(--si-font-meta); color: var(--si-blue-ink); list-style: none; }
.fold-item summary::before { content: "›"; margin-inline-end: 6px; font-weight: 600; }
.fold-item[open] summary::before { content: "⌄"; }
.fold-item summary > span:first-child { margin-inline-end: auto; }
.fold-note { font: var(--si-font-caption); color: var(--si-ink-4); }
.fold-body { padding: 6px 0 12px; display: grid; gap: 8px; }

.plot { padding: 10px 12px 14px; }
.plot p, .pairs { font: var(--si-font-meta); color: var(--si-ink-3); }
.plot svg { display: block; width: 100%; max-width: 100%; }
.axis, .tick { stroke: var(--si-hair); }
.mean { stroke: var(--si-ink-3); stroke-dasharray: 4 4; }
.threshold { stroke: var(--si-warn); stroke-dasharray: 4 4; }
.plot text { fill: var(--si-ink-2); font: var(--si-font-caption); }
.plot circle { fill: var(--si-brand); }
.legend { display: flex; flex-wrap: wrap; gap: 8px 18px; margin-top: 4px; }
</style>
