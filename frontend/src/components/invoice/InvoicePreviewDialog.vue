<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ApiError } from '@/api/http'
import type { InvoicePreviewInfo } from '@/api/invoiceFolder'
import type { OaAttachmentPreviewMember } from '@/api/invoiceSync'
import SiCardSkeleton from '@/components/ui/SiCardSkeleton.vue'
import SiNotice from '@/components/ui/SiNotice.vue'

const props = defineProps<{
  modelValue: boolean
  title: string
  subtitle?: string
  fetchInfo: () => Promise<InvoicePreviewInfo>
  fetchPage: (page: number, member?: number) => Promise<Blob>
}>()

const emit = defineEmits<{ 'update:modelValue': [open: boolean] }>()

const info = ref<InvoicePreviewInfo | null>(null)
const loading = ref(false)
const pageLoading = ref(false)
const error = ref('')
const imgUrl = ref('')
const page = ref(1)
const rotation = ref(0)
const zoom = ref(100)
const memberIndex = ref<number | null>(null)
const MIN_ZOOM = 50
const MAX_ZOOM = 300
const ZOOM_STEP = 25

let infoSeq = 0
let pageSeq = 0

function revokeUrl() {
  if (imgUrl.value) {
    URL.revokeObjectURL(imgUrl.value)
    imgUrl.value = ''
  }
}

function reset() {
  infoSeq++
  pageSeq++
  revokeUrl()
  info.value = null
  loading.value = false
  pageLoading.value = false
  error.value = ''
  page.value = 1
  rotation.value = 0
  zoom.value = 100
  memberIndex.value = null
}

function rotate() {
  rotation.value = (rotation.value + 90) % 360
}

function adjustZoom(delta: number) {
  zoom.value = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, zoom.value + delta))
}

function resetZoom() {
  zoom.value = 100
}

function toggleDoubleZoom() {
  zoom.value = zoom.value === 100 ? 200 : 100
}

function onStageWheel(e: WheelEvent) {
  if (!e.ctrlKey || !imgUrl.value) return
  e.preventDefault()
  adjustZoom(e.deltaY < 0 ? ZOOM_STEP : -ZOOM_STEP)
}

const imgStyle = computed(() => {
  const style: Record<string, string> = {}
  if (zoom.value !== 100) {
    style.width = `${zoom.value}%`
    style.maxWidth = 'none'
  }
  if (rotation.value) {
    style.transform = `rotate(${rotation.value}deg)`
  }
  return style
})

const currentMember = computed<OaAttachmentPreviewMember | null>(() => {
  if (!info.value || info.value.kind !== 'archive' || memberIndex.value == null) return null
  return info.value.members.find(m => m.index === memberIndex.value) ?? null
})

const totalPages = computed(() => {
  if (!info.value) return 0
  if (info.value.kind === 'archive') return currentMember.value?.page_count ?? 0
  return info.value.page_count
})

const sourceLabel = computed(() => {
  if (!info.value) return ''
  return info.value.source === 'local' ? '来源：本地加密留存原件' : '来源：关联 OA 报销单附件'
})

async function loadPage(nextPage: number, nextMember?: number) {
  const key = ++pageSeq
  pageLoading.value = true
  error.value = ''
  page.value = nextPage
  rotation.value = 0
  zoom.value = 100
  if (nextMember !== undefined) memberIndex.value = nextMember
  revokeUrl()
  try {
    const blob = await props.fetchPage(nextPage, nextMember)
    if (key !== pageSeq) return
    imgUrl.value = URL.createObjectURL(blob)
  } catch (e) {
    if (key === pageSeq) {
      error.value = e instanceof ApiError ? e.message : '预览画面加载失败，请稍后重试。'
    }
  } finally {
    if (key === pageSeq) pageLoading.value = false
  }
}

async function loadInfo() {
  const key = ++infoSeq
  revokeUrl()
  info.value = null
  loading.value = true
  pageLoading.value = false
  error.value = ''
  page.value = 1
  rotation.value = 0
  zoom.value = 100
  memberIndex.value = null
  try {
    const res = await props.fetchInfo()
    if (key !== infoSeq) return
    info.value = res
    if (res.kind === 'archive') {
      const first = res.members.find(m => m.preview_kind)
      if (first) {
        await loadPage(1, first.index)
      } else {
        error.value = '该压缩包内没有支持在线预览的 PDF 或图片文件。'
      }
    } else {
      await loadPage(1)
    }
  } catch (e) {
    if (key === infoSeq) {
      error.value = e instanceof ApiError ? e.message : '无法加载原件预览，请稍后重试。'
    }
  } finally {
    if (key === infoSeq) loading.value = false
  }
}

function selectMember(m: OaAttachmentPreviewMember) {
  if (!m.preview_kind) return
  void loadPage(1, m.index)
}

function goPage(delta: number) {
  const next = page.value + delta
  if (next < 1 || next > totalPages.value) return
  void loadPage(next, memberIndex.value ?? undefined)
}

watch(() => props.modelValue, (open) => {
  if (open) void loadInfo()
  else reset()
}, { immediate: true })

