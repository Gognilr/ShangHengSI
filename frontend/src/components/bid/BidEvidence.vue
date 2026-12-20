<script setup lang="ts">
import { computed, inject, ref, watch } from 'vue'
import { ChevronDown, ChevronUp } from '@lucide/vue'
import { bidGroupLabel, type BidFinding, type BidSignMark } from '@/api/bid'
import BidOriginalSides from './BidOriginalSides.vue'
import type { OriginalSource } from './reviewWorkspace'
import BidClauseSources from './BidClauseSources.vue'
import SimilarMap from './charts/SimilarMap.vue'
import BidPageShot from './BidPageShot.vue'
import { bidResultsKey, bidTypeLabel, entrySteps, findingSource, sameSpans, scopePlace, type EvidenceSide, type EvidenceStep } from './results'

// 证据栏（澄明 8.5 右栏）：单家的问题显示原件页图并框出命中处；两家之间的线索左右并排，相同处用琥珀色标出，右上角逐处翻看。
const props = defineProps<{ entry: BidFinding }>()
const emit=defineEmits<{tender:[];files:[id:string]}>()
const ctx = inject(bidResultsKey)!
const data = computed(() => ctx.data.value!)
const at = ref(0)

const kind = computed(() => props.entry.id.startsWith('cell:') ? 'cell' : props.entry.id.startsWith('sign:') ? 'sign' : 'item')
const kase = computed(() => props.entry.case_id ? data.value.conclusion.cases.find(c => c.id === props.entry.case_id) : undefined)
const item = computed(() => props.entry.item_id ? data.value.items.find(i => String(i.id) === String(props.entry.item_id)) : undefined)

