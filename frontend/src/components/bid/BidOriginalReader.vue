<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  BookOpen, ChevronLeft, ChevronRight, FileText, FlipHorizontal2, FlipVertical2,
  ListChecks, RotateCcw, RotateCw, X, ZoomIn, ZoomOut,
} from '@lucide/vue'
import { bidApi, formatSize, type BidFile, type BidTender } from '@/api/bid'
import { ApiError } from '@/api/http'

/**
 * 宽屏原文预览阅读器：招标文件与各家投标文件共用同一套阅读器。
 * 左侧列出全组文件，右侧原样预览 PDF/图片（支持翻页、缩放、旋转 90°、水平/垂直翻转、复位；仅影响预览不改原件）；
 * 招标 Word 提供结构化阅读并标明非原版版式；其余非页图格式列出并标明暂不支持原样预览。
 * 招标模式将「文件预览」与「核对条款」分开。
 */
export interface ReaderGroup {
  id: string
  label: string
  files: BidFile[]
}

export interface ReaderRequest {
  mode: 'tender' | 'bidder'
  title: string
  files: BidFile[]
  groups?: ReaderGroup[]
  initialFileId?: string | null
  initialPage?: number | null
  loc?: string | null
  bidderId?: string | null
}

const props = defineProps<{
  projectId: string
  request: ReaderRequest | null
}>()
const emit = defineEmits<{
  close: []
  terms: []
  manageFiles: [bidderId: string]
}>()

const activeFileId = ref('')
const page = ref(1)
const initialLoc = ref<{ fileId: string; page: number; loc: string } | null>(null)
const zoom = ref(100)
const rotation = ref(0)
const flipH = ref(false)
const flipV = ref(false)
const imgError = ref(false)

// 招标 Word 结构化阅读数据（只读，非原版版式）
const tenderData = ref<BidTender | null>(null)
const tenderLoading = ref(false)
const tenderError = ref('')

const IMAGE_EXTS = new Set(['pdf', 'jpg', 'jpeg', 'png'])
const WORD_EXTS = new Set(['docx', 'doc', 'wps', 'rtf'])
const ZOOM_STEPS = [75, 100, 125, 150, 175, 200]

const files = computed(() => props.request?.files ?? [])
const groups = computed(() => props.request?.groups ?? [])
const activeFile = computed(() => files.value.find(f => f.id === activeFileId.value) ?? files.value[0] ?? null)
const manageBidderId = computed(() => props.request?.bidderId || activeFile.value?.bidder_id || null)
const isRenderable = (f: BidFile) => !f.original_deleted && !f.needs_password && IMAGE_EXTS.has(f.ext.toLowerCase())
const isTenderWord = (f: BidFile) => props.request?.mode === 'tender' && WORD_EXTS.has(f.ext.toLowerCase()) && f.state === 'done'
const totalPages = computed(() => Math.max(1, activeFile.value?.page_count ?? 1))

const currentLoc = computed(() => {
  const loc = initialLoc.value
  if (!loc || !activeFile.value) return null
  return loc.fileId === activeFile.value.id && loc.page === page.value ? loc.loc : null
})

// 按缩放比例请求清晰分辨率（上限 2200，后端上限 2400）
const renderWidth = computed(() => Math.min(2200, Math.max(900, Math.round(1100 * (zoom.value / 100)))))
const imgUrl = computed(() => {
  if (!activeFile.value || !isRenderable(activeFile.value)) return ''
  return bidApi.pageUrl(props.projectId, activeFile.value.id, page.value, renderWidth.value, currentLoc.value)
})

const hasTransform = computed(() => zoom.value !== 100 || rotation.value !== 0 || flipH.value || flipV.value)
const imgTransformStyle = computed(() => {
  const sx = flipH.value ? -1 : 1
  const sy = flipV.value ? -1 : 1
  const parts: string[] = []
  if (rotation.value) parts.push(`rotate(${rotation.value}deg)`)
  if (sx !== 1 || sy !== 1) parts.push(`scale(${sx}, ${sy})`)
  return {
    width: `${zoom.value}%`,
    transform: parts.length ? parts.join(' ') : undefined,
  }
})

