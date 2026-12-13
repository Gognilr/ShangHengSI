<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ChevronDown, ChevronRight } from '@lucide/vue'
import { assistantApi, type DiffResult, type ReturnParagraph, type ReturnResult, type Session } from '@/api/assistant'
import { ApiError } from '@/api/http'
import SiNotice from '@/components/ui/SiNotice.vue'
import { DIFF_TYPE } from '@/utils/drafts'

const props = defineProps<{ session: Session; diff: DiffResult }>()
const emit = defineEmits<{ locate: [loc: string] }>()
const open = ref(false), reference = ref(''), busy = ref(false), error = ref('')
const options = shallowRef<ReturnParagraph[]>([])
const selection = ref<{ original: ReturnParagraph; text: string }[]>([])
const result = shallowRef<ReturnResult>()
const verdict = { same: '所选文字一致', changed: '有变化', unknown: '无法可靠定位' }

const files = computed(() => new Map(props.session.files.map(f => [f.id, f])))
const current = computed(() => files.value.get(props.diff.file_id))
const ancestors = computed(() => {
  const prior = []
  const seen = new Set([props.diff.file_id])
  let prev = current.value?.prev_file_id
  while (prev && !seen.has(prev)) {
    const f = files.value.get(prev)
    if (!f) break
    prior.push(f)
    seen.add(prev)
    prev = f.prev_file_id
  }
  return prior
})
const source = computed(() => ancestors.value.find(f => f.id === reference.value))
const unavailable = computed(() => {
  if (!current.value || !ancestors.value.length) return '稿次关系已变化，请刷新后重新选择。'
  for (const f of [current.value, source.value]) {
    if (!f) continue
    if (f.ext !== 'docx' || f.parse_state !== 'done') return '未覆盖此稿。仅支持解析完成的 DOCX 正文。'
    if (f.original_deleted_at || (f.storage_mode === 'local' && f.temp_available === false)) {
      return '原件不可用。请先提供与该稿匹配的原件。'
    }
  }
  return ''
})

// 只在本组件保留选择。切稿、清理原件或退出均废弃未完成的回执。
let request = 0
function reset() {
  ++request
  result.value = undefined; options.value = []; selection.value = []; busy.value = false; error.value = ''
}
watch(() => [props.session.id, props.session.material_version, props.diff.file_id, ancestors.value.map(f => f.id).join(),
  unavailable.value].join(':'), () => {
  reset()
  if (!source.value) reference.value = ''
})
onBeforeUnmount(reset)
const pair = () => ({ file_id: props.diff.file_id, reference_id: reference.value, expected_material_version: props.session.material_version })
async function fetchPair(check: boolean) {
  if (!source.value || unavailable.value || busy.value || (check && !canCheck.value)) return
  const id = ++request
  error.value = ''; busy.value = true
  try {
    if (check) {
      const items = selection.value.map(s => ({ loc: s.original.loc, text: s.text }))
      const reply = await assistantApi.returnCheck(props.session.id, { ...pair(), items })
      if (id === request) result.value = reply
    } else {
      const reply = await assistantApi.returnOptions(props.session.id, pair())
      if (id === request) options.value = reply.paragraphs
    }
  } catch (e) {
    if (id === request) error.value = e instanceof ApiError ? e.message : '未能读取两稿，请稍后重试'
  } finally { if (id === request) busy.value = false }
}
function choose(id: string) {
  reset(); reference.value = id
  void fetchPair(false)
}
const available = computed(() => options.value.filter(p => !selection.value.some(row => row.original.loc === p.loc))
  .map(p => ({ value: p.loc, label: `${p.loc} · ${p.proposals.length ? '有改法 · ' : ''}${p.text}` })))
function add(loc: string) {
  const original = options.value.find(p => p.loc === loc)
  if (original && !busy.value && selection.value.length < 20 && !selection.value.some(row => row.original.loc === loc)) {
    selection.value.push({ original, text: '' })
  }
}
const canCheck = computed(() => selection.value.length > 0 && selection.value.every(
  row => !!row.text.trim() && row.text.length <= 4000 && !/[\r\n]/.test(row.text)))
</script>

