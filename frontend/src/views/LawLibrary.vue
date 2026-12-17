<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { BookOpen, Search } from '@lucide/vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import { lawsApi, type LawLocation, type LawRow } from '@/api/laws'
import { useAuthStore } from '@/stores/auth'
import { LAW_STATUS, LAW_SOURCE, toOptions } from '@/utils/labels'
import { formatDate } from '@/utils/time'
import { ApiError } from '@/api/http'

// 在审查页复用同一阅读抽屉：保留任务、选中问题和滚动位置，不把审查上下文带入地址栏。
const props = defineProps<{ jump?: LawLocation }>()
const emit = defineEmits<{ close: [] }>()
const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const canSync = computed(() => auth.can('sys.lawsync'))
const rows = ref<LawRow[]>([])
const total = ref(0)
const reading = ref<LawRow | null>(null)
const readerOpen = ref(false)
const articles = ref<{ seq: number; text: string }[]>([])
const textLoading = ref(false)
const textError = ref('')
const keyword = ref('')
const activeMatch = ref(0)
const readerBody = ref<HTMLElement | null>(null)
let readRequest = 0

const canRead = computed(() => auth.can('content.laws'))
const anchor = ref<LawLocation>()
const retryable = ref(false)

async function openLaw(row: LawRow | null, jump?: LawLocation) {
  const request = ++readRequest
  reading.value = row
  anchor.value = jump
  readerOpen.value = true
  articles.value = []
  keyword.value = !row || row.title.includes(applied.value.q) ? '' : applied.value.q
  textError.value = ''
  retryable.value = false
  textLoading.value = true
  try {
    const id = row?.id ?? jump?.lawId
    if (!id || !canRead.value) { textError.value = '没有查阅法规原文的权限。'; return }
    const result = await lawsApi.fulltext(id, jump?.seq)
    if (request !== readRequest || !canRead.value) return
    if (jump) {
      const { law, target } = result
      if (law?.id !== id) { textError.value = '未能确认法规版本，请重新打开。'; return }
      if (jump.expected && !result.articles.length) {
        textError.value = '库中版本已变化，此版本仅剩目录，请查看审查时依据。'
        return
      }
      if (result.articles.length) {
        const expected = jump.expected
        if (!target || target.law_id !== id || target.seq !== jump.seq ||
            result.articles.filter(a => a.seq === jump.seq).length !== 1) {
          textError.value = '该版本未找到指定条文。'
          return
        }
        if (expected && (target.article_id !== expected.articleId || target.fingerprint !== expected.fingerprint)) {
          textError.value = '库中版本已变化，请以问题卡内的审查时依据为准。'
          return
        }
      }
      reading.value = law
    }
    articles.value = result.articles
    if (row) row.has_fulltext = !!result.articles.length
    if (jump) { textLoading.value = false; await scrollToSection() }
  } catch (e) {
    if (request !== readRequest) return
    if (e instanceof ApiError && e.status === 403) textError.value = '没有查阅法规原文的权限。'
    else if (e instanceof ApiError && e.status === 404) textError.value = e.code === 'LAW_SECTION_MISSING'
      ? '该版本已找不到指定条文。' : '此版本已删除或不可用。'
    else {
      textError.value = '未能读取全文，请重试。'
      retryable.value = true
    }
  } finally {
    if (request === readRequest) textLoading.value = false
  }
}

async function scrollToSection() {
  if (!anchor.value || keyword.value.trim()) return
  await nextTick()
  const target = readerBody.value?.querySelector<HTMLElement>('.target')
  target?.scrollIntoView({ block: 'center' })
}

function fromLink() {
  if (props.jump) return
  const { lawId, seq } = route.query
  if (lawId === undefined && seq === undefined) {
    if (anchor.value) readerOpen.value = false
    return
  }
  const valid = (value: unknown) => typeof value === 'string' && /^[1-9]\d*$/.test(value) && Number.isSafeInteger(Number(value))
  if (!valid(lawId) || !valid(seq)) {
    readerOpen.value = false
    error.value = '法规定位信息无效，请从列表选择版本。'
    return
  }
  void openLaw(null, { lawId: Number(lawId), seq: Number(seq) })
}
function closed() {
  if (props.jump) emit('close')
  else if (anchor.value && (route.query.lawId || route.query.seq)) {
    void router.replace({ query: { ...route.query, lawId: undefined, seq: undefined } })
  }
  anchor.value = undefined
}
watch(readerOpen, open => {
  // Element Plus 先触发 closed，再更新 v-model；以实际值变化为准，确保可反复从同一条打开。
  if (!open) { ++readRequest; articles.value = []; textLoading.value = false; closed() }
})
watch(canRead, allowed => {
  if (!allowed) {
    ++readRequest
    articles.value = []
    reading.value = null
    textLoading.value = retryable.value = false
    textError.value = '没有查阅法规原文的权限。'
  }
})
watch(() => [route.query.lawId, route.query.seq], fromLink)
watch(() => props.jump, value => { if (value) void openLaw(null, value) })

