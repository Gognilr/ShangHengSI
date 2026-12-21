<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { ImagePlus, X } from '@lucide/vue'
import { announcements, type AdminAnnouncementItem } from '@/api/announcements'
import { ApiError } from '@/api/http'
import { formatDateTimeMinute } from '@/utils/time'
import SettingSection from '@/components/SettingSection.vue'
import SiNotice from '@/components/ui/SiNotice.vue'

interface PendingImage {
  key: string
  file: File
  previewUrl: string
  sizeText: string
}

const MAX_IMAGES = 5
const MAX_BYTES = 5 * 1024 * 1024
const ALLOWED_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp'])

const open = ref(false)
const title = ref('')
const content = ref('')
const pendingImages = ref<PendingImage[]>([])
const dragging = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)
const imageTip = ref('')

const busy = ref(false)
const error = ref('')
const receipt = ref('')

const history = ref<AdminAnnouncementItem[]>([])
const historyLoading = ref(false)
const historyError = ref('')

let attempted: { id: string; signature: string } | undefined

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
      rejected.push(`最多附加 ${MAX_IMAGES} 张图片`)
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
  if (busy.value) return
  if (event.dataTransfer?.files?.length) addFiles(event.dataTransfer.files)
}

function onPaste(event: ClipboardEvent) {
  if (busy.value) return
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

function draftSignature(draftTitle: string, draftMessage: string, files: File[]): string {
  const filesSig = files.map(f => `${f.name}:${f.size}:${f.lastModified}`).join('|')
  return `${draftTitle}\n${draftMessage}\n${filesSig}`
}

async function loadHistory() {
  historyLoading.value = true
  historyError.value = ''
  try {
    history.value = await announcements.listAdmin()
  } catch (e) {
    historyError.value = e instanceof ApiError ? e.message : '无法加载近期通知记录。'
  } finally {
    historyLoading.value = false
  }
}

async function send() {
  const draftTitle = title.value.trim()
  const draftMessage = content.value.trim()
  if (!draftTitle || !draftMessage || busy.value) return
  busy.value = true
  error.value = ''
  receipt.value = ''
  try {
    const files = pendingImages.value.map(item => item.file)
    const sig = draftSignature(draftTitle, draftMessage, files)
    if (!attempted || attempted.signature !== sig) {
      attempted = { id: crypto.randomUUID(), signature: sig }
    }
    const published = await announcements.send(attempted.id, draftTitle, draftMessage, files)
    attempted = undefined
    receipt.value = `已向全体账号发布「${published.title}」${published.images.length ? `（含 ${published.images.length} 张附图）` : ''}`
    open.value = false
    title.value = ''
    content.value = ''
    clearPendingImages()
    void loadHistory()
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : '未收到发布回执，请核对后重试。'
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  void loadHistory()
})

onBeforeUnmount(() => {
  clearPendingImages()
})
</script>

<template>
  <SettingSection title="管理员通知" description="向全体账号发送通知。在线用户收到弹窗，离线用户下次登录查看。" stacked>
    <template #actions><el-button @click="open = true">发送通知</el-button></template>
    <SiNotice v-if="receipt" type="success" :title="receipt" :closable="false" />

    <div class="history-block">
      <div class="history-head">
        <h3>近期已发布通知</h3>
        <el-button link :loading="historyLoading" @click="loadHistory">刷新</el-button>
      </div>
      <SiNotice v-if="historyError" type="warning" :title="historyError" :closable="false" />
      <p v-else-if="!historyLoading && !history.length" class="muted">暂无已发布的通知。</p>
      <div v-else class="table-wrap">
        <table class="notice-table">
          <thead>
            <tr>
              <th>标题</th>
              <th class="col-img">附图</th>
              <th class="col-time">发布时间</th>
              <th class="col-read">已读进度</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in history" :key="item.id">
              <td class="col-title">{{ item.title }}</td>
              <td class="col-img">
                <span v-if="item.image_count > 0" class="img-pill">{{ item.image_count }} 张</span>
                <span v-else class="muted">—</span>
              </td>
              <td class="col-time num">{{ formatDateTimeMinute(item.published_at) }}</td>
              <td class="col-read num">
                <span>{{ item.read_count }} / {{ item.total_active_users }}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </SettingSection>

  <el-dialog v-model="open" title="发送全体通知" width="min(560px, calc(100vw - 32px))" align-center append-to-body
             :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy"
             @closed="error = ''; imageTip = ''">
    <div class="dialog-body" @paste="onPaste">
      <label class="field">标题<el-input v-model="title" maxlength="80" :disabled="busy" /></label>
      <label class="field">正文<el-input v-model="content" type="textarea" :rows="5" maxlength="2000" :disabled="busy" /></label>

      <div class="field">
        <span>附图（可选，最多 {{ MAX_IMAGES }} 张，默认保留 180 天）</span>
        <div
          class="drop-zone"
          :class="{ 'is-dragging': dragging, 'is-disabled': busy || pendingImages.length >= MAX_IMAGES }"
          role="button"
          tabindex="0"
          @click="!busy && pendingImages.length < MAX_IMAGES && fileInput?.click()"
          @keydown.enter.prevent="!busy && pendingImages.length < MAX_IMAGES && fileInput?.click()"
          @keydown.space.prevent="!busy && pendingImages.length < MAX_IMAGES && fileInput?.click()"
          @dragover.prevent="dragging = true"
          @dragleave.prevent="dragging = false"
          @drop.prevent="onDrop"
        >
          <ImagePlus :size="18" :stroke-width="1.75" />
          <span>点击选图、拖拽至此，或直接 Ctrl+V 粘贴截图</span>
          <small>支持 PNG / JPEG / WebP，单张不超过 5 MB</small>
        </div>
        <input ref="fileInput" type="file" accept="image/png,image/jpeg,image/webp" multiple class="sr-only" @change="onPickFiles" />
        <p v-if="imageTip" class="img-tip" role="alert">{{ imageTip }}</p>

        <div v-if="pendingImages.length" class="thumb-grid">
          <div v-for="img in pendingImages" :key="img.key" class="thumb-card">
            <img :src="img.previewUrl" :alt="img.file.name || '待上传截图'" />
            <button type="button" class="thumb-remove" aria-label="移除图片" :disabled="busy" @click.stop="removeImage(img.key)">
              <X :size="14" :stroke-width="2" />
            </button>
            <span class="thumb-size">{{ img.sizeText }}</span>
          </div>
        </div>
      </div>

      <SiNotice v-if="error" type="warning" :title="error" :closable="false" />
    </div>
    <template #footer>
      <el-button :disabled="busy" @click="open = false">取消</el-button>
      <el-button type="primary" :loading="busy" :disabled="!title.trim() || !content.trim()" @click="send">发送给全体账号</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.dialog-body { display: grid; gap: 14px; }
.field { display: grid; gap: 6px; font-size: 14px; color: var(--si-ink-1); }
.history-block { display: grid; gap: 10px; margin-top: 8px; }
.history-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.history-head h3 { margin: 0; font-size: 15px; font-weight: 600; color: var(--si-ink-1); }
.table-wrap { overflow-x: auto; border: 1px solid var(--si-hair); border-radius: 12px; background: var(--si-surface-1); }
.notice-table { width: 100%; border-collapse: collapse; font-size: 14px; }
.notice-table th,
.notice-table td { padding: 10px 14px; text-align: left; border-bottom: 1px solid var(--si-hair-faint); }
.notice-table tr:last-child td { border-bottom: none; }
.notice-table th { font-size: 13px; font-weight: 500; color: var(--si-ink-3); background: var(--si-card-2); }
.col-title { color: var(--si-ink-1); max-width: 340px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.col-img { width: 84px; white-space: nowrap; }
.col-time { width: 156px; color: var(--si-ink-2); white-space: nowrap; }
.col-read { width: 112px; color: var(--si-ink-1); white-space: nowrap; }
.num { font-variant-numeric: tabular-nums; }
.img-pill { display: inline-flex; align-items: center; padding: 2px 8px; border-radius: 999px; font-size: 12px; font-weight: 500; background: var(--si-blue-tint); color: var(--si-blue-ink); }
.muted { margin: 0; font-size: 14px; color: var(--si-ink-3); }

.drop-zone {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
  padding: 16px 12px;
  border: 1.5px dashed var(--si-hair-strong);
  border-radius: 10px;
  background: var(--si-card-2);
  color: var(--si-ink-2);
  font-size: 14px;
  cursor: pointer;
  transition: border-color .2s, background-color .2s;
}
.drop-zone small { font-size: 13px; color: var(--si-ink-3); }
.drop-zone:hover:not(.is-disabled),
.drop-zone:focus-visible:not(.is-disabled),
.drop-zone.is-dragging {
  border-color: var(--si-brand-2);
  background: var(--si-blue-tint);
  outline: none;
}
.drop-zone.is-disabled { opacity: 0.6; cursor: not-allowed; }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0, 0, 0, 0); border: 0; }
.img-tip { margin: 0; font-size: 13px; color: var(--si-danger-ink); }

.thumb-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(92px, 1fr)); gap: 10px; margin-top: 4px; }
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
  border: none;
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
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  background: var(--si-island-bg);
  color: var(--si-island-ink);
}
</style>