<template>
  <section class="return-check" aria-label="回稿核对">
    <button class="toggle" type="button" :aria-expanded="open" @click="open = !open">
      <component :is="open ? ChevronDown : ChevronRight" :size="15" :stroke-width="1.75" />
      核对我方改法<span>回稿 · 第 {{ diff.no }} 稿</span>
    </button>
    <div v-if="open" class="body">
      <p class="note">仅核对选中的 DOCX 正文段落，按接受修订后的文字比较。表格、扫描件、隐藏文字等未覆盖。</p>
      <el-select v-if="current?.ext === 'docx' && ancestors.length" :model-value="reference" placeholder="请选择参考稿"
        aria-label="参考稿" @change="choose">
        <el-option v-for="f in ancestors" :key="f.id" :value="f.id" :label="`第 ${f.draft_no ?? diff.no - ancestors.indexOf(f) - 1} 稿 · ${f.original_name}`" />
      </el-select>
      <SiNotice v-if="unavailable" type="warning" :title="unavailable" :closable="false" />
      <p v-else-if="!reference" class="note">请按实际往来选择。采纳或下载不代表已发给对方。</p>
      <template v-else-if="result">
        <div class="row-head">
          <b role="status">已比对 {{ result.items.length }} 段文字</b>
          <el-button type="primary" link size="small" @click="result = undefined">调整改法</el-button>
        </div>
        <p class="caution">仅比较所选文字。其他增删和例外条件仍需核对。</p>
        <details open>
          <summary>所选两稿的变化 · {{ result.changes.length }} 处</summary>
          <p v-if="!result.changes.length" class="note">解析范围内未列出变化，不代表全文一致。</p>
          <div v-else class="changes">
            <article v-for="(change, i) in result.changes" :key="i">
              <b>{{ DIFF_TYPE[change.type] }}</b>
              <p v-if="change.prev_loc"><span class="note">{{ change.prev_loc }} · </span>{{ change.before }}</p>
              <p v-if="change.loc"><span class="note">{{ change.loc }} · </span>{{ change.after }}</p>
            </article>
          </div>
        </details>
        <article v-for="r in result.items" :key="r.reference_loc">
          <b :class="{ uncertain: r.verdict === 'unknown' }">{{ verdict[r.verdict] }}</b>
          <el-button type="primary" link size="small" @click="emit('locate', r.reference_loc)">原句 · {{ r.reference_loc }}</el-button>
          <p>{{ r.original }}</p>
          <span class="note">参考改法</span><p>{{ r.expected }}</p>
          <template v-if="r.loc">
            <el-button type="primary" link size="small" @click="emit('locate', r.loc)">回稿原句 · {{ r.loc }}</el-button>
            <p>{{ r.returned }}</p>
          </template>
          <p v-else class="note">{{ r.reason }}</p>
        </article>
      </template>
      <template v-else>
        <p v-if="busy && !selection.length" class="note" role="status">正在读取参考稿…</p>
        <p v-else-if="!options.length && !error" class="note">没有可核对的单段正文，请查看下方与上一稿的变化。</p>
        <el-select-v2 v-if="options.length && selection.length < 20 && available.length" filterable
          :model-value="undefined" :disabled="busy" aria-label="添加原句" placeholder="搜索并添加原句" :options="available" @change="add" />
        <p v-if="selection.length >= 20" class="note">一次最多核对 20 段文字。</p>
        <article v-for="(s, i) in selection" :key="s.original.loc">
          <div class="row-head">
            <el-button type="primary" link size="small" @click="emit('locate', s.original.loc)">原句 · {{ s.original.loc }}</el-button>
            <el-button link size="small" :disabled="busy" @click="selection.splice(i, 1)">移除</el-button>
          </div>
          <p>{{ s.original.text }}</p>
          <div class="actions">
            <el-button link type="primary" size="small" :disabled="busy" @click="s.text = s.original.text">沿用原句</el-button>
            <el-button v-for="(proposal, n) in s.original.proposals" :key="n" :disabled="busy" link type="primary"
              size="small" :title="proposal" @click="s.text = proposal">参考改法 {{ n + 1 }}</el-button>
          </div>
          <el-input v-model="s.text" type="textarea" :autosize="{ minRows: 2, maxRows: 6 }" :disabled="busy"
            :aria-label="`拟核对文字 ${s.original.loc}`" placeholder="选择或输入拟核对的完整一段文字" />
          <p v-if="s.text.length > 4000" class="uncertain">每段最多 4000 个字符。</p>
          <p v-else-if="/[\r\n]/.test(s.text)" class="uncertain">请逐段核对，不要换行。</p>
        </article>
        <SiNotice v-if="error" type="error" :title="error" :closable="false" />
        <el-button v-if="error && !options.length" link type="primary" @click="fetchPair(false)">重新读取</el-button>
        <el-button v-if="selection.length" type="primary" :loading="busy" :disabled="busy || !canCheck" @click="fetchPair(true)">
          核对 {{ selection.length }} 段文字
        </el-button>
      </template>
      <p class="note">下方变化和导出对照表仍以第 {{ diff.prev_no }} 稿为准。</p>
    </div>
  </section>
</template>

<style scoped>
.return-check { flex: none; background: var(--si-surface-1); border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); }
.toggle, .row-head, .actions { display: flex; align-items: center; gap: 6px; }
.toggle { width: 100%; padding: 10px; cursor: pointer; border: none; background: none; font: var(--si-font-label); color: var(--si-ink-1); }
.toggle span { margin-left: auto; color: var(--si-ink-3); font: var(--si-font-caption); }
.toggle:hover, .toggle[aria-expanded=true] { color: var(--si-brand-2); }
.toggle:focus-visible, summary:focus-visible { outline: 2px solid var(--si-focus); }
.body, article { display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px; }
.body { padding: 0 10px 10px; font: var(--si-font-body); color: var(--si-ink-1); }
.row-head { justify-content: space-between; }
.actions { flex-wrap: wrap; }
.actions .el-button { margin-left: 0; }
article { gap: 5px; padding: 8px 0; border-top: 1px solid var(--si-hair-faint); }
article > .el-button { justify-self: start; }
p { margin: 0; overflow-wrap: anywhere; white-space: pre-wrap; }
.note { font: var(--si-font-caption); color: var(--si-ink-3); }
.caution { padding: 6px 8px; border-radius: var(--si-radius-sm); background: var(--si-warn-soft); font: var(--si-font-caption); }
.caution, .uncertain { color: var(--si-warn-ink); }
summary { cursor: pointer; padding: 6px 0; font: var(--si-font-label); color: var(--si-blue-ink); }
.changes { max-height: 160px; overflow-y: auto; }
</style>