// 招标 Word 当前文件的结构化节点
type TNode = BidTender['nodes'][number]
const rowOf = (n: TNode) => (n.kind === 'table_cell' ? /^(.*R\d+)-?C\d+$/.exec(n.loc)?.[1] ?? null : null)
const structuredBlocks = computed(() => {
  if (!tenderData.value || !activeFile.value) return []
  const list = tenderData.value.nodes.filter(n => n.file_id === activeFile.value!.id)
  const blocks: { key: string; row: boolean; nodes: TNode[] }[] = []
  for (const n of list) {
    const row = rowOf(n)
    const last = blocks[blocks.length - 1]
    if (row && last?.row && last.key === row) last.nodes.push(n)
    else blocks.push({ key: row ?? n.loc, row: !!row, nodes: [n] })
  }
  return blocks
})

async function ensureTenderText() {
  if (tenderData.value || tenderLoading.value) return
  tenderLoading.value = true
  tenderError.value = ''
  try {
    tenderData.value = await bidApi.tender(props.projectId, 'original')
  } catch (e) {
    tenderError.value = e instanceof ApiError ? e.message : '结构化文本读取失败'
  } finally {
    tenderLoading.value = false
  }
}

function resetView() {
  zoom.value = 100
  rotation.value = 0
  flipH.value = false
  flipV.value = false
}

function selectFile(f: BidFile, startPage = 1) {
  activeFileId.value = f.id
  page.value = Math.min(Math.max(1, startPage), Math.max(1, f.page_count ?? 1))
  imgError.value = false
  resetView()
  if (isTenderWord(f)) void ensureTenderText()
}

function stepZoom(delta: number) {
  const idx = ZOOM_STEPS.findIndex(z => z >= zoom.value)
  const next = idx < 0 ? ZOOM_STEPS.length - 1 : Math.min(ZOOM_STEPS.length - 1, Math.max(0, idx + delta))
  zoom.value = ZOOM_STEPS[next]!
}

function rotate90() {
  rotation.value = (rotation.value + 90) % 360
}

function toggleFlipH() {
  flipH.value = !flipH.value
}

function toggleFlipV() {
  flipV.value = !flipV.value
}

function stepPage(delta: number) {
  if (!activeFile.value || !isRenderable(activeFile.value)) return
  const next = Math.min(totalPages.value, Math.max(1, page.value + delta))
  if (next !== page.value) {
    page.value = next
    imgError.value = false
  }
}

watch(() => props.request, req => {
  if (!req) return
  imgError.value = false
  resetView()
  const chosen = req.files.find(f => f.id === req.initialFileId)
    ?? req.files.find(f => isRenderable(f))
    ?? req.files[0]
  activeFileId.value = chosen?.id ?? ''
  const targetPage = Math.min(Math.max(1, req.initialPage ?? 1), Math.max(1, chosen?.page_count ?? 1))
  page.value = targetPage
  initialLoc.value = chosen && req.loc ? { fileId: chosen.id, page: targetPage, loc: req.loc } : null
  if (chosen && isTenderWord(chosen)) void ensureTenderText()
}, { immediate: true })

watch(() => props.projectId, () => {
  tenderData.value = null
  tenderError.value = ''
})

function onKeydown(e: KeyboardEvent) {
  if (!props.request) return
  if (e.key === 'Escape') {
    e.preventDefault()
    emit('close')
    return
  }
  if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return
  if (e.key === 'ArrowLeft') { e.preventDefault(); stepPage(-1) }
  else if (e.key === 'ArrowRight') { e.preventDefault(); stepPage(1) }
}

onMounted(() => window.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))

function formatBadge(f: BidFile) {
  if (isRenderable(f)) return `${f.ext.toUpperCase()}${f.page_count ? ` · ${f.page_count} 页` : ''}`
  if (isTenderWord(f)) return `${f.ext.toUpperCase()} · 结构化阅读`
  return `${f.ext.toUpperCase()} · 暂不支持原样预览`
}
</script>

