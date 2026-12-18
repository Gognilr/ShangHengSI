<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessageBox } from 'element-plus'
import { bidApi, type BidProject, type BidSigning, type BidSignMark } from '@/api/bid'
import BidSigningMark from './BidSigningMark.vue'
import { bidResultsKey } from './results'
import { workdeskKey } from './workdeskKeys'
import { buildSignSlots, pageRedHint, signPageKey as key, type SealHint } from './signingSlots'

const props=defineProps<{project:BidProject;bidder:string;nextPending?:number;active?:boolean}>()
const ctx=inject(bidResultsKey)!
const root=ref<HTMLElement>(), cropped=ref(false), hideConditional=ref(false), noRedFirst=ref(false), pendingOnly=ref(false)
const activeKey=ref(''), busy=ref(false), status=ref(''), positions=ref<Record<string,number>>({})
const red=ref<Record<string,SealHint|null>>({}), undo=ref<{task:string;keys:string[]}|null>(null)
let live=true
const all=computed(()=>ctx.data.value?.signing??[])
const bidders=computed(()=>props.project.bidders.filter(b=>!props.bidder || b.id===props.bidder))
const slots=computed(()=>buildSignSlots(ctx.data.value?.requirements??[],all.value))
const displayed=computed(()=>slots.value.filter(s=>(!hideConditional.value || !s.conditional)
  && (!pendingOnly.value || s.signing.some(p=>p.mark==null) || (s.tender && !s.conditional && bidders.value.some(b=>!s.signing.some(p=>p.bidder_id===b.id))))))
const flat=computed(()=>bidders.value.flatMap(b=>all.value.filter(p=>p.bidder_id===b.id &&
  displayed.value.some(r=>r.signing.some(s=>key(s)===key(p))) && (!pendingOnly.value||p.mark==null))))
