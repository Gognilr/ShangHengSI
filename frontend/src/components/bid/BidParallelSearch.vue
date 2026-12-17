<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useAuthStore } from '@/stores/auth'
import { Search, X } from '@lucide/vue'
import { bidApi, type BidSearchMatch, type BidSearchResult } from '@/api/bid'
import { bidResultsKey } from './results'
import { workdeskKey } from './workdeskKeys'

const props = defineProps<{ dismiss: number }>()
const emit = defineEmits<{ visible: [value: boolean] }>()
const ctx = inject(bidResultsKey)!
const auth=useAuthStore()
const presetOpen=ref(false), copyNote=ref('')
const presets=['交付期','投标有效期','技术偏离','授权委托书']
function pick(q:string){term.value=q;presetOpen.value=false;input.value?.focus();void submit()}
async function copyComparison(){
  if(!auth.can('use.export')||!result.value)return
  const groups=result.value.groups
  const lines=groups.flatMap(g=>[g.bidder_id?g.name:'招标依据',...g.matches.map(m=>
    [m.file,m.page?'第 '+m.page+' 页':m.loc,m.excerpt+(m.low_ocr?'（识读置信度低）':'')].join(' · ')),...(g.matches.length?[]:['本次展示无原文摘录'])])
  try{await navigator.clipboard.writeText(lines.join('\n'));copyNote.value='已复制本次展示的对照摘录。'}
  catch{copyNote.value='浏览器未允许写入剪贴板，可手动选择文字。'}
}
const term = ref(''), result = ref<BidSearchResult>(), busy = ref(false), error = ref('')
const active = computed(() => busy.value || !!error.value || !!result.value)
watch(active, value => emit('visible', value))
watch(() => props.dismiss, () => clear(false))
const input = ref<HTMLInputElement>(), panel = ref<HTMLElement>(), focused = ref<BidSearchMatch>()
let epoch = 0
const total = computed(() => result.value?.groups.reduce((n,g) => n + g.total, 0) ?? 0)
function parts(row: BidSearchMatch) {
  // 标记后端原文的 Unicode 码点，不以归一化结果代替证据。
  const c = Array.from(row.excerpt)
  return [c.slice(0,row.match_start).join(''), c.slice(row.match_start,row.match_end).join(''), c.slice(row.match_end).join('')]
}
function leavePreset(event: FocusEvent){
  if (!(event.relatedTarget instanceof Node) || !(event.currentTarget as HTMLElement).contains(event.relatedTarget)) presetOpen.value=false
}
function clear(refocus = true) {
  epoch++; presetOpen.value=false;copyNote.value='';term.value = ''; result.value = undefined; busy.value = false; focused.value = undefined; error.value = ''
  if (refocus) input.value?.focus({preventScroll:true})
}
watch(() => ctx.projectId, () => clear(false))
async function submit() {
  const q = term.value.trim()
  if (!q || busy.value) return
  const id = ctx.projectId, run = ++epoch
  presetOpen.value=false;copyNote.value='';busy.value = true; error.value = ''; result.value = undefined; focused.value = undefined
  try {
    const data = await bidApi.search(id, q)
    if (run !== epoch || id !== ctx.projectId) return
    result.value = data
    await nextTick()
    panel.value?.focus({preventScroll:true})
  } catch {
    if (run === epoch) error.value = '检索失败，请重试。'
  } finally { if (run === epoch) busy.value = false }
}
function open(row: BidSearchMatch) {
  if (row.renderable && row.page && ctx.renderable.value[row.file_id]) ctx.openPage(row.file_id,row.page,row.loc)
  else focused.value = row
}
function keys(e: KeyboardEvent) {
  if (e.key === '/' && workdeskKey(e)) { e.preventDefault(); input.value?.focus() }
  if (e.key === 'Escape' && workdeskKey(e) && (e.target === document.body || (e.target instanceof Node && panel.value?.contains(e.target)))) clear()
}
onMounted(() => window.addEventListener('keydown',keys))
onBeforeUnmount(() => { epoch++; emit('visible',false); window.removeEventListener('keydown',keys) })
</script>