<template>
  <el-dialog
    :model-value="!!request"
    width="min(1380px, 96vw)"
    top="3vh"
    append-to-body
    :show-close="false"
    class="bid-reader-dialog"
    @update:model-value="(v: boolean) => { if (!v) emit('close') }"
  >
    <div v-if="request" class="reader-shell">
      <header class="reader-head">
        <div class="head-left">
          <BookOpen :size="18" :stroke-width="1.75" class="head-ic" />
          <div class="head-titles">
            <h2>{{ request.title }}</h2>
            <span class="sub"><template v-if="groups.length">共 {{ groups.length }} 家 · </template>共 {{ files.length }} 份材料 · 关闭后回到原审核位置</span>
          </div>
        </div>
        <div v-if="request.mode === 'tender'" class="mode-switch" role="tablist" aria-label="招标文件视图">
          <button type="button" role="tab" aria-selected="true" class="mode-tab active">
            <FileText :size="14" />文件预览
          </button>
          <button type="button" role="tab" aria-selected="false" class="mode-tab" @click="emit('terms')">
            <ListChecks :size="14" />核对条款
          </button>
        </div>
        <div v-else-if="manageBidderId" class="head-extra">
          <button type="button" class="ghost-btn" @click="emit('manageFiles', manageBidderId)">管理当前企业文件与签章页</button>
        </div>
        <button type="button" class="close-btn" aria-label="关闭阅读器" @click="emit('close')">
          <X :size="18" />
        </button>
      </header>

      <div class="reader-body">
        <aside class="file-list" aria-label="文件清单">
          <div class="list-head">文件列表（{{ files.length }}）</div>
          <div v-if="groups.length" class="group-scroll">
            <section v-for="g in groups" :key="g.id" class="file-group" :aria-label="g.label">
              <div class="group-title">
                <span :title="g.label">{{ g.label }}</span>
                <small>{{ g.files.length }} 份</small>
              </div>
              <ul v-if="g.files.length">
                <li v-for="f in g.files" :key="f.id">
                  <button
                    type="button"
                    class="file-item"
                    :class="{ active: activeFile?.id === f.id, unsupported: !isRenderable(f) && !isTenderWord(f) }"
                    :aria-current="activeFile?.id === f.id ? 'true' : undefined"
                    @click="selectFile(f)"
                  >
                    <span class="fname" :title="f.name">{{ f.name }}</span>
                    <span class="fmeta">
                      <span>{{ formatBadge(f) }}</span>
                      <span>{{ formatSize(f.size_bytes) }}</span>
                    </span>
                  </button>
                </li>
              </ul>
              <p v-else class="group-empty">暂无文件</p>
            </section>
          </div>
          <ul v-else-if="files.length">
            <li v-for="f in files" :key="f.id">
              <button
                type="button"
                class="file-item"
                :class="{ active: activeFile?.id === f.id, unsupported: !isRenderable(f) && !isTenderWord(f) }"
                :aria-current="activeFile?.id === f.id ? 'true' : undefined"
                @click="selectFile(f)"
              >
                <span class="fname" :title="f.name">{{ f.name }}</span>
                <span class="fmeta">
                  <span>{{ formatBadge(f) }}</span>
                  <span>{{ formatSize(f.size_bytes) }}</span>
                </span>
              </button>
            </li>
          </ul>
          <p v-else class="empty-list">暂无材料</p>
        </aside>

        <section class="viewer" aria-label="原文预览区">
          <template v-if="activeFile && isRenderable(activeFile)">
            <div class="toolbar">
              <div class="tb-group">
                <button type="button" class="tb-btn" :disabled="page <= 1" aria-label="上一页" @click="stepPage(-1)">
                  <ChevronLeft :size="15" />上一页
                </button>
                <span class="page-num num">第 {{ page }} / {{ totalPages }} 页</span>
                <button type="button" class="tb-btn" :disabled="page >= totalPages" aria-label="下一页" @click="stepPage(1)">
                  下一页<ChevronRight :size="15" />
                </button>
              </div>
              <div class="tb-group">
                <button type="button" class="tb-btn" :disabled="zoom <= ZOOM_STEPS[0]!" aria-label="缩小" @click="stepZoom(-1)">
                  <ZoomOut :size="15" />
                </button>
                <span class="zoom-num num">{{ zoom }}%</span>
                <button type="button" class="tb-btn" :disabled="zoom >= ZOOM_STEPS[ZOOM_STEPS.length - 1]!" aria-label="放大" @click="stepZoom(1)">
                  <ZoomIn :size="15" />
                </button>
              </div>
              <div class="tb-group">
                <button type="button" class="tb-btn" :aria-pressed="rotation !== 0" @click="rotate90">
                  <RotateCw :size="15" />旋转 90°<template v-if="rotation">（{{ rotation }}°）</template>
                </button>
                <button type="button" class="tb-btn" :aria-pressed="flipH" @click="toggleFlipH">
                  <FlipHorizontal2 :size="15" />水平翻转
                </button>
                <button type="button" class="tb-btn" :aria-pressed="flipV" @click="toggleFlipV">
                  <FlipVertical2 :size="15" />垂直翻转
                </button>
                <button type="button" class="tb-btn" :disabled="!hasTransform" @click="resetView">
                  <RotateCcw :size="15" />复位
                </button>
              </div>
              <span class="tb-note">仅影响预览，不改原件</span>
            </div>

            <div class="stage">
              <p v-if="imgError" class="stage-msg" role="status">本页暂时无法预览，请核对原始文件。</p>
              <div v-else class="paper-wrap">
                <img
                  :key="`${activeFile.id}:${page}:${renderWidth}:${currentLoc ?? ''}`"
                  :src="imgUrl"
                  :alt="`${activeFile.name} 第 ${page} 页`"
                  :style="imgTransformStyle"
                  @error="imgError = true"
                >
              </div>
            </div>
          </template>

          <template v-else-if="activeFile && isTenderWord(activeFile)">
            <div class="toolbar">
              <span class="word-banner">结构化阅读 · 非原版版式（Word 暂不支持原样版式预览，段落与表格按解析顺序展示）</span>
              <button type="button" class="tb-btn" @click="emit('terms')">
                <ListChecks :size="15" />去核对条款
              </button>
            </div>
            <div class="stage structured-stage">
              <p v-if="tenderLoading" class="stage-msg" role="status">正在读取结构化正文…</p>
              <p v-else-if="tenderError" class="stage-msg warn" role="alert">{{ tenderError }}</p>
              <article v-else-if="structuredBlocks.length" class="structured-paper">
                <h3>{{ activeFile.name }}</h3>
                <div v-for="b in structuredBlocks" :key="b.key" :class="b.row ? 's-row' : 's-block'">
                  <p v-for="n in b.nodes" :key="n.loc" :class="['s-node', n.kind]">{{ n.text }}</p>
                </div>
              </article>
              <p v-else class="stage-msg">当前文件尚未解析出结构化段落。</p>
            </div>
          </template>

          <template v-else-if="activeFile">
            <div class="stage unsupported-stage">
              <div class="unsupported-card">
                <FileText :size="28" />
                <h3>{{ activeFile.name }}</h3>
                <p v-if="activeFile.original_deleted">原件已按保留策略清理，无法预览。</p>
                <p v-else-if="activeFile.needs_password">该文件已加密，需先提供打开密码后才能解析与预览。</p>
                <p v-else>格式（.{{ activeFile.ext }}）暂不支持原样预览，当前仅支持 PDF 与常见图片（JPG / PNG）原样浏览。</p>
              </div>
            </div>
          </template>

          <div v-else class="stage unsupported-stage">
            <p class="stage-msg">暂无可预览文件。</p>
          </div>
        </section>
      </div>
    </div>
  </el-dialog>
