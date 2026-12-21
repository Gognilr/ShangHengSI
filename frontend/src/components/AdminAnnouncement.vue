<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import { announcements, type Announcement } from '@/api/announcements'
import { useAuthStore } from '@/stores/auth'
import { formatDateTime } from '@/utils/time'
import SiNotice from '@/components/ui/SiNotice.vue'

const auth = useAuthStore()
const current = ref<Announcement | null>(null)
const error = ref('')
const busy = ref(false)
let live = true
let pending = false
let timer: ReturnType<typeof setInterval>

const previewUrls = computed(() => (current.value?.images ?? []).map(img => img.url))

async function poll() {
  const owner = auth.user?.id
  if (!owner || current.value || pending || document.hidden || auth.mustChangePassword) return
  pending = true
  try {
    const notice = await announcements.next()
    if (live && owner === auth.user?.id && !document.hidden && !current.value &&
        !Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"]')).some(el => el.getClientRects().length)) {
      current.value = notice
    }
  } catch { /* 通知接口短时不可用，保持其他业务可用。 */ }
  finally { pending = false }
}

async function acknowledge() {
  if (!current.value || busy.value) return
  busy.value = true
  error.value = ''
  try {
    await announcements.acknowledge(current.value.id)
    current.value = null
  } catch { error.value = '未能同步已读，请重试。' }
  finally { busy.value = false }
}

onMounted(() => {
  void poll()
  timer = setInterval(poll, 15_000)
  document.addEventListener('visibilitychange', poll)
})
onBeforeUnmount(() => {
  live = false
  clearInterval(timer)
  document.removeEventListener('visibilitychange', poll)
})
</script>

<template>
  <el-dialog v-if="current" :model-value="true" :title="current.title" width="min(580px, calc(100vw - 32px))"
             align-center append-to-body :close-on-click-modal="false" :show-close="!busy"
             :close-on-press-escape="!busy" @update:model-value="!$event && acknowledge()">
    <p class="source">管理员通知 · {{ formatDateTime(current.published_at) }}</p>
    <p class="message">{{ current.message }}</p>
    <div v-if="current.images?.length" class="image-grid" :class="{ 'is-single': current.images.length === 1 }">
      <el-image
        v-for="(img, idx) in current.images"
        :key="img.id"
        :src="img.url"
        :preview-src-list="previewUrls"
        :initial-index="idx"
        fit="cover"
        preview-teleported
        class="notice-image"
        alt="通知附图"
      />
    </div>
    <SiNotice v-if="error" type="warning" :title="error" :closable="false" />
    <template #footer><el-button type="primary" :loading="busy" @click="acknowledge">知道了</el-button></template>
  </el-dialog>
</template>

<style scoped>
.source { margin: 0; color: var(--si-ink-3); font: var(--si-font-meta); }
.message { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 45dvh; overflow: auto; }
.image-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
  gap: 10px;
  margin-top: 12px;
}
.image-grid.is-single { grid-template-columns: 1fr; }
.notice-image {
  width: 100%;
  height: 160px;
  border-radius: 10px;
  border: 1px solid var(--si-hair);
  background: var(--si-sunken);
  overflow: hidden;
  cursor: zoom-in;
}
.image-grid.is-single .notice-image { height: auto; max-height: 360px; }
</style>