const markedArticles = computed(() => {
  const term = keyword.value.trim()
  let count = 0
  const rows = articles.value.map(article => {
    if (!term) return { seq: article.seq, parts: [{ text: article.text, hit: 0 }] }
    const parts = []
    let start = 0
    let found = article.text.indexOf(term)
    while (found >= 0) {
      parts.push({ text: article.text.slice(start, found), hit: 0 }, { text: term, hit: ++count })
      start = found + term.length
      found = article.text.indexOf(term, start)
    }
    parts.push({ text: article.text.slice(start), hit: 0 })
    return { seq: article.seq, parts }
  })
  return { rows, count }
})

async function jumpMatch(position: number) {
  const count = markedArticles.value.count
  activeMatch.value = count ? ((position - 1 + count) % count) + 1 : 0
  await nextTick()
  readerBody.value?.querySelector(`[data-match="${activeMatch.value}"]`)?.scrollIntoView({ block: 'nearest' })
}
watch(markedArticles, () => { if (keyword.value.trim()) void jumpMatch(1); else void scrollToSection() })

const filter = reactive({ q: '', category: '', status: '', fulltext: '', page: 1, page_size: 20 })
const fulltextCount = computed(() => rows.value.filter(r => r.has_fulltext).length)
const err = (e: unknown) => e instanceof ApiError ? e.message : '请求失败，请稍后重试'
async function editReplacement(row: LawRow) {
  try {
    const answer = await ElMessageBox.prompt('填写现行规定的标题，留空可清除。', '编辑替代法规', {
      inputValue: row.replaced_by ?? '', inputValidator: v => v.length <= 300 || '最多 300 字', confirmButtonText: '保存', cancelButtonText: '取消',
    })
    await lawsApi.update(row.id, answer.value); ElMessage.success('已保存'); await load()
  } catch (e) { if (e instanceof Error) ElMessage.error(err(e)) }
}
const loading = ref(false)
const error = ref('')
const applied = ref({ ...filter })
const categories = ref<string[]>([])
let revision = 0
async function load() {
  const id = ++revision
  loading.value = true
  error.value = ''
  try {
    const result = await lawsApi.list({ ...applied.value, page: filter.page })
    if (id !== revision) return
    rows.value = result.items
    total.value = result.total
    categories.value = result.categories ?? []
  } catch (e) {
    if (id === revision) error.value = err(e)
  } finally { if (id === revision) loading.value = false }
}
function search() {
  filter.page = 1
  applied.value = { ...filter, q: filter.q.trim() }
  void load()
}
function reset() {
  Object.assign(filter, { q: '', category: '', status: '', fulltext: '' })
  search()
}
onMounted(() => {
  if (props.jump) void openLaw(null, props.jump)
  else { void load(); fromLink() }
})
</script>