</template>

<style scoped>
.reader-shell { display: flex; flex-direction: column; height: 88vh; min-height: 520px; background: var(--si-bg-canvas); color: var(--si-ink-1); }
.reader-head { flex: none; display: flex; align-items: center; gap: 14px; padding: 12px 18px; background: var(--si-surface-1); border-bottom: 1px solid var(--si-hair); }
.head-left { display: flex; align-items: center; gap: 10px; min-width: 0; margin-inline-end: auto; }
.head-ic { flex: none; color: var(--si-blue-ink); }
.head-titles { min-width: 0; }
.head-titles h2 { margin: 0; font: var(--si-font-h3); color: var(--si-ink-1); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.head-titles .sub { display: block; font: var(--si-font-caption); color: var(--si-ink-3); }
.mode-switch { display: inline-flex; padding: 2px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-control); background: var(--si-surface-2); gap: 2px; }
.mode-tab { display: inline-flex; align-items: center; gap: 5px; padding: 5px 12px; border: 0; border-radius: var(--si-radius-sm); background: transparent; color: var(--si-ink-2); font: var(--si-font-label-sm); cursor: pointer; }
.mode-tab.active { background: var(--si-surface-1); color: var(--si-blue-ink); font-weight: 600; box-shadow: var(--si-shadow-1); }
.mode-tab:hover:not(.active) { color: var(--si-ink-1); }
.ghost-btn { padding: 5px 10px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-control); background: var(--si-surface-1); color: var(--si-blue-ink); font: var(--si-font-meta); cursor: pointer; }
.ghost-btn:hover { background: var(--si-blue-tint); border-color: var(--si-brand-line); }
.close-btn { display: grid; place-items: center; width: 32px; height: 32px; border: 0; border-radius: var(--si-radius-control); background: transparent; color: var(--si-ink-3); cursor: pointer; }
.close-btn:hover { background: var(--si-hover-bg); color: var(--si-ink-1); }