watch(() => props.entry.id, () => { at.value = 0 })
const cellKeys = computed(() => {
  const [, rid, bidder] = props.entry.id.split(':')
  return kind.value === 'cell' && rid && bidder ? {rid,bidder} : undefined
})
const steps = computed<EvidenceStep[]>(() => {
  if (kind.value === 'sign') return (props.entry.places ?? []).slice(0, 1).map(p => ({ label: '签章页', sides: [{ bidderId: p.bidder_id, fileId: p.file_id, page: p.page, loc: p.loc }] }))
  if (kind.value === 'cell') return []
  return entrySteps(props.entry, data.value)
})
// A finding can span several rows/files. Bind only the explicitly recorded side; a numeric field
// or a summary is never promoted to quoted text. Cross-bidder comparisons keep their dedicated view.
const findingPair=computed(() => {
  if (kind.value !== 'item' || props.entry.kind === 'clue' || props.entry.bidder_ids.length!==1) return
  const bid=props.entry.bidder_ids[0]!, left:OriginalSource[]=[], right:OriginalSource[]=[]
  const seen=new Set<string>()
  function add(owner:string,s:OriginalSource){
    if (owner!=='tender' && owner!==bid) return
    if (!s.file_id && !s.file && !s.loc && !s.text) return
    const key=JSON.stringify([owner,s.file_id,s.file,s.page,s.loc,s.text]); if(seen.has(key)) return
    seen.add(key);(owner==='tender'?left:right).push({...s,renderable:!!s.file_id && !!ctx.renderable.value[s.file_id]})
  }
  for(const step of steps.value) for(const side of step.sides){
    const records=side.places?.length?side.places:[{file_id:side.fileId,file:side.file,page:side.page,loc:side.loc,excerpt:side.excerpt}]
    for(const [i,p] of records.entries()) add(side.bidderId,{...p,text:p.excerpt || (i===0?side.text:undefined)})
  }
  for(const row of item.value?.rows??[]) for(const [owner,places] of Object.entries(row.places??{})) for(const p of places) add(owner,{...p,text:p.excerpt})
  for(const p of props.entry.places??[]) if(!(p.bidder_id==='tender'?left:right).some(x=>x.file_id===p.file_id && x.page===p.page && x.loc===p.loc)) add(p.bidder_id,p)
  return {left,right,bidder:ctx.names.value[bid]??'本家投标人'}
})
const dateSources = computed(() => item.value?.type === 'opening_date_conflict' ? item.value.rows : null)
const step = computed(() => steps.value[Math.min(at.value, steps.value.length - 1)])
const title = computed(() => {
  if (kind.value === 'cell') return '条款与原文'
  if (kind.value === 'sign') return '签章页'
  if (props.entry.kind === 'clue') return props.entry.bidder_ids.length === 2 && props.entry.case_id ? props.entry.bidder_ids.map(id => ctx.shorts.value[id] || '未记录名称').join(' 与 ') : '项目参考'
  return item.value ? bidTypeLabel[item.value.type] ?? '原件页' : '原件页'
})
const requirement = computed(() => props.entry.requirement_id ? data.value.requirements.find(r => String(r.id) === String(props.entry.requirement_id)) : undefined)
const basis = computed(() => {
  const a = step.value?.article ?? props.entry.article
  if (!a) return ''
  return props.entry.category === '串通' || props.entry.category === '串标线索' ? `《招标投标法实施条例》第四十条${a}` : a.startsWith('第') ? `《招标投标法实施条例》${a}` : a
})
const normal = computed(() => [...new Set([step.value?.normal, ...(kase.value?.normal ?? []), item.value?.normal].filter((v): v is string => !!v))])
const sign = computed(() => {
  const p = props.entry.places?.[0]
  return p ? data.value.signing.find(s => s.file_id === p.file_id && (s.page ?? null) === (p.page ?? null)) : undefined
})
const marks: { value: BidSignMark; label: string }[] = [{ value: 'stamped', label: '已盖章' }, { value: 'missing', label: '缺章' }, { value: 'unclear', label: '看不清' }]
function where(fileId: string | null, page: number | null) { return (fileId ? ctx.fileNames.value[fileId] ?? '文件' : '文件') + (page ? ` · 第 ${page} 页` : '') }
function sidePlace(s: EvidenceSide) {
  return scopePlace({ file_id: s.fileId, file: s.file, page: s.page, loc: s.loc }, ctx.fileNames.value) || '未记录原件位置'
}
function canShow(fileId: string | null, page: number | null) { return !!fileId && !!page && !!ctx.renderable.value[fileId] }
/** 条款片段：\0 包住命中的那一段 */
function hitParts(text: string) { return text.split('\u0000').map((t, i) => [t, i === 1] as [string, boolean]) }
</script>