<template>
  <form class="lookup" role="search" aria-label="全项目原件快搜" @submit.prevent="submit" @focusout="leavePreset">
    <Search :size="15" aria-hidden="true" />
    <input ref="input" v-model="term" maxlength="60" aria-label="全项目原件关键词" placeholder="搜原件（/）" @focus="presetOpen = !term" @keydown.esc.stop.prevent="clear()">
    <button type="submit" :disabled="!term.trim() || busy">{{ busy ? '检索中' : '检索' }}</button>
    <div v-if="presetOpen && !term" class="presets" aria-label="原件常用检索词">
      <button v-for="q in presets" :key="q" type="button" @mousedown.prevent @click="pick(q)">{{q}}</button>
    </div>
  </form>
  <Teleport to="#bid-original-search-results" defer>
    <section v-if="busy || error" class="hits si-card lookup-feedback" aria-label="原件检索状态">
      <p v-if="error" class="error" role="alert">{{ error }}</p><p v-else role="status">正在检索原件…</p>
      <button type="button" class="close" @click="clear()">返回核查</button>
    </section>
    <section v-if="result" ref="panel" tabindex="-1" class="hits si-card" aria-label="全项目原件检索结果">
      <header><div><h3>原件并行对照</h3><p role="status">本次命中 {{ total }} 次 · 每组最多展示前 5 处</p></div>
        <div class="search-actions"><button type="button" class="close" :disabled="!auth.can('use.export') || !total" @click="copyComparison">复制对照摘录</button>
        <button type="button" class="close" aria-label="清空原件检索" @click="clear()"><X :size="16" />退出检索</button></div>
      </header><p v-if="copyNote" role="status">{{ copyNote }}</p>
      <div class="scroll" role="region" aria-label="招标文件与投标原件并行检索" tabindex="0">
        <div class="groups">
          <article v-for="g in result.groups" :key="g.bidder_id ?? 'tender'">
            <h4>{{ g.bidder_id ? (ctx.codes.value[g.bidder_id] ? ctx.codes.value[g.bidder_id] + ' ' : '') + g.name : '招标文件命中' }}</h4>
            <small>{{ g.total }} 次命中</small>
            <p v-if="!g.total">已读材料未检索到该词（未覆盖页除外）。</p>
            <button v-for="(row,i) in g.matches" :key="i" class="hit" type="button" @click="open(row)">
              <b>{{ row.file }}<template v-if="row.page"> · 第 {{ row.page }} 页</template></b>
              <small v-if="row.low_ocr" class="warn">低置信识读，核对原件</small>
              <span>{{ parts(row)[0] }}<mark>{{ parts(row)[1] }}</mark>{{ parts(row)[2] }}</span>
            </button>
          </article>
        </div>
      </div>
      <section v-if="focused" class="excerpt" aria-label="原件摘录详情">
        <h4>{{ focused.file }} · {{ focused.loc }}</h4>
        <p>{{ parts(focused)[0] }}<mark>{{ parts(focused)[1] }}</mark>{{ parts(focused)[2] }}</p>
        <small>该处无可用页图，仅展示解析摘录；请查看原件比对。</small>
      </section>
    </section>
  </Teleport>
</template>

<style scoped>
.lookup { display:flex; align-items:center; gap:6px; min-width:0; padding:2px 6px; border:1px solid var(--si-hair); border-radius:var(--si-radius-control); background:var(--si-surface-1); color:var(--si-ink-3); }
.lookup input { min-width:0; width:min(15vw,170px); border:0; background:none; color:var(--si-ink-1); font:var(--si-font-meta); }
.lookup button,.close { display:inline-flex; align-items:center; gap:4px; padding:3px 6px; border:0; border-radius:var(--si-radius-sm); background:var(--si-zone-l); color:var(--si-blue-ink); font:var(--si-font-meta); cursor:pointer; }
.lookup button:disabled { color:var(--si-ink-3); cursor:default; }
.hits { min-width:0; padding:10px 12px; margin-top:0; }
.lookup-feedback { display:flex; justify-content:space-between; align-items:center; gap:8px; } header { display:flex; align-items:center; justify-content:space-between; gap:8px; }
h3,h4 { margin:0; color:var(--si-ink-1); font:var(--si-font-h3); }
p,small,.hit span { color:var(--si-ink-3); font:var(--si-font-meta); } p { margin:3px 0; }
.scroll { max-width:100%; overflow:auto; border:1px solid var(--si-hair); border-radius:var(--si-radius-control); margin-top:8px; }
.groups { display:flex; min-width:100%; width:max-content; align-items:stretch; }
article { flex:1 0 210px; width:210px; min-width:0; padding:8px; border-inline-end:1px solid var(--si-hair); background:var(--si-surface-1); overflow-wrap:anywhere; }
article:first-child { position:sticky; inset-inline-start:0; z-index:1; box-shadow:1px 0 var(--si-hair); }
.hit { width:100%; text-align:start; display:grid; gap:3px; margin-top:5px; padding:6px; background:var(--si-surface-2); color:var(--si-ink-1); border:1px solid var(--si-hair); border-radius:var(--si-radius-control); cursor:pointer; }
.hit b { font:var(--si-font-label-sm); } mark { background:var(--si-warn-soft); color:var(--si-warn-ink); } .warn { color:var(--si-warn-ink); }
button:focus-visible,input:focus-visible,.scroll:focus-visible { outline:2px solid var(--si-focus); outline-offset:1px; }
.error { color:var(--si-danger-ink); } .excerpt { border-top:1px solid var(--si-hair); padding-top:8px; margin-top:8px; overflow-wrap:anywhere; }
 .lookup {position:relative;width:100%;box-sizing:border-box;}
.lookup input{flex:1;min-width:0;width:0;} .lookup button{flex:none;}
.presets{position:absolute;inset:calc(100% + 5px) 0 auto;z-index:25;display:flex;flex-wrap:wrap;gap:4px;padding:6px;background:var(--si-surface-1);border:1px solid var(--si-hair);border-radius:var(--si-radius-control);box-shadow:var(--si-shadow-pop);}
.search-actions{display:flex;flex-wrap:wrap;gap:4px;}
</style>