.reader-body { flex: 1; min-height: 0; display: grid; grid-template-columns: 268px minmax(0, 1fr); }
.file-list { display: flex; flex-direction: column; min-height: 0; background: var(--si-surface-1); border-right: 1px solid var(--si-hair); }
.list-head { flex: none; padding: 10px 14px; font: var(--si-font-badge); color: var(--si-ink-3); border-bottom: 1px solid var(--si-hair-faint); }
.file-list > ul { flex: 1; min-height: 0; overflow: auto; list-style: none; margin: 0; padding: 6px; display: flex; flex-direction: column; gap: 4px; }
.group-scroll { flex: 1; min-height: 0; overflow: auto; padding: 6px; display: flex; flex-direction: column; gap: 10px; }
.file-group { display: flex; flex-direction: column; gap: 4px; }
.group-title { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 4px 8px; border-radius: var(--si-radius-sm); background: var(--si-surface-2); font: var(--si-font-caption); font-weight: 600; color: var(--si-ink-2); }
.group-title span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.group-title small { flex: none; font: var(--si-font-badge); color: var(--si-ink-3); font-weight: 400; }
.file-group ul { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 3px; }
.group-empty { margin: 2px 10px 4px; font: var(--si-font-caption); color: var(--si-ink-4); }
.file-item { width: 100%; display: flex; flex-direction: column; gap: 3px; padding: 9px 10px; border: 1px solid transparent; border-inline-start: 2px solid transparent; border-radius: var(--si-radius-sm); background: transparent; text-align: start; cursor: pointer; color: var(--si-ink-2); }
.file-item:hover { background: var(--si-hover-bg); }
.file-item.active { background: var(--si-blue-tint); border-inline-start-color: var(--si-brand); color: var(--si-ink-1); }
.file-item.unsupported .fname { color: var(--si-ink-3); }
.fname { font: var(--si-font-label-sm); font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.file-item.active .fname { font-weight: 600; color: var(--si-blue-ink); }
.fmeta { display: flex; justify-content: space-between; gap: 8px; font: var(--si-font-badge); color: var(--si-ink-4); }
.empty-list { margin: 16px; font: var(--si-font-meta); color: var(--si-ink-3); }

.viewer { display: flex; flex-direction: column; min-width: 0; min-height: 0; }
.toolbar { flex: none; display: flex; align-items: center; flex-wrap: wrap; gap: 8px 14px; padding: 8px 16px; background: var(--si-surface-1); border-bottom: 1px solid var(--si-hair); }
.tb-group { display: inline-flex; align-items: center; gap: 4px; }
.tb-btn { display: inline-flex; align-items: center; gap: 4px; min-height: 30px; padding: 4px 9px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-sm); background: var(--si-surface-1); color: var(--si-ink-2); font: var(--si-font-meta); cursor: pointer; }
.tb-btn:hover:not(:disabled) { background: var(--si-surface-2); color: var(--si-ink-1); }
.tb-btn[aria-pressed="true"] { background: var(--si-blue-tint); border-color: var(--si-brand-line); color: var(--si-blue-ink); font-weight: 600; }
.tb-btn:disabled { color: var(--si-ink-4); cursor: default; }
.page-num, .zoom-num { padding: 0 6px; font: var(--si-font-meta); color: var(--si-ink-2); font-variant-numeric: tabular-nums; white-space: nowrap; }
.tb-note { margin-inline-start: auto; font: var(--si-font-caption); color: var(--si-ink-4); }
.word-banner { flex: 1; font: var(--si-font-meta); color: var(--si-warn-ink); background: var(--si-warn-soft); padding: 4px 10px; border-radius: var(--si-radius-sm); }

