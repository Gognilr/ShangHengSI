<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import { ImagePlus, ShieldCheck, X } from '@lucide/vue'
import {
  feedbackApi,
  FEEDBACK_CATEGORY_LABELS,
  FEEDBACK_STATUS_LABELS,
  hasUnreadFeedbackReply,
  type FeedbackCategory,
  type FeedbackStatus,
  type UserFeedbackItem,
} from '@/api/feedback'
import { ApiError } from '@/api/http'
import SiBadge, { type BadgeTone } from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import { formatDateTimeMinute } from '@/utils/time'

interface PendingImage {
  key: string
  file: File
  previewUrl: string
  sizeText: string
}

const MAX_IMAGES = 5
const MAX_BYTES = 5 * 1024 * 1024
const ALLOWED_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp'])

const open = defineModel<boolean>({ required: true })
const route = useRoute()

const activeTab = ref<'submit' | 'mine'>('submit')
const category = ref<FeedbackCategory>('bug')
const title = ref('')
const description = ref('')
const includeContext = ref(true)
const pendingImages = ref<PendingImage[]>([])
const dragging = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)
const imageTip = ref('')
const submitting = ref(false)
const submitError = ref('')

const mineLoading = ref(false)
const mineError = ref('')
const mineItems = ref<UserFeedbackItem[]>([])
const expandedId = ref<string>('')

const hasAnyUnread = computed(() => mineItems.value.some(item => item.has_unread_reply))