const active=computed(()=>flat.value.find(s=>key(s)===activeKey.value))
const activeSlot=computed(()=>slots.value.find(r=>r.signing.some(p=>key(p)===activeKey.value)))
const cellKey=(slot:string,id:string)=>JSON.stringify([slot,id])
// 表头每家一行状态：先看出哪家还差什么
const tallies=computed(()=>Object.fromEntries(bidders.value.map(b=>{
  const pages=all.value.filter(p=>p.bidder_id===b.id)
  const absent=slots.value.filter(s=>s.tender&&!s.conditional&&!s.signing.some(p=>p.bidder_id===b.id)).length
  return [b.id,{todo:pages.filter(p=>p.mark==null).length,missing:pages.filter(p=>p.mark==='missing').length,absent}]
})))
const tally=(id:string)=>tallies.value[id]??{todo:0,missing:0,absent:0}
function fullCell(slot:typeof displayed.value[number],bid:string){
  const id=cellKey(slot.id,bid)
  const pages=slot.signing.filter(s=>s.bidder_id===bid && (!pendingOnly.value || s.mark==null))
  const ordered=noRedFirst.value ? [...pages].sort((a,b)=>Number(!!red.value[key(a)])-Number(!!red.value[key(b)])) : pages
  const n=Math.min(positions.value[id]??0,Math.max(0,ordered.length-1))
  return {id,pages:ordered,n,page:ordered[n]}
}
function canPreview(s:BidSigning){return s.renderable&&Boolean(s.page)&&!!ctx.renderable.value[s.file_id]}
function url(s:BidSigning) {return bidApi.pageUrl(ctx.projectId,s.file_id,s.page!,520)}
function show(s:BidSigning){if(canPreview(s))ctx.openPage(s.file_id,s.page!,s.loc)}
function readImage(img:HTMLImageElement,s:BidSigning){
  try {red.value[key(s)]=pageRedHint(img)} catch {red.value[key(s)]=null}
}
function imageFailed(event:Event,s:BidSigning){
  red.value[key(s)]=null
  ;(event.target as HTMLImageElement).hidden=true
}
async function scan(s:BidSigning){
  if(Object.hasOwn(red.value,key(s))) return red.value[key(s)]
  const task=ctx.projectId
  return new Promise<SealHint|null>(resolve=>{
    const img=new Image()
    img.onload=()=>{if(live&&task===ctx.projectId)readImage(img,s);resolve(red.value[key(s)]??null)}
    img.onerror=()=>resolve(null)
    img.src=url(s)
  })
}
async function select(s?:BidSigning,focus=false){
  if(!s)return
  activeKey.value=key(s)
  const row=slots.value.find(r=>r.signing.some(p=>key(p)===key(s)))
  if(row){
    const c=fullCell(row,s.bidder_id)
    const n=c.pages.findIndex(p=>key(p)===key(s))
    if(n>=0)positions.value[c.id]=n
  }
  if(focus){await nextTick();const card=root.value?.querySelector<HTMLElement>('.picked');card?.scrollIntoView({block:'nearest'});card?.focus({preventScroll:true})}
}
watch(flat,list=>{if(!active.value)void select(list[0])},{immediate:true})
watch(()=>props.nextPending,async value=>{
  if(!value)return
  const p=flat.value.find(p=>p.mark==null)
  if(p){void select(p,true);return}
  await nextTick()
  const slot=root.value?.querySelector<HTMLElement>('.empty.required')
  slot?.scrollIntoView({block:'nearest'});slot?.focus({preventScroll:true})
},{immediate:true})
watch(()=>props.project.id,()=>{undo.value=null;red.value={};positions.value={};status.value=''})
function step(cell:ReturnType<typeof fullCell>,delta:number){const p=cell.pages[cell.n+delta];if(p)void select(p)}
async function mark(s:BidSigning,next:BidSignMark){
  if(busy.value)return
  const desired=s.mark===next?null:next
  busy.value=true
  try{
    const saved=await ctx.markSigning([s],desired)
    if(saved && undo.value)undo.value={...undo.value,keys:undo.value.keys.filter(k=>k!==key(s))}
    if(saved&&desired)void select(flat.value.slice(flat.value.findIndex(p=>key(p)===key(s))+1).find(p=>p.mark==null),true)
  }finally{busy.value=false}
}
async function markAll(id:string){
  if(busy.value)return
  const task=ctx.projectId
  const slot=activeSlot.value
  if(!slot || active.value?.bidder_id!==id)return
  const initial=slot.signing.filter(s=>s.bidder_id===id&&s.mark==null&&canPreview(s))
  if(!initial.length)return
  busy.value=true;status.value='正在核对可预览页的红色提示…'
  try{
    for(let i=0;i<initial.length;i+=4){
      await Promise.all(initial.slice(i,i+4).map(scan))
      if(!live||ctx.projectId!==task)return
    }
    const candidates=initial.filter(s=>!!red.value[key(s)])
    if(!candidates.length){status.value='无带可靠红色提示的待标页：未写入任何标注。';return}
    await ElMessageBox.confirm(
      '槽位「'+slot.title+'」仅纳入 '+candidates.length+' 页可预览、有红色提示的待标页。红色提示不代表公章；请确认已在原件逐页核对。空槽、无法预览及无提示的页会跳过。',
      '确认本家签章标注',{confirmButtonText:'已逐页核对并标注',cancelButtonText:'取消',closeOnClickModal:false,type:'warning'})
    if(!live||ctx.projectId!==task)return
    const newest=(await bidApi.check(task)).signing
    if(!live||ctx.projectId!==task)return
    const ids=new Set(candidates.map(key)), fresh=newest.filter(s=>ids.has(key(s))&&s.bidder_id===id&&s.mark==null&&canPreview(s))
    const actual=all.value.filter(s=>fresh.some(p=>key(p)===key(s))&&s.mark==null)
    if(actual.length!==ids.size){status.value='待标页已有变化，请重新核对。';return}
    if(await ctx.markSigning(actual,'stamped',true)){
      undo.value={task,keys:actual.map(key)}
      status.value='已标注 '+actual.length+' 页；其余保留原状态。'
    }else status.value='没有确认批量标注已保存，请重新查看。'
  } catch {status.value='未完成批量标注，请检查当前状态。'}
  finally{busy.value=false}
}
async function undoBatch(){
  const record=undo.value
  if(!record||busy.value||!record.keys.length || record.task!==ctx.projectId)return
  busy.value=true
  try {
    const current=(await bidApi.check(record.task)).signing
    if(!live||record.task!==ctx.projectId)return
    const ids=new Set(record.keys)
    const unchanged=current.filter(s=>ids.has(key(s))&&s.mark==='stamped')
    const actual=all.value.filter(s=>unchanged.some(p=>key(p)===key(s))&&s.mark==='stamped')
    const ok=!actual.length || await ctx.markSigning(actual,null,true)
    if(ok){undo.value=null;status.value='已撤销本次 '+actual.length+' 页，未覆盖后续标注。'}
    else status.value='撤销未确认保存，请重试。'
  }catch{status.value='撤销失败，请重试。'}
  finally{busy.value=false}
}
function keys(e:KeyboardEvent){
  if(props.active===false || !workdeskKey(e)||!root.value?.getClientRects().length||busy.value)return
  const k=e.key.toLowerCase()
  const delta=['arrowleft','k'].includes(k)?-1:['arrowright','j'].includes(k)?1:0
  if(delta&&flat.value.length){e.preventDefault();const i=flat.value.findIndex(s=>key(s)===activeKey.value);void select(flat.value[Math.max(0,Math.min(i+delta,flat.value.length-1))],true);return}
  if(k==='l'&&!e.repeat){e.preventDefault();cropped.value=!cropped.value;return}
  if(!active.value||e.repeat)return
  const marks:Record<string,BidSignMark>={1:'stamped',2:'missing',3:'unclear'}
  if(k in marks){e.preventDefault();void mark(active.value,marks[k]!);return}
  if(k===' '&&!(e.target instanceof Element && root.value.contains(e.target) && e.target.closest('button,a'))&&canPreview(active.value)){e.preventDefault();show(active.value)}
}
onMounted(()=>window.addEventListener('keydown',keys))
onBeforeUnmount(()=>{live=false;window.removeEventListener('keydown',keys)})
</script>
<template>
  <section ref="root" class="wall si-card" aria-label="签章与证照快审">
    <header class="tools">
      <span class="tools-k">显示</span>
      <button type="button" :aria-pressed="pendingOnly" @click="pendingOnly=!pendingOnly">仅看待标</button>
      <button type="button" :aria-pressed="cropped" @click="cropped=!cropped">只看落款区<kbd>L</kbd></button>
      <button type="button" :aria-pressed="hideConditional" @click="hideConditional=!hideConditional">隐藏条件性模板页</button>
      <label><input v-model="noRedFirst" type="checkbox">未检出红色提示排前（仅辅助）</label>
    </header>
    <p v-if="status" class="hint status" role="status">{{ status }} <button v-if="undo?.keys.length" type="button" :disabled="busy" @click="undoBatch">撤销批量盖章</button></p>
    <div v-if="displayed.length" class="sign-scroll" tabindex="0" role="region" aria-label="动态签章槽位矩阵">
      <table>
        <thead><tr><th scope="col">格式页</th><th v-for="b in bidders" :key="b.id" scope="col">
          <div class="bh">
            <span class="bcode">{{ b.code.replace(/[（）()]/g, '') }}</span>
            <span class="bn">{{ b.short||b.name }}</span>
          </div>
          <div class="bs">
            <span v-if="tally(b.id).todo" class="pill warn">待标 {{ tally(b.id).todo }}</span>
            <span v-if="tally(b.id).missing" class="pill danger">缺章 {{ tally(b.id).missing }}</span>
            <span v-if="tally(b.id).absent" class="pill muted">未定位 {{ tally(b.id).absent }}</span>
            <span v-if="!tally(b.id).todo && !tally(b.id).missing && !tally(b.id).absent" class="pill ok">✓ 已标完</span>
          </div>
          <button v-if="active?.bidder_id===b.id && activeSlot?.signing.some(p=>p.bidder_id===b.id&&p.mark===null&&canPreview(p))" type="button" class="batch" :aria-label="'本家有红色提示页批量标注：'+b.code" :disabled="busy" @click="markAll(b.id)">本槽红章页批量标已盖章</button>
        </th></tr></thead>
        <tbody><tr v-for="row in displayed" :key="row.id"><th scope="row">{{ row.title }}<small v-if="row.conditional || row.tender">{{ row.conditional?'条件性模板':'招标文件要求' }}</small></th>
          <td v-for="b in bidders" :key="b.id">
            <template v-for="c in [fullCell(row,b.id)]" :key="c.id">
              <article v-if="c.page" tabindex="-1" :class="{picked:activeKey===key(c.page),cropped,missing:c.page.mark==='missing'}" @focusin.self="select(c.page)">
                <div class="card-head"><strong>{{ c.page.title }}</strong><span v-if="c.pages.length>1" class="stepper">
                  <button type="button" :disabled="c.n===0" :aria-label="row.title+'上一页'" @click="step(c,-1)">‹</button>
                  <span>{{c.n+1}}/{{c.pages.length}}</span><button type="button" :disabled="c.n+1>=c.pages.length" :aria-label="row.title+'下一页'" @click="step(c,1)">›</button>
                </span></div>
                <button v-if="canPreview(c.page)" type="button" class="preview" :aria-label="c.page.file+' 第 '+c.page.page+' 页原件'" @click="select(c.page);show(c.page)">
                  <span>无法显示页图时请核对原件</span>
                  <img :key="key(c.page)" :src="url(c.page)" :alt="c.page.file+' 第 '+c.page.page+' 页'" loading="lazy"
                    :style="cropped&&red[key(c.page)]?{'transform-origin':red[key(c.page)]!.x+'% '+red[key(c.page)]!.y+'%',transform:'scale(1.8)'}:undefined"
                    @load="event=>readImage(event.target as HTMLImageElement,c.page!)" @error="event=>imageFailed(event,c.page!)">
                </button>
                <p v-else>该格式无可预览页图，需查阅原件。</p>
                <small>{{ c.page.file }}<template v-if="c.page.page"> · 第 {{ c.page.page }} 页</template></small>
                <small v-if="cropped">{{ red[key(c.page)]?'按可见红色位置放大':'无可靠锚点，保持整页' }}</small>
                <small v-if="row.title.includes('授权委托书')">主体签署证明已定位。<template v-if="!c.pages.some(p=>p.title.includes('授权'))">若为法人亲签无须授权书。</template></small>
                <BidSigningMark :entry="c.page" :disabled="busy" managed @request="mark(c.page!,$event)"/>
              </article>
              <div v-else class="empty" tabindex="-1" :class="{required:row.tender&&!row.conditional&&!row.signing.some(p=>p.bidder_id===b.id)}">
                <i v-if="row.tender&&!row.conditional&&!row.signing.some(p=>p.bidder_id===b.id)" class="dot warn" aria-hidden="true" />{{ row.conditional?'未定位（按需提供）':row.signing.some(p=>p.bidder_id===b.id)?'该槽已标注':row.tender?'应核实：未定位所需页':'其余 '+new Set(row.signing.map(p=>p.bidder_id)).size+' 家有此页，本家未定位' }}
              </div>
            </template>
          </td>
        </tr></tbody>
      </table>
    </div>
    <p v-else class="hint">当前范围未记录可用签章槽位，请结合原件核对。</p>
    <p class="hint foot">按招标格式页标题与各家实际定位页建槽。仅记录人工核对，不依据颜色判定公章。批量只写入当前选中槽位<template v-if="activeSlot">「{{ activeSlot.title }}」</template>。</p>
  </section>