<template>
  <section class="ev si-card" aria-label="证据">
    <header class="ev-h">
      <b>证据 · {{ title }}</b>
      <template v-if="!dateSources && steps.length > 1">
        <span class="count num">第 {{ at + 1 }} / {{ steps.length }} 处</span>
        <span class="nav">
          <button type="button" class="ibtn" :disabled="at <= 0" aria-label="上一处" @click="at--"><ChevronUp :size="16" :stroke-width="1.75" /></button>
          <button type="button" class="ibtn" :disabled="at >= steps.length - 1" aria-label="下一处" @click="at++"><ChevronDown :size="16" :stroke-width="1.75" /></button>
        </span>
      </template>
    </header>

    <!-- 校对纸头部：第一行直接亮出具体差异/结论，不套重卡片、不放抢眼的独立大数字块 -->
    <header class="proof-head" :class="entry.level">
      <div class="proof-title-row">
        <span class="lv-dot" :class="entry.level" aria-hidden="true" />
        <h3 class="what-t" :class="entry.level">{{ entry.title }}</h3>
        <span v-if="!dateSources && step?.value" class="inline-val num">{{ step.value }}</span>
      </div>
      <div class="proof-meta">
        <span class="lv-text" :class="entry.level">{{ entry.level === 'severe' ? '红线线索' : entry.kind === 'clue' ? '跨家线索' : '人工核实' }}</span>
        <span v-if="entry.category">{{ entry.category }}</span>
        <span v-for="bid in entry.bidder_ids" :key="bid" class="who-inline">
          <template v-if="ctx.codes.value[bid]">{{ ctx.codes.value[bid] }} </template>{{ ctx.names.value[bid] || ctx.shorts.value[bid] || '未记录名称' }}
        </span>
      </div>
      <p v-if="!dateSources && !step?.value && step?.label && step.label !== entry.title && kind === 'item'" class="fact">{{ step.label }}</p>
    </header>

    <BidClauseSources v-if="cellKeys" :requirement-id="cellKeys.rid" :bidder-id="cellKeys.bidder" @tender="emit('tender')" @files="emit('files',$event)" />

    <BidOriginalSides v-if="findingPair" :tender="findingPair.left" :bid="findingPair.right" :bidder="findingPair.bidder" :bidder-id="entry.bidder_ids[0]" @tender="emit('tender')" @files="emit('files',$event)" />
    <template v-if="dateSources">
      <div class="dates"><article v-for="(r,i) in dateSources" :key="i">
        <span>{{ r.label }}</span><strong>{{ r.value }}</strong>
        <template v-if="r.places?.tender?.length"><p v-for="(p,k) in r.places.tender" :key="k">{{ scopePlace(p,ctx.fileNames.value) }}
          <button v-if="canShow(p.file_id,p.page)" type="button" class="link" @click="ctx.openPage(p.file_id!,p.page!,p.loc)">原件页</button>
          <q v-if="p.excerpt">{{ p.excerpt }}</q></p></template>
        <p v-else>{{ i === 0 ? '来源：任务填写值' : '未记录可定位的原文' }}</p>
      </article></div>
      <aside class="follow"><b>下一步</b><p>对照原文及正式补遗确认适用日期。核实前不以冲突日期判定证书失效，不自动修改任务。</p></aside>
    </template>
    <template v-else-if="step">

      <!-- 两段原文并排：相同处高亮 -->
      <div v-if="step.pair && !findingPair" class="pair">
        <article v-for="(s, i) in step.sides" :key="i" class="paper">
          <div class="paper-h"><span v-if="s.bidderId !== 'tender'" class="code">{{ ctx.codes.value[s.bidderId] }}</span><span class="nm" :title="ctx.names.value[s.bidderId]">{{ s.bidderId === 'tender' ? '招标原文' : ctx.shorts.value[s.bidderId] }}</span><span class="wh">{{ sidePlace(s) }}</span>
            <button v-if="canShow(s.fileId, s.page)" type="button" class="link" @click="ctx.openPage(s.fileId!, s.page!, s.loc)">原件页</button></div>
          <p class="paper-b"><template v-for="([t, same], k) in sameSpans(s.text ?? '', step.sides[1 - i]?.text ?? '')" :key="k"><mark v-if="same">{{ t }}</mark><template v-else>{{ t }}</template></template></p>
        </article>
      </div>

      <!-- 原件页：一家一列，两家并排 -->
      <div v-else-if="step.sides.length && !findingPair" class="cols" :class="{ two: step.sides.length > 1 }">
        <article v-for="(s, i) in step.sides" :key="i" class="col">
          <div class="paper-h"><span v-if="s.bidderId !== 'tender'" class="code">{{ ctx.codes.value[s.bidderId] }}</span><span class="nm" :title="ctx.names.value[s.bidderId]">{{ s.bidderId === 'tender' ? '招标原文' : ctx.shorts.value[s.bidderId] }}</span><span class="wh">{{ sidePlace(s) }}</span>
            <button v-if="canShow(s.fileId, s.page)" type="button" class="link" @click="ctx.openPage(s.fileId!, s.page!, s.loc)">原件页</button></div>
          <BidPageShot v-if="canShow(s.fileId, s.page)" :project-id="ctx.projectId" :file-id="s.fileId!" :page="s.page!" :loc="s.loc" :alt="where(s.fileId, s.page)" @zoom="ctx.openPage(s.fileId!, s.page!, s.loc)" />
          <p v-if="s.text" class="paper-b sheet"><template v-for="([t, hit], k) in hitParts(s.text)" :key="k"><mark v-if="hit">{{ t }}</mark><span v-else class="dim">{{ t }}</span></template></p>
          <p v-else-if="s.excerpt" class="paper-b sheet" :class="{ small: canShow(s.fileId, s.page) }">{{ s.excerpt }}</p>
          <p v-else-if="!s.prices && !canShow(s.fileId, s.page)" class="empty">{{ s.fileId || s.file || s.loc ? '请按上述来源核对原件，未记录可预览的原件页。' : '未记录本方原件位置，请人工核对。' }}</p>
        </article>
      </div>
      <div v-if="step.sides.some(s => s.prices?.length)" class="price-sides">
        <table v-for="s in step.sides" :key="s.bidderId" class="prices">
          <thead><tr><th>分项</th><th class="r">{{ ctx.shorts.value[s.bidderId] }}</th></tr></thead>
          <tbody><tr v-for="(p, i) in s.prices" :key="i">
            <td>{{ p.name }}<template v-if="p.place"><br><span class="wh">{{ scopePlace(p.place, ctx.fileNames.value) }}</span>
              <button v-if="p.place.file_id && p.place.page && ctx.renderable.value[p.place.file_id]" type="button" class="link" @click="ctx.openPage(p.place.file_id, p.place.page, p.place.loc)">原件页</button>
            </template></td>
            <td class="r num">{{ p.value }}</td>
          </tr></tbody>
        </table>
      </div>

      <table v-if="step.prices" class="prices">
        <thead><tr><th>分项</th><th v-for="s in step.sides.slice(0, 2)" :key="s.bidderId" class="r">{{ ctx.shorts.value[s.bidderId] }}</th></tr></thead>
        <tbody><tr v-for="(p, i) in step.prices" :key="i"><td>{{ p.name }}</td><td class="r num">{{ p.left }}</td><td class="r num">{{ p.right }}</td></tr></tbody>
      </table>
      <SimilarMap v-if="step.similar?.map?.segs.length" class="map" :map="step.similar.map" :a="step.similar.bidder_ids[0]!" :b="step.similar.bidder_ids[1]!" :labels="ctx.shorts.value" :file-names="ctx.fileNames.value" />
    </template>
    <p v-else-if="kind === 'item'" class="empty">这一条没有可显示的原件位置。</p>

    <!-- 签章页：在这里改标注 -->
    <div v-if="kind === 'sign' && sign" class="marks" role="radiogroup" :aria-label="`${sign.title} 的签章`">
      <span class="k">核对结果</span>
      <button v-for="m in marks" :key="m.value" type="button" role="radio" :aria-checked="sign.mark === m.value" :class="[m.value, { on: sign.mark === m.value }]" @click="ctx.markSigning([sign], sign.mark === m.value ? null : m.value)">{{ m.label }}</button>
    </div>

    <div v-if="entry.kind === 'clue'" class="focus-banner">
      <b>先核共同来源</b>
      <span>{{ normal.join('；') || '查两家是否引用同一招标范本、设备原厂公开白皮书或行业标准规范，不把相似当串通。' }}</span>
    </div>
    <div v-else-if="entry.next_action || requirement" class="focus-banner">
      <b>核实重点</b>
      <span>{{ entry.next_action || '先核对双方原件的起算口径与适用范围，确认是否与招标补遗一致后再决定是否列入拟澄清。' }}</span>
    </div>

    <div class="ev-folds">
      <details v-if="entry.kind === 'clue'" class="ev-fold-item">
        <summary>
          <span>查看比对范围与排除记录<template v-if="kase && (kase.baseline.sentences || kase.baseline.images)">（已剔除招标相同句 {{ kase.baseline.sentences ?? 0 }} 句、图片 {{ kase.baseline.images ?? 0 }} 张）</template></span>
          <span class="fold-note">相同措辞不等于串通</span>
        </summary>
        <div class="follow">
          <b>下一步</b><p>{{ entry.next_action || '逐一核对双方原件、引用位置与资料来源，不能单凭此线索认定串通。' }}</p>
          <footer class="src">
            <span class="src-item"><b>检查来源</b>{{ findingSource[entry.source] }}</span>
            <span v-if="basis" class="src-item"><b>法条依据</b>{{ basis }}</span>
          </footer>
        </div>
      </details>
      <details v-else class="ev-fold-item">
        <summary><span>查看完整依据</span><span class="fold-note">条款全文 · 规则来源</span></summary>
        <div class="follow">
          <p v-if="requirement" class="req"><b>{{ bidGroupLabel[requirement.group] }} · 第 {{ requirement.seq }} 条</b>：{{ requirement.text }}</p>
          <ul v-if="normal.length" class="normal"><li v-for="r in normal" :key="r">{{ r }}</li></ul>
          <footer class="src">
            <span class="src-item"><b>检查来源</b>{{ findingSource[entry.source] }}</span>
            <span v-if="basis" class="src-item"><b>法条依据</b>{{ basis }}</span>
          </footer>
        </div>
      </details>
    </div>
  </section>