function statusTone(status: FeedbackStatus): BadgeTone {
  if (status === 'resolved') return 'ok'
  if (status === 'in_progress') return 'brand'
  if (status === 'wontfix') return 'neutral'
  return 'warn'
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

function addFiles(incoming: FileList | File[]) {
  imageTip.value = ''
  const rejected: string[] = []
  for (const file of Array.from(incoming)) {
    if (pendingImages.value.length >= MAX_IMAGES) {
      rejected.push(`最多附加 ${MAX_IMAGES} 张截图`)
      break
    }
    if (!ALLOWED_TYPES.has(file.type)) {
      rejected.push(`「${file.name || '剪贴板图片'}」格式不支持，仅支持 PNG、JPEG、WebP`)
      continue
    }
    if (file.size > MAX_BYTES) {
      rejected.push(`「${file.name || '剪贴板图片'}」超过 5 MB 上限`)
      continue
    }
    if (file.size <= 0) {
      rejected.push(`「${file.name || '剪贴板图片'}」内容为空`)
      continue
    }
    pendingImages.value.push({
      key: crypto.randomUUID(),
      file,
      previewUrl: URL.createObjectURL(file),
      sizeText: formatSize(file.size),
    })
  }
  if (rejected.length) imageTip.value = rejected.join('；')
}

function onPickFiles(event: Event) {
  const input = event.target as HTMLInputElement
  if (input.files?.length) addFiles(input.files)
  input.value = ''
}

function onDrop(event: DragEvent) {
  dragging.value = false
  if (submitting.value) return
  if (event.dataTransfer?.files?.length) addFiles(event.dataTransfer.files)
}

function onPaste(event: ClipboardEvent) {
  if (activeTab.value !== 'submit' || submitting.value) return
  const items = event.clipboardData?.items
  if (!items) return
  const files: File[] = []
  for (const item of Array.from(items)) {
    if (item.kind === 'file' && item.type.startsWith('image/')) {
      const f = item.getAsFile()
      if (f) files.push(f)
    }
  }
  if (files.length) {
    event.preventDefault()
    addFiles(files)
  }
}

function removeImage(key: string) {
  const idx = pendingImages.value.findIndex(item => item.key === key)
  if (idx < 0) return
  const removed = pendingImages.value.splice(idx, 1)[0]
  if (removed) URL.revokeObjectURL(removed.previewUrl)
  imageTip.value = ''
}

function clearPendingImages() {
  for (const item of pendingImages.value) URL.revokeObjectURL(item.previewUrl)
  pendingImages.value = []
  imageTip.value = ''
}

function resetForm() {
  category.value = 'bug'
  title.value = ''
  description.value = ''
  includeContext.value = true
  submitError.value = ''
  clearPendingImages()
}

async function loadMine() {
  mineLoading.value = true
  mineError.value = ''
  try {
    const res = await feedbackApi.listMine(1, 50)
    mineItems.value = res.items
    hasUnreadFeedbackReply.value = res.items.some(i => i.has_unread_reply)
  } catch (e) {
    mineError.value = e instanceof ApiError ? e.message : '无法加载历史反馈，请稍后重试。'
  } finally {
    mineLoading.value = false
  }
}

async function toggleItem(item: UserFeedbackItem) {
  expandedId.value = expandedId.value === item.id ? '' : item.id
  if (expandedId.value === item.id && item.has_unread_reply) {
    try {
      await feedbackApi.markReplyRead(item.id)
      item.has_unread_reply = false
      item.user_read_reply_at = new Date().toISOString()
      hasUnreadFeedbackReply.value = hasAnyUnread.value
    } catch { /* 下次打开重试消红点 */ }
  }
}

async function submit() {
  const t = title.value.trim()
  const d = description.value.trim()
  if (!t || !d || submitting.value) return
  submitting.value = true
  submitError.value = ''
  try {
    await feedbackApi.submit({
      category: category.value,
      title: t,
      description: d,
      include_context: includeContext.value,
      route: includeContext.value ? route.path : undefined,
      images: pendingImages.value.map(i => i.file),
    })
    ElMessage.success('反馈已提交，感谢您的建议')
    resetForm()
    activeTab.value = 'mine'
    await loadMine()
  } catch (e) {
    submitError.value = e instanceof ApiError ? e.message : '提交失败，请稍后重试。'
  } finally {
    submitting.value = false
  }
}

watch(open, (val) => {
  if (!val) return
  submitError.value = ''
  imageTip.value = ''
  if (hasUnreadFeedbackReply.value) activeTab.value = 'mine'
  if (activeTab.value === 'mine') void loadMine()
})

watch(activeTab, (tab) => {
  if (open.value && tab === 'mine') void loadMine()
})

onBeforeUnmount(() => {
  clearPendingImages()
})
</script>

<template>
  <el-dialog
    v-model="open"
    title="问题反馈与功能建议"
    width="min(620px, calc(100vw - 32px))"
    align-center
    append-to-body
    :close-on-click-modal="false"
    :close-on-press-escape="!submitting"
    :show-close="!submitting"
  >
    <div class="feedback-shell" @paste="onPaste">
      <div class="tabs-bar" role="tablist" aria-label="反馈面板切换">
        <button
          type="button"
          role="tab"
          class="tab-btn"
          :class="{ active: activeTab === 'submit' }"
          :aria-selected="activeTab === 'submit'"
          @click="activeTab = 'submit'"
        >
          提交反馈
        </button>
        <button
          type="button"
          role="tab"
          class="tab-btn"
          :class="{ active: activeTab === 'mine' }"
          :aria-selected="activeTab === 'mine'"
          @click="activeTab = 'mine'"
        >
          <span>我的反馈</span>
          <i v-if="hasUnreadFeedbackReply" class="tab-dot" aria-label="有未读回复" />
        </button>
      </div>

      <div v-if="activeTab === 'submit'" class="tab-pane">
        <div class="field">
          <span class="field-label">反馈类型</span>
          <div class="seg" role="radiogroup" aria-label="反馈类型">
            <button
              type="button"
              role="radio"
              class="seg-btn"
              :class="{ active: category === 'bug' }"
              :aria-checked="category === 'bug'"
              :disabled="submitting"
              @click="category = 'bug'"
            >
              BUG 反馈
            </button>
            <button
              type="button"
              role="radio"
              class="seg-btn"
              :class="{ active: category === 'feature' }"
              :aria-checked="category === 'feature'"
              :disabled="submitting"
              @click="category = 'feature'"
            >
              功能需求
            </button>
          </div>
        </div>

        <label class="field">
          <span class="field-label">标题</span>
          <el-input
            v-model="title"
            maxlength="100"
            show-word-limit
            :disabled="submitting"
            placeholder="请简明概括遇到的问题或期望的功能"
          />
        </label>

        <label class="field">
          <span class="field-label">详细说明</span>
          <el-input
            v-model="description"
            type="textarea"
            :rows="4"
            maxlength="2000"
            show-word-limit
            :disabled="submitting"
            placeholder="请描述操作步骤、页面现象或预期效果"
          />
        </label>

        <div class="field">
          <span class="field-label">截图（可选，最多 {{ MAX_IMAGES }} 张，默认保留 180 天）</span>
          <div
            class="drop-zone"
            :class="{ 'is-dragging': dragging, 'is-disabled': submitting || pendingImages.length >= MAX_IMAGES }"
            role="button"
            tabindex="0"
            @click="!submitting && pendingImages.length < MAX_IMAGES && fileInput?.click()"
            @keydown.enter.prevent="!submitting && pendingImages.length < MAX_IMAGES && fileInput?.click()"
            @keydown.space.prevent="!submitting && pendingImages.length < MAX_IMAGES && fileInput?.click()"
            @dragover.prevent="dragging = true"
            @dragleave.prevent="dragging = false"
            @drop.prevent="onDrop"
          >
            <ImagePlus :size="18" :stroke-width="1.75" />
            <span>点击选图、拖拽至此，或直接 Ctrl+V 粘贴截图</span>
            <small>支持 PNG / JPEG / WebP，单张不超过 5 MB</small>
          </div>
          <input
            ref="fileInput"
            type="file"
            accept="image/png,image/jpeg,image/webp"
            multiple
            class="sr-only"
            @change="onPickFiles"
          />
          <p v-if="imageTip" class="img-tip" role="alert">{{ imageTip }}</p>

          <div v-if="pendingImages.length" class="thumb-grid">
            <div v-for="img in pendingImages" :key="img.key" class="thumb-card">
              <img :src="img.previewUrl" :alt="img.file.name || '待上传截图'" />
              <button
                type="button"
                class="thumb-remove"
                aria-label="移除截图"
                :disabled="submitting"
                @click.stop="removeImage(img.key)"
              >
                <X :size="14" :stroke-width="2" />
              </button>
              <span class="thumb-size">{{ img.sizeText }}</span>
            </div>
          </div>
        </div>

        <el-checkbox v-model="includeContext" :disabled="submitting">
          附带当前页面与客户端版本信息（不含文档原文）
        </el-checkbox>

        <p class="safety-tip">
          <ShieldCheck :size="15" :stroke-width="1.75" aria-hidden="true" />
          <span>系统不会自动附带文档原文，请勿在截图中包含涉密原文</span>
        </p>

        <SiNotice v-if="submitError" type="warning" :title="submitError" :closable="false" />
      </div>

      <div v-else class="tab-pane mine-pane">
        <SiNotice v-if="mineError" type="warning" :title="mineError" :closable="false" />
        <p v-else-if="mineLoading" class="muted">正在加载…</p>
        <p v-else-if="!mineItems.length" class="muted">您尚未提交过反馈。</p>
        <div v-else class="mine-list">
          <article v-for="item in mineItems" :key="item.id" class="mine-card" :class="{ unread: item.has_unread_reply }">
            <button type="button" class="mine-head" :aria-expanded="expandedId === item.id" @click="toggleItem(item)">
              <div class="mine-badges">
                <SiBadge :tone="item.category === 'bug' ? 'danger' : 'ai'">
                  {{ FEEDBACK_CATEGORY_LABELS[item.category] }}
                </SiBadge>
                <SiBadge :tone="statusTone(item.status)" dot>
                  {{ FEEDBACK_STATUS_LABELS[item.status] }}
                </SiBadge>
                <span v-if="item.has_unread_reply" class="unread-pill">新回复</span>
              </div>
              <span class="mine-title">{{ item.title }}</span>
              <span class="mine-meta num">
                {{ formatDateTimeMinute(item.created_at) }}
                <template v-if="item.images.length"> · {{ item.images.length }} 张图</template>
              </span>
            </button>

            <div v-if="expandedId === item.id" class="mine-body">
              <p class="mine-desc">{{ item.description }}</p>
              <div v-if="item.images.length" class="mine-images">
                <el-image
                  v-for="(img, idx) in item.images"
                  :key="img.id"
                  :src="img.url"
                  :preview-src-list="item.images.map(i => i.url)"
                  :initial-index="idx"
                  fit="cover"
                  preview-teleported
                  class="mine-image"
                  alt="反馈截图"
                />
              </div>
              <div v-if="item.admin_reply" class="reply-box">
                <div class="reply-head">
                  <strong>管理员回复</strong>
                  <span v-if="item.replied_at" class="num">{{ formatDateTimeMinute(item.replied_at) }}</span>
                </div>
                <p class="reply-text">{{ item.admin_reply }}</p>
              </div>
            </div>
          </article>
        </div>
      </div>
    </div>

    <template #footer>
      <template v-if="activeTab === 'submit'">
        <el-button :disabled="submitting" @click="open = false">取消</el-button>
        <el-button type="primary" :loading="submitting" :disabled="!title.trim() || !description.trim()" @click="submit">
          提交反馈
        </el-button>
      </template>
      <template v-else>
        <el-button @click="loadMine" :loading="mineLoading">刷新</el-button>
        <el-button type="primary" @click="open = false">关闭</el-button>
      </template>
    </template>
  </el-dialog>
</template>

<style scoped>
.feedback-shell { display: grid; gap: 14px; }
.tabs-bar { display: flex; gap: 4px; padding: 4px; border-radius: var(--si-radius-control); background: var(--si-sunken); }
.tab-btn {
  flex: 1;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  height: 34px;
  border: 0;
  border-radius: calc(var(--si-radius-control) - 2px);
  background: transparent;
  color: var(--si-ink-2);
  font: var(--si-font-label);
  cursor: pointer;
  transition: background-color var(--si-d2) var(--si-ease-out), color var(--si-d2) var(--si-ease-out);
}
.tab-btn.active { background: var(--si-surface-1); color: var(--si-ink-1); font-weight: 600; box-shadow: var(--si-shadow-1); }
.tab-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--si-danger); }