onBeforeUnmount(reset)
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    :title="title"
    width="min(1040px, 95vw)"
    destroy-on-close
    append-to-body
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div class="preview-shell">
      <div v-if="subtitle || sourceLabel" class="preview-meta-bar">
        <span v-if="subtitle" class="meta">{{ subtitle }}</span>
        <span v-if="sourceLabel" class="meta">{{ sourceLabel }}</span>
        <span v-if="info?.file_name" class="meta">文件名：{{ info.file_name }}</span>
      </div>

      <SiCardSkeleton v-if="loading" :count="2" />
      <SiNotice v-else-if="error && !info" type="error" title="无法在线预览" :description="error">
        <template #actions><el-button size="small" @click="loadInfo">重新加载</el-button></template>
      </SiNotice>

      <div v-else-if="info" class="preview-layout" :class="{ 'has-sidebar': info.kind === 'archive' }">
        <aside v-if="info.kind === 'archive'" class="member-list">
          <div class="member-head">压缩包成员（{{ info.members.length }}）</div>
          <button
            v-for="m in info.members"
            :key="m.index"
            type="button"
            class="member-item"
            :class="{ active: memberIndex === m.index, disabled: !m.preview_kind }"
            :disabled="!m.preview_kind"
            @click="selectMember(m)"
          >
            <span class="member-name">{{ m.name }}</span>
            <span class="member-meta">
              {{ m.ext.toUpperCase() }}
              <template v-if="m.page_count > 1"> · {{ m.page_count }} 页</template>
              <template v-else-if="!m.preview_kind"> · 不支持预览</template>
            </span>
          </button>
        </aside>

        <div class="preview-stage">
          <div class="pager">
            <template v-if="totalPages > 1">
              <el-button size="small" :disabled="page <= 1 || pageLoading" @click="goPage(-1)">上一页</el-button>
              <span class="meta">第 {{ page }} / {{ totalPages }} 页</span>
              <el-button size="small" :disabled="page >= totalPages || pageLoading" @click="goPage(1)">下一页</el-button>
            </template>
            <el-button size="small" :disabled="pageLoading || !imgUrl || zoom <= MIN_ZOOM" @click="adjustZoom(-ZOOM_STEP)">
              缩小
            </el-button>
            <el-button size="small" :disabled="pageLoading || !imgUrl || zoom === 100" @click="resetZoom">
              {{ zoom }}%
            </el-button>
            <el-button size="small" :disabled="pageLoading || !imgUrl || zoom >= MAX_ZOOM" @click="adjustZoom(ZOOM_STEP)">
              放大
            </el-button>
            <el-button size="small" :disabled="pageLoading || !imgUrl" @click="rotate">
              旋转 90°{{ rotation ? `（${rotation}°）` : '' }}
            </el-button>
          </div>

          <SiCardSkeleton v-if="pageLoading" :count="2" />
          <SiNotice v-else-if="error" type="error" title="画面加载失败" :description="error">
            <template #actions>
              <el-button size="small" @click="loadPage(page, memberIndex ?? undefined)">重试</el-button>
            </template>
          </SiNotice>
          <div v-else-if="imgUrl" class="stage-canvas" @wheel="onStageWheel">
            <img
              :src="imgUrl"
              :alt="title"
              class="stage-img"
              :class="zoom > 100 ? 'is-zoomed' : 'can-zoom'"
              :style="imgStyle"
              title="双击可快速放大或还原，按住 Ctrl 滚动鼠标滚轮可缩放"
              @dblclick="toggleDoubleZoom"
            />
          </div>
        </div>
      </div>
    </div>

    <template #footer>
      <div class="preview-footer">
        <span class="meta">在线预览图仅在内存中临时渲染，关闭弹窗即自动清除。</span>
        <el-button size="small" @click="emit('update:modelValue', false)">关闭</el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.preview-shell { display: grid; gap: 12px; font: var(--si-font-body); color: var(--si-ink-1); }
.preview-meta-bar { display: flex; flex-wrap: wrap; gap: 8px 16px; align-items: center; }
.meta { font: var(--si-font-meta); color: var(--si-ink-3); margin: 0; font-variant-numeric: tabular-nums; }
.preview-layout { display: grid; gap: 12px; min-height: 360px; }
.preview-layout.has-sidebar { grid-template-columns: minmax(210px, 260px) 1fr; }
.member-list { border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-surface-1); display: grid; align-content: start; max-height: 60vh; overflow-y: auto; }
.member-head { padding: 10px 12px; border-bottom: 1px solid var(--si-hair); font: var(--si-font-meta); font-weight: 600; color: var(--si-ink-2); }
.member-item { border: 0; border-bottom: 1px solid var(--si-hair); background: transparent; text-align: left; padding: 10px 12px; cursor: pointer; display: grid; gap: 2px; color: var(--si-ink-1); }
.member-item:last-child { border-bottom: 0; }
.member-item:hover:not(.disabled) { background: var(--si-surface-2); }
.member-item.active { background: var(--si-surface-2); color: var(--si-blue-ink); font-weight: 600; }
.member-item.disabled { opacity: 0.55; cursor: not-allowed; }
.member-name { font: var(--si-font-body); overflow-wrap: anywhere; }
.member-meta { font: var(--si-font-meta); color: var(--si-ink-3); font-variant-numeric: tabular-nums; }
.preview-stage { display: grid; gap: 10px; align-content: start; }
.pager { display: flex; align-items: center; justify-content: center; flex-wrap: wrap; gap: 10px; font-variant-numeric: tabular-nums; }
.stage-canvas { border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-surface-2); min-height: 360px; max-height: 70vh; overflow: auto; display: flex; padding: 16px; }
.stage-img { max-width: 100%; height: auto; display: block; margin: auto; border-radius: var(--si-radius-control); box-shadow: var(--si-shadow-1); background: var(--si-surface-1); transition: transform 0.15s ease; flex-shrink: 0; }
.stage-img.can-zoom { cursor: zoom-in; }
.stage-img.is-zoomed { cursor: zoom-out; }
.preview-footer { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px; }
@media (max-width: 720px) {
  .preview-layout.has-sidebar { grid-template-columns: 1fr; }
  .member-list { max-height: 180px; }
}
</style>