</template>

<style scoped>
.dates { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,160px),1fr)); gap:10px; }
.dates article { min-width:0; border:1px solid var(--si-hair); border-radius:var(--si-radius-md); padding:12px; }
.dates span,.dates p { color:var(--si-ink-3); font:var(--si-font-caption); }
.dates p { margin:6px 0 0; overflow-wrap:anywhere; }
.dates strong { display:block; margin:4px 0; font:var(--si-font-h2); font-variant-numeric:tabular-nums; color:var(--si-ink-1); }
.dates .link { margin-left:6px; }
.dates q { display:block; margin:6px 0 0; color:var(--si-ink-2); }
.follow { margin-top:14px; padding-top:12px; border-top:1px solid var(--si-hair); }
.follow b { font:var(--si-font-label-sm); color:var(--si-ink-1); }
.follow p { margin:2px 0 8px; font:var(--si-font-meta); color:var(--si-ink-2); }
.ev { padding: 18px 20px 24px; min-width: 0; display: flex; flex-direction: column; gap: 14px; }
.ev-h { display: flex; align-items: center; gap: 10px; margin: 0; }
.ev-h b { font: var(--si-font-h3); color: var(--si-ink-1); }
.count { font: var(--si-font-label-sm); color: var(--si-ink-2); font-variant-numeric: tabular-nums; }
.nav { display: inline-flex; gap: 4px; margin-left: auto; }
.ibtn { display: grid; place-items: center; width: 30px; height: 30px; padding: 0; border: 1px solid var(--si-hair); border-radius: var(--si-radius-sm); background: var(--si-surface-1); color: var(--si-ink-2); cursor: pointer; transition: background-color var(--si-d2) var(--si-ease-out); }
.ibtn:hover:not(:disabled) { background: var(--si-hover-bg); color: var(--si-ink-1); }
.ibtn:active:not(:disabled) { transform: scale(.97); }
.ibtn:disabled { color: var(--si-ink-5); cursor: default; }
.proof-head {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 0 0 12px;
  border-bottom: 1px solid var(--si-hair);
}
.proof-title-row {
  display: flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
}
.lv-dot {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--si-warn);
  transform: translateY(-2px);
}
.lv-dot.severe { background: var(--si-danger); }
.what-t { margin: 0; font: var(--si-font-h2); color: var(--si-ink-1); overflow-wrap: anywhere; flex: 1; min-width: 0; }
.what-t.severe { color: var(--si-danger-ink); }
.inline-val { flex: none; font: var(--si-font-label); font-weight: 600; color: var(--si-ink-1); font-variant-numeric: tabular-nums; padding: 1px 8px; border-radius: var(--si-radius-tag); background: var(--si-surface-2); }
.proof-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 12px; font: var(--si-font-caption); color: var(--si-ink-3); }
.lv-text { font-weight: 600; color: var(--si-warn-ink); }
.lv-text.severe { color: var(--si-danger-ink); }
.who-inline { color: var(--si-ink-2); }
.clue-aside { margin-inline-start: auto; color: var(--si-ink-3); font-style: normal; }
.req-fold { margin-top: 2px; }
.req-fold summary { cursor: pointer; font: var(--si-font-caption); color: var(--si-ink-3); }
.req-fold summary:hover { color: var(--si-blue-ink); }
.req { margin: 6px 0 0; padding: 8px 12px; border-inline-start: 2px solid var(--si-hair-strong); background: var(--si-surface-2); font: var(--si-font-meta); color: var(--si-ink-2); overflow-wrap: anywhere; white-space: pre-wrap; }
.focus-banner { display: flex; align-items: baseline; gap: 10px; padding: 10px 14px; border-radius: var(--si-radius-control); background: var(--si-zone-l); font: var(--si-font-meta); color: var(--si-ink-2); }
.focus-banner b { flex: none; color: var(--si-blue-ink); font-weight: 600; }
.ev-folds { margin-top: 4px; display: flex; flex-direction: column; }
.ev-fold-item { border-top: 1px solid var(--si-hair-faint); }
.ev-fold-item summary { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 2px; cursor: pointer; font: var(--si-font-meta); color: var(--si-blue-ink); list-style: none; }
.ev-fold-item summary::before { content: "›"; margin-inline-end: 6px; font-weight: 600; }
.ev-fold-item[open] summary::before { content: "⌄"; }
.ev-fold-item summary > span:first-child { margin-inline-end: auto; }
.fold-note { font: var(--si-font-caption); color: var(--si-ink-4); }
.src-fold, .clue-more { border-top: 1px solid var(--si-hair-faint); padding-top: 6px; }
.src {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 24px;
  margin-top: 6px;
  padding: 8px 12px;
  border-radius: var(--si-radius-sm);
  background: var(--si-surface-2);
  font: var(--si-font-meta);
  color: var(--si-ink-2);
}
.src-item { display: inline-flex; align-items: baseline; gap: 8px; }
.src-item b { font: var(--si-font-badge); color: var(--si-ink-4); }
.basis { margin: 0; font: var(--si-font-meta); color: var(--si-ink-2); overflow-wrap: anywhere; white-space: pre-wrap; }
.k { display: inline-block; margin-right: 8px; font: var(--si-font-badge); color: var(--si-ink-4); }
.verdict { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 10px; margin-bottom: 14px; font: var(--si-font-body); color: var(--si-ink-1); }
.reason { flex-basis: 100%; margin: 0; font: var(--si-font-meta); color: var(--si-ink-2); white-space: pre-wrap; }
.warn { font: var(--si-font-meta); color: var(--si-warn-ink); }
.fact { margin: 0 0 8px; font: var(--si-font-label); color: var(--si-ink-2); }
.same { margin: 0 0 10px; font: var(--si-font-body); color: var(--si-ink-1); overflow-wrap: anywhere; }
mark { background: color-mix(in srgb, var(--si-warn) 26%, transparent); color: inherit; border-radius: 2px; box-shadow: inset 0 -2px 0 var(--si-warn); }
.pair, .cols { display: grid; grid-template-columns: minmax(0, 1fr); gap: 16px; padding: 0; background: transparent; }
.pair, .cols.two { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.price-sides { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
@media (max-width: 680px) {
  .pair, .cols.two, .price-sides { grid-template-columns: minmax(0, 1fr); }
}
.paper { background: var(--si-paper); border: 1px solid var(--si-hair); border-top: 2px solid var(--si-brand-2); border-radius: var(--si-radius-control); overflow: hidden; min-width: 0; }
.col { display: flex; flex-direction: column; gap: 8px; min-width: 0; }
.paper-h { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; min-width: 0; padding: 8px 12px; font: var(--si-font-caption); color: var(--si-ink-3); }
.paper .paper-h { border-bottom: 1px solid var(--si-hair-faint); }
.col .paper-h { padding: 0 2px; }
.code { flex: none; display: grid; place-items: center; width: 22px; height: 22px; border-radius: var(--si-radius-tag); background: var(--si-m-bid-soft); color: var(--si-m-bid); font: var(--si-font-code-sm); font-weight: 600; }
.nm { flex: none; font: var(--si-font-label-sm); color: var(--si-ink-1); }
.wh { min-width: 0; overflow-wrap: anywhere; }
.link { flex: none; margin-left: auto; padding: 0; border: 0; background: none; font: var(--si-font-caption); color: var(--si-blue-ink); cursor: pointer; }
.link:hover { text-decoration: underline; }
.paper-b { margin: 0; padding: 14px 16px; font: var(--si-font-body); line-height: 1.85; color: var(--si-paper-ink); white-space: pre-wrap; overflow-wrap: anywhere; max-height: 420px; overflow: auto; }
.sheet { background: var(--si-paper); border-radius: var(--si-radius-tag); box-shadow: var(--si-paper-shadow); }
.sheet.small { padding: 10px 12px; font: var(--si-font-meta); color: var(--si-paper-ink); }
.dim { color: var(--si-paper-ink-2); }
.empty { margin: 8px 0; font: var(--si-font-meta); color: var(--si-ink-3); }
.err { margin: 0 0 12px; font: var(--si-font-meta); color: var(--si-danger-ink); }
.prices { width: 100%; margin-top: 12px; border-collapse: collapse; font: var(--si-font-meta); color: var(--si-ink-2); }
.prices th, .prices td { padding: 6px 12px 6px 0; border-bottom: 1px solid var(--si-hair-faint); text-align: left; font-weight: 400; }
.prices th { color: var(--si-ink-3); }
.prices .r { text-align: right; }
.map { margin-top: 14px; }
.marks { display: flex; align-items: center; gap: 0; margin-top: 14px; }
.marks .k { margin-right: 12px; }
.marks button { padding: 5px 12px; border: 1px solid var(--si-hair-strong); background: var(--si-surface-1); font: var(--si-font-label-sm); color: var(--si-ink-3); cursor: pointer; }
.marks button + button { border-left: 0; }
.marks button:nth-of-type(1) { border-radius: 8px 0 0 8px; }
.marks button:last-child { border-radius: 0 8px 8px 0; }
.marks button.on { color: var(--si-ink-1); font-weight: 600; background: var(--si-surface-2); }
.marks button.missing.on { color: var(--si-danger-ink); background: var(--si-danger-soft); }
.marks button.unclear.on { color: var(--si-warn-ink); background: var(--si-warn-soft); }
.note { display: flex; align-items: center; gap: 6px; margin: 12px 0 0; font: var(--si-font-caption); color: var(--si-ink-3); }
.fold { display: inline-flex; align-items: center; gap: 4px; margin-top: 10px; padding: 0; border: 0; background: none; font: var(--si-font-meta); color: var(--si-ink-3); cursor: pointer; }
.fold:hover { color: var(--si-ink-1); }
.fold svg { transition: transform var(--si-d2) var(--si-ease-out); }
.fold .turned { transform: rotate(90deg); }
.normal { margin: 6px 0 0; padding-left: 18px; font: var(--si-font-meta); color: var(--si-ink-2); }
</style>