.tab-pane { display: grid; gap: 12px; }
.mine-pane { max-height: 55vh; overflow-y: auto; padding-right: 2px; }
.field { display: grid; gap: 6px; }
.field-label { font: var(--si-font-label); color: var(--si-ink-1); }

.seg { display: inline-flex; width: fit-content; gap: 4px; padding: 3px; border-radius: var(--si-radius-control); background: var(--si-sunken); }
.seg-btn {
  height: 30px;
  padding: 0 14px;
  border: 0;
  border-radius: calc(var(--si-radius-control) - 2px);
  background: transparent;
  color: var(--si-ink-2);
  font: var(--si-font-label);
  cursor: pointer;
}
.seg-btn.active { background: var(--si-surface-1); color: var(--si-blue-ink); font-weight: 600; box-shadow: var(--si-shadow-1); }
.seg-btn:disabled { opacity: 0.6; cursor: not-allowed; }

.drop-zone {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
  padding: 14px 12px;
  border: 1.5px dashed var(--si-hair-strong);
  border-radius: 10px;
  background: var(--si-card-2);
  color: var(--si-ink-2);
  font: var(--si-font-body);
  cursor: pointer;
  transition: border-color .2s, background-color .2s;
}
.drop-zone small { font: var(--si-font-meta); color: var(--si-ink-3); }
.drop-zone:hover:not(.is-disabled),
.drop-zone:focus-visible:not(.is-disabled),
.drop-zone.is-dragging {
  border-color: var(--si-brand-2);
  background: var(--si-blue-tint);
  outline: none;
}
.drop-zone.is-disabled { opacity: 0.6; cursor: not-allowed; }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0, 0, 0, 0); border: 0; }
.img-tip { margin: 0; font: var(--si-font-meta); color: var(--si-danger-ink); }

