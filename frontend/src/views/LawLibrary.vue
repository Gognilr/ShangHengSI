<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { BookOpen, Search } from '@lucide/vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import { lawsApi, type LawRow } from '@/api/laws'
import { useAuthStore } from '@/stores/auth'
import { LAW_STATUS, LAW_SOURCE, toOptions } from '@/utils/labels'
import { formatDate } from '@/utils/time'
import { ApiError } from '@/api/http'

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

async function openLaw(row: LawRow) {
  const request = ++readRequest
  reading.value = row
  readerOpen.value = true
  articles.value = []
  keyword.value = row.title.includes(applied.value.q) ? '' : applied.value.q
  textError.value = ''
  textLoading.value = true
  try {
    const result = await lawsApi.fulltext(row.id)
    if (request === readRequest) {
      articles.value = result.articles
      row.has_fulltext = result.articles.length > 0
    }
  } catch {
    if (request === readRequest) textError.value = '未能读取全文，请重试。'
  } finally {
    if (request === readRequest) textLoading.value = false
  }
}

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
watch(markedArticles, () => void jumpMatch(1))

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
onMounted(load)
</script>

<template>
  <section class="library">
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
    <el-drawer v-model="readerOpen" :title="reading?.title" size="min(760px, 100vw)">
      <div v-if="reading" class="info">
        <div>{{ reading.category }}　{{ LAW_STATUS[reading.status] }}　{{ LAW_SOURCE[reading.source] }}</div>
        <div>公布 {{ formatDate(reading.published_on) }}　施行 {{ formatDate(reading.effective_on) }}</div>
        <div v-if="reading.replaced_by">替代法规　{{ reading.replaced_by }}</div>
        <el-button v-if="canSync" link @click="editReplacement(reading)">编辑替代法规</el-button>
      </div>
      <div v-if="textLoading" role="status">正在读取法规全文…</div>
      <div v-else-if="textError">
        <SiNotice type="error" :title="textError" />
        <el-button v-if="reading" @click="openLaw(reading)">重试</el-button>
      </div>
      <div v-else-if="!articles.length">
        <p>本机仅有此版本的目录，尚无已确认生效的正文。</p>
        <router-link v-if="canSync" to="/settings/laws">前往设置补充原文</router-link>
      </div>
      <template v-else>
        <div class="reader-tools">
          <el-input v-model="keyword" aria-label="搜索法规全文" placeholder="搜索全文" maxlength="300" clearable @keyup.enter="jumpMatch(activeMatch + 1)" />
          <span v-if="keyword.trim()" aria-live="polite">{{ activeMatch }} / {{ markedArticles.count }}</span>
          <el-button :disabled="!markedArticles.count" @click="jumpMatch(activeMatch - 1)">上一处</el-button>
          <el-button :disabled="!markedArticles.count" @click="jumpMatch(activeMatch + 1)">下一处</el-button>
        </div>
        <div ref="readerBody" class="reader-text">
          <p v-for="article in markedArticles.rows" :key="article.seq"><template v-for="(part, index) in article.parts" :key="index"><mark v-if="part.hit" :data-match="part.hit" :class="{ current: part.hit === activeMatch }">{{ part.text }}</mark><template v-else>{{ part.text }}</template></template></p>
        </div>
      </template>
    </el-drawer>
  </section>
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
.reader-text { max-height: calc(100dvh - 300px); overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; }
.reader-text mark { color: var(--si-ink-1); background: var(--si-select-bg); }
.reader-text mark.current { outline: 1px solid var(--si-brand); }
.reader-text p { font-size: 16px; line-height: 1.9; margin: 1em 0; }
</style>