.stage { flex: 1; min-height: 0; overflow: auto; background: var(--si-stage); padding: 20px; display: flex; justify-content: center; align-items: flex-start; }
.paper-wrap { display: flex; justify-content: center; align-items: flex-start; min-width: 100%; padding: 12px 0 36px; }
.paper-wrap img { display: block; max-width: none; height: auto; background: var(--si-paper); border-radius: var(--si-radius-sm); box-shadow: var(--si-paper-shadow); transform-origin: center center; transition: transform var(--si-d2) var(--si-ease-out); }

.structured-stage { align-items: flex-start; }
.structured-paper { width: min(820px, 100%); padding: 28px 36px; background: var(--si-paper); color: var(--si-paper-ink); border-radius: var(--si-radius-sm); box-shadow: var(--si-paper-shadow); font: var(--si-font-reading); }
.structured-paper h3 { margin: 0 0 16px; padding-bottom: 10px; border-bottom: 1px solid var(--si-hair); font: var(--si-font-h3); color: var(--si-ink-1); }
.s-node { margin: 0 0 10px; white-space: pre-wrap; overflow-wrap: anywhere; }
.s-node.heading { margin-top: 18px; font-weight: 600; color: var(--si-ink-1); }
.s-row { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); border-bottom: 1px solid var(--si-hair-faint); }
.s-row:first-child, .s-block + .s-row { border-top: 1px solid var(--si-hair); }
.s-row .s-node { margin: 0; padding: 6px 8px; font: var(--si-font-meta); color: var(--si-ink-2); }

.unsupported-stage { align-items: center; }
.unsupported-card { max-width: 440px; padding: 28px 32px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-card); background: var(--si-surface-1); text-align: center; color: var(--si-ink-3); display: grid; gap: 10px; justify-items: center; }
.unsupported-card h3 { margin: 0; font: var(--si-font-h3); color: var(--si-ink-1); word-break: break-all; }
.unsupported-card p { margin: 0; font: var(--si-font-body); }
.stage-msg { margin: auto; font: var(--si-font-body); color: var(--si-ink-3); }
.stage-msg.warn { color: var(--si-warn-ink); }

@media (max-width: 900px) {
  .reader-body { grid-template-columns: minmax(0, 1fr); grid-template-rows: 160px minmax(0, 1fr); }
  .file-list { border-right: 0; border-bottom: 1px solid var(--si-hair); }
}
</style>

<style>
.bid-reader-dialog.el-dialog { padding: 0; overflow: hidden; border-radius: var(--si-radius-card); }
.bid-reader-dialog .el-dialog__header { display: none; }
.bid-reader-dialog .el-dialog__body { padding: 0; }
</style>