.thumb-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(88px, 1fr)); gap: 10px; }
.thumb-card {
  position: relative;
  aspect-ratio: 4 / 3;
  border-radius: 8px;
  overflow: hidden;
  border: 1px solid var(--si-hair);
  background: var(--si-sunken);
}
.thumb-card img { width: 100%; height: 100%; object-fit: cover; display: block; }
.thumb-remove {
  position: absolute;
  top: 4px;
  right: 4px;
  width: 22px;
  height: 22px;
  border: 0;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--si-island-bg);
  color: var(--si-island-ink);
  cursor: pointer;
}
.thumb-size {
  position: absolute;
  left: 4px;
  bottom: 4px;
  padding: 1px 6px;
  border-radius: 6px;
  font: var(--si-font-badge);
  font-variant-numeric: tabular-nums;
  background: var(--si-island-bg);
  color: var(--si-island-ink);
}

.safety-tip {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  padding: 8px 12px;
  border-radius: var(--si-radius-control);
  background: var(--si-zone-l);
  color: var(--si-blue-ink);
  font: var(--si-font-meta);
}

.muted { margin: 8px 0; font: var(--si-font-body); color: var(--si-ink-3); text-align: center; }
.mine-list { display: grid; gap: 10px; }
.mine-card {
  border: 1px solid var(--si-hair);
  border-radius: var(--si-radius-card);
  background: var(--si-surface-1);
  overflow: hidden;
}
.mine-card.unread { border-color: var(--si-brand-2); }
.mine-head {
  width: 100%;
  display: grid;
  gap: 6px;
  padding: 12px 14px;
  border: 0;
  background: transparent;
  text-align: left;
  cursor: pointer;
  transition: background-color var(--si-d2) var(--si-ease-out);
}
.mine-head:hover { background: var(--si-hover-bg); }
.mine-badges { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.unread-pill {
  padding: 1px 8px;
  border-radius: var(--si-radius-badge);
  background: var(--si-danger-soft);
  color: var(--si-danger-ink);
  font: var(--si-font-badge);
  font-weight: 600;
}
.mine-title { font: var(--si-font-label); font-weight: 600; color: var(--si-ink-1); }
.mine-meta { font: var(--si-font-meta); color: var(--si-ink-3); }
.num { font-variant-numeric: tabular-nums; }

.mine-body { display: grid; gap: 10px; padding: 0 14px 14px; border-top: 1px solid var(--si-hair-faint); }
.mine-desc { margin: 10px 0 0; font: var(--si-font-body); color: var(--si-ink-2); white-space: pre-wrap; overflow-wrap: anywhere; }
.mine-images { display: grid; grid-template-columns: repeat(auto-fill, minmax(110px, 1fr)); gap: 8px; }
.mine-image {
  width: 100%;
  height: 84px;
  border-radius: 8px;
  border: 1px solid var(--si-hair);
  background: var(--si-sunken);
  overflow: hidden;
  cursor: zoom-in;
}
.reply-box {
  display: grid;
  gap: 4px;
  padding: 10px 12px;
  border-radius: var(--si-radius-control);
  background: var(--si-blue-tint);
  color: var(--si-blue-ink);
}
.reply-head { display: flex; align-items: center; justify-content: space-between; font: var(--si-font-meta); }
.reply-text { margin: 0; font: var(--si-font-body); color: var(--si-ink-1); white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