</template>
<style scoped>
.wall{min-width:0;display:flex;flex-direction:column;gap:0;overflow:hidden;background:var(--si-bg-canvas);}
.tools,.card-head,.stepper {display:flex;align-items:center;gap:6px;flex-wrap:wrap;}
.tools {padding:9px 14px;background:var(--si-surface-1);border-bottom:1px solid var(--si-hair);}
.tools-k {font:var(--si-font-badge);color:var(--si-ink-4);margin-inline-end:2px;}
.tools label {margin-inline-start:auto;color:var(--si-ink-3);font:var(--si-font-meta);}
kbd{margin-inline-start:4px;padding:0 4px;border:1px solid var(--si-hair);border-radius:4px;font:var(--si-font-badge);color:var(--si-ink-3);}
h3,p {margin:0;}
button {padding:4px 9px;border:1px solid var(--si-hair);border-radius:var(--si-radius-sm);background:var(--si-surface-1);color:var(--si-ink-2);cursor:pointer;font:var(--si-font-meta);}
button:hover:not(:disabled){background:var(--si-surface-2);}
button[aria-pressed=true]{background:var(--si-blue-tint);border-color:var(--si-brand);color:var(--si-blue-ink);font-weight:600;}
button:disabled{color:var(--si-ink-4);cursor:default;} button:focus-visible,.sign-scroll:focus-visible{outline:2px solid var(--si-focus);outline-offset:-2px;}
.hint{color:var(--si-ink-3);font:var(--si-font-caption);padding:8px 14px;} .status{background:var(--si-blue-tint);color:var(--si-blue-ink);}
.hint.foot{flex:none;background:var(--si-surface-1);border-top:1px solid var(--si-hair);}
.sign-scroll{flex:1 1 auto;min-height:0;max-width:100%;overflow:auto;}
table{width:100%;border-spacing:0;font:var(--si-font-meta);}
th,td{min-width:210px;padding:12px;border-bottom:1px solid var(--si-hair);vertical-align:top;text-align:start;}
th{background:var(--si-surface-1);font:var(--si-font-h4);color:var(--si-ink-1);}
tbody th{background:var(--si-surface-1);border-inline-end:1px solid var(--si-hair-faint);}
tbody th small{display:inline-block;margin-top:6px;padding:1px 6px;border-radius:var(--si-radius-tag);background:var(--si-surface-2);color:var(--si-ink-3);font:var(--si-font-badge);font-weight:400;}
thead th{position:sticky;top:0;z-index:2;border-bottom:1px solid var(--si-hair);box-shadow:0 1px 0 var(--si-hair);}
thead th:first-child, tbody th{position:sticky;left:0;z-index:1;min-width:150px;width:170px;}
thead th:first-child{z-index:3;color:var(--si-ink-3);font:var(--si-font-badge);vertical-align:middle;}
.bh{display:flex;align-items:center;gap:7px;}
.bcode{display:grid;place-items:center;width:22px;height:22px;border-radius:var(--si-radius-tag);background:var(--si-m-bid-soft);color:var(--si-m-bid);font:var(--si-font-badge);font-weight:600;flex:none;}
.bn{font:var(--si-font-h4);color:var(--si-ink-1);}
.bs{display:flex;flex-wrap:wrap;gap:5px;margin-top:6px;}
.pill{padding:1px 7px;border-radius:var(--si-radius-badge);font:var(--si-font-badge);font-weight:500;}
.pill.warn{background:var(--si-warn-soft);color:var(--si-warn-ink);}
.pill.danger{background:var(--si-danger-soft);color:var(--si-danger-ink);}
.pill.ok{background:var(--si-ok-soft);color:var(--si-ok-ink);}
.pill.muted{background:var(--si-surface-2);color:var(--si-ink-3);}
.batch{display:inline-block;margin-top:7px;border-color:var(--si-brand-line);background:var(--si-blue-tint);color:var(--si-blue-ink);font:var(--si-font-badge);font-weight:600;}
.dot{flex:none;display:inline-block;width:6px;height:6px;border-radius:50%;margin-inline-end:5px;vertical-align:middle;} .dot.warn{background:var(--si-warn);}
article{padding:11px;border:1px solid var(--si-hair);border-radius:var(--si-radius-card);display:grid;gap:8px;background:var(--si-surface-1);box-shadow:var(--si-shadow-1);transition:border-color .14s ease, box-shadow .14s ease;}
article.picked{border-color:var(--si-brand);box-shadow:0 0 0 2px var(--si-brand-line), var(--si-shadow-1);}
article.missing{border-color:var(--si-danger);}
.card-head{justify-content:space-between;} .card-head strong{font:var(--si-font-label);font-weight:600;color:var(--si-ink-1);} .stepper{font-variant-numeric:tabular-nums;font:var(--si-font-badge);color:var(--si-ink-3);}
.stepper button{padding:1px 7px;}
.preview{position:relative;min-height:168px;height:168px;width:100%;overflow:hidden;border-radius:var(--si-radius-sm);background:var(--si-sunken);padding:6px;border:1px solid var(--si-hair-faint);}
article.picked .preview{height:230px;}
.preview span{color:var(--si-ink-3);font:var(--si-font-badge);}
.preview img{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;background:var(--si-paper);}
.preview img[hidden]{display:none;}
small{display:block;color:var(--si-ink-3);font:var(--si-font-badge);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
.empty{padding:12px 10px;color:var(--si-ink-4);font:var(--si-font-badge);}
.empty.required{padding:12px 14px;border:1px dashed var(--si-warn-line);border-radius:var(--si-radius-control);background:var(--si-warn-soft);color:var(--si-warn-ink);font:var(--si-font-label-sm);}
</style>
