<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { releaseNotesApi, type ReleaseNote } from '@/api/releaseNotes'
import ReleaseHighlights from '@/components/ReleaseHighlights.vue'
import { hasBusinessActivity } from '@/platform'
import { useAuthStore } from '@/stores/auth'

const props = defineProps<{ owner: string; version: string }>()
const auth = useAuthStore()
const note = ref<ReleaseNote | null>(null)
let waiting = true
let live = true
let timer: ReturnType<typeof setTimeout> | undefined
const interrupted = () => { waiting = false }
const inputs = ['pointerdown', 'keydown', 'drop', 'input', 'compositionstart'] as const
function stillCurrent() { return live && auth.user?.id === props.owner && auth.version === props.version && !auth.mustChangePassword && !auth.unavailable }

// 本组件只在空工作台挂载。接口慢而用户已经开始工作，本次不弹；返回工作台时重新读服务端。
onMounted(async () => {
  for (const event of inputs) window.addEventListener(event, interrupted, true)
  try {
    const data = await releaseNotesApi.list()
    const candidate = data.items.find(n => n.announce && n.version === data.pending_version && n.version === props.version)
    if (!candidate || !stillCurrent() || data.user_id !== props.owner || data.server_version !== props.version) return
    timer = setTimeout(() => {
      if (!stillCurrent() || !waiting || document.hidden || document.body.inert || hasBusinessActivity()) return
      if (document.activeElement?.matches('input,textarea,[contenteditable=true]') ||
          Array.from(document.querySelectorAll('dialog[open],[role=dialog],[aria-modal=true]')).some(el => el.getClientRects().length)) return
      note.value = candidate
    }, 250)
  } catch { /* 说明不可用时不打扰工作，更不能把读取失败记为已读。 */ }
})
onBeforeUnmount(() => {
  live = false; clearTimeout(timer)
  for (const event of inputs) window.removeEventListener(event, interrupted, true)
})

async function acknowledge() {
  const version = note.value?.version
  if (!version || !stillCurrent()) return
  note.value = null
  try { await releaseNotesApi.acknowledge(version) }
  catch { if (stillCurrent()) ElMessage.warning('已关闭，已读状态未同步；下次可能再次提醒') }
}
</script>

<template>
  <el-dialog v-if="note" :model-value="true" :title="`版本更新 · V${note.version}`" width="min(560px, calc(100vw - 32px))"
             align-center append-to-body :close-on-click-modal="false" @update:model-value="!$event && acknowledge()">
    <ReleaseHighlights :note="note" />
    <template #footer>
      <div class="announcement-footer"><span>可在「设置 → 个人 → 版本更新」回看</span><el-button type="primary" @click="acknowledge">知道了</el-button></div>
    </template>
  </el-dialog>
</template>

<style scoped>
.announcement-footer { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.announcement-footer span { font: var(--si-font-meta); color: var(--si-ink-3); text-align: left; }
</style>