<template>
  <section v-if="!props.jump" class="library">
    <header>
      <BookOpen :size="26" aria-hidden="true" />
      <h1>法规库</h1>
      <router-link v-if="canSync" to="/settings/laws">更新设置</router-link>
    </header>
    <div class="panel catalog">
      <form class="query" @submit.prevent="search">
        <el-input v-model="filter.q" :prefix-icon="Search" maxlength="300" clearable placeholder="搜索法规名称、条号或正文关键词" aria-label="搜索法规" @clear="search" />
        <el-button type="primary" native-type="submit">搜索</el-button>
      </form>
      <div class="options">
        <el-select v-model="filter.category" clearable placeholder="全部分类" aria-label="法规分类" @change="search">
          <el-option v-for="c in categories" :key="c" :value="c" :label="c" />
        </el-select>
        <el-select v-model="filter.status" clearable placeholder="全部时效性" aria-label="法规时效性" class="category" @change="search"><el-option v-for="o in toOptions(LAW_STATUS)" :key="o.value" :value="o.value" :label="o.label" /></el-select>
        <el-select v-model="filter.fulltext" clearable placeholder="全部收录状态" aria-label="收录状态" class="category" @change="search">
          <el-option label="可阅读" value="available" /><el-option label="仅目录" value="missing" />
        </el-select>
        <el-button text @click="reset">重置</el-button>
      </div>
      <SiNotice v-if="error" type="error" :title="error" />
      <p v-if="error"><el-button @click="load">重新加载</el-button></p>
      <template v-else>
        <div class="summary" aria-live="polite">{{ loading ? '正在查询…' : '查询结果 ' + total + ' 条 · 本页可读 ' + fulltextCount + ' / ' + rows.length }}</div>
        <p v-if="!loading && !rows.length" class="blank">没有找到相关法规，请更换关键词或重置筛选条件。</p>
        <article v-for="row in rows" :key="row.id">
          <button type="button" class="entry" :aria-label="row.title" @click="openLaw(row)">
            <span class="title">{{ row.title }}</span>
            <SiBadge :tone="row.status === 'valid' ? 'ok' : row.status === 'repealed' ? 'danger' : row.status === 'amended' ? 'warn' : 'neutral'">{{ LAW_STATUS[row.status] }}</SiBadge>
            <span class="metadata">{{ row.category }}　公布 {{ formatDate(row.published_on) }}　施行 {{ formatDate(row.effective_on) }}</span>
            <span class="availability" :class="{ readable: row.has_fulltext }">{{ row.has_fulltext ? '阅读原文' : '仅目录' }}</span>
          </button>
        </article>
        <el-pagination v-if="total > filter.page_size" v-model:current-page="filter.page" :page-size="filter.page_size" :total="total" layout="prev, pager, next" @current-change="load()" />
      </template>
    </div>
  </section>
  <el-drawer v-model="readerOpen" append-to-body :title="reading?.title || '法规原文'" size="min(760px, 100vw)"
    @opened="scrollToSection">
      <div v-if="reading" class="info">
        <div v-if="anchor" class="version">{{ anchor.expected && articles.length ? '已定位到审查时的同版条文' : '当前库版本' }}<template v-if="articles.length"> · 第 {{ anchor.seq }} 段</template></div>
        <div>{{ reading.category }}　{{ LAW_STATUS[reading.status] }}　{{ LAW_SOURCE[reading.source] }}</div>
        <div>公布 {{ formatDate(reading.published_on) }}　施行 {{ formatDate(reading.effective_on) }}</div>
        <div v-if="reading.replaced_by">替代法规　{{ reading.replaced_by }}</div>
        <el-button v-if="canSync && !props.jump" link @click="editReplacement(reading)">编辑替代法规</el-button>
      </div>
      <div v-if="textLoading" role="status">正在读取法规全文…</div>
      <div v-else-if="textError">
        <SiNotice type="error" :title="textError" />
        <el-button v-if="retryable" @click="openLaw(reading, anchor)">重试</el-button>
      </div>
      <div v-else-if="!articles.length">
        <p>本机仅有此版本的目录，尚无已确认生效的正文。</p>
        <router-link v-if="canSync && !props.jump" to="/settings/laws">前往设置补充原文</router-link>
      </div>
      <template v-else>
        <div class="reader-tools">
          <el-input v-model="keyword" aria-label="搜索法规全文" placeholder="搜索全文" maxlength="300" clearable @keyup.enter="jumpMatch(activeMatch + 1)" />
          <span v-if="keyword.trim()" aria-live="polite">{{ activeMatch }} / {{ markedArticles.count }}</span>
          <el-button :disabled="!markedArticles.count" @click="jumpMatch(activeMatch - 1)">上一处</el-button>
          <el-button :disabled="!markedArticles.count" @click="jumpMatch(activeMatch + 1)">下一处</el-button>
        </div>
        <div ref="readerBody" class="reader-text">
          <p v-for="article in markedArticles.rows" :key="article.seq" :data-seq="article.seq" :class="{ target: article.seq === anchor?.seq }"><template v-for="(part, index) in article.parts" :key="index"><mark v-if="part.hit" :data-match="part.hit" :class="{ current: part.hit === activeMatch }">{{ part.text }}</mark><template v-else>{{ part.text }}</template></template></p>
        </div>
      </template>
  </el-drawer>
</template>

<style scoped>
.library { max-width: 1120px; margin: 0 auto; padding: 28px clamp(16px, 4vw, 56px); }
header, .query, .options { display: flex; align-items: center; gap: 12px; }
header { color: var(--si-brand); margin-bottom: 20px; }
h1 { font: var(--si-font-h2); color: var(--si-ink-1); margin: 0; }
header a { margin-left: auto; }
a, .readable { color: var(--si-brand); }
.catalog { padding: 24px; }
.options { flex-wrap: wrap; margin: 16px 0 24px; }
.options .el-select { width: 156px; }
.metadata, .info, .summary, .blank { color: var(--si-ink-3); font: var(--si-font-body); }
.summary { padding-bottom: 12px; }
article { border-top: 1px solid var(--si-hair); }
.entry { display: grid; grid-template-columns: 1fr auto; justify-items: start; align-items: center; gap: 6px 18px; width: 100%; padding: 16px 12px; color: var(--si-ink-2); background: transparent; border: 0; font: inherit; text-align: left; cursor: pointer; }
.entry:hover { background: var(--si-surface-2); }
.entry:focus-visible { outline: 2px solid var(--si-brand); }
.title { color: var(--si-ink-1); font: var(--si-font-h4); overflow-wrap: anywhere; }
.el-pagination { margin-top: 16px; justify-content: end; }
.blank { padding: 48px 0; text-align: center; }
.info { margin-bottom: 16px; padding: 12px 16px; background: var(--si-zone-l); border-radius: 8px; }
.reader-tools { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.reader-tools .el-input { flex: 1 0 180px; }
.version { color: var(--si-brand); font: var(--si-font-label-sm); }
.info { overflow-wrap: anywhere; }
.reader-text { max-height: max(160px, calc(100dvh - 320px)); overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; }
.reader-text mark { color: var(--si-ink-1); background: var(--si-select-bg); }
.reader-text mark.current { outline: 1px solid var(--si-brand); }
.reader-text .target { background: var(--si-select-bg); border-left: 3px solid var(--si-brand); padding: 8px 12px; }
.reader-text p { font-size: calc(16px * var(--si-fs)); line-height: 1.9; margin: 1em 0; }
</style>
