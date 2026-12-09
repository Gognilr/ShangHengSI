<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import { platform } from '@/platform'
import type { TaskFile } from '@/api/tasks'
import { ApiError } from '@/api/http'
import { nativeOriginal, ORIGINAL_UPDATE, signalOriginal, supplyOriginal, type OriginalState, type OriginalUpdate } from '@/utils/originals'
import SiNotice from '@/components/ui/SiNotice.vue'

const props = defineProps<{sessionId:string; file:TaskFile}>()
const router = useRouter(), auth = useAuthStore(), state = ref<OriginalState>('ready'), busy = ref(false)
const picker = ref<HTMLInputElement>(), draft = ref(false)
let revision = 0
function context() { return [auth.user?.id, props.sessionId, props.file.id].join(':') }
async function inspect() {
  const seq = ++revision, scope = context(), f = props.file
  if (f.storage_mode !== 'local') return
  let next: OriginalState = 'ready'
  if (platform.isDesktop) {
    try { next = (await nativeOriginal(props.sessionId, f, 'status')).status } catch { next = 'error' }
  }
  if (seq === revision && context() === scope) state.value = next === 'ready' && f.temp_available === false ? 'expired' : next
}
watch(() => [context(), props.file.sha256, props.file.temp_available] as const, () => { state.value = 'ready'; busy.value = false; void inspect() }, {immediate:true})
function update(event: Event) {
  const e = (event as CustomEvent<OriginalUpdate>).detail
  if (e.ownerId === auth.user?.id && e.sessionId === props.sessionId && e.fileId === props.file.id) {
    ++revision; state.value = e.state
  }
}
onMounted(() => window.addEventListener(ORIGINAL_UPDATE, update))
onBeforeUnmount(() => { ++revision; window.removeEventListener(ORIGINAL_UPDATE, update) })
const labels: Partial<Record<OriginalState, [string,string]>> = {
  missing: ['这台电脑找不到原稿','历史审核和报告仍可查看。请选择移动后的同一份原稿重新关联。'],
  unbound: ['这台电脑尚未关联原稿','请选择同一份原稿。系统会核对文件指纹，不会改写历史结果。'],
  changed: ['所选文件和审核时的原稿不同','不能将旧建议套用到改稿。请选回匹配的原稿，或将修改后的文件作为新稿复审。'],
  unavailable: ['原稿所在位置暂不可达','请接回移动硬盘或恢复网络盘后重试。现有绑定不会被删除。'],
  expired: ['公司服务器需要临时原件','历史结果与报告仍可查看。只有预览原件、生成批注或修订等操作才需要匹配原稿。'],
  error: ['暂时无法核对原件','请检查登录状态和连接后重试。本次历史审核未受影响。'],
}
const notice = computed(() => labels[state.value])
function success(sid:string, fid:string) { signalOriginal(sid, fid, 'ready', true); ElMessage.success('已核对并临时提供匹配原件') }
async function nextDraft(sid:string) {
  window.dispatchEvent(new CustomEvent('si:original-new-draft', {detail:sid}))
  ElMessage.success('已作为新稿加入审核；旧建议未套用。')
  await router.push({path: `/assistant/${sid}`, query:{mode:'review'}})
}
async function choose(isDraft = false) {
  if (busy.value || !auth.user?.id) return
  ++revision; draft.value = isDraft
  if (!platform.isDesktop) { picker.value?.click(); return }
  const scope = context(), sid = props.sessionId, f = props.file
  busy.value = true
  try {
    const result = isDraft ? await platform.originals.upload(auth.user.id, sid, f.id)
      : await nativeOriginal(sid, f, state.value === 'expired' ? 'restore' : 'rebind')
    if (context() !== scope || result.status === 'cancelled') return
    if (result.status !== 'ready') state.value = result.status
    else if (isDraft) await nextDraft(sid)
    else success(sid, f.id)
  } catch { if (context() === scope) state.value = 'error' }
  finally { if (context() === scope) busy.value = false }
}
async function supplied(event:Event) {
  const input = event.target as HTMLInputElement, bytes = input.files?.[0]; input.value = ''
  if (!bytes || busy.value || platform.isDesktop) return
  const scope = context(), sid = props.sessionId, fid = props.file.id, asDraft = draft.value
  busy.value = true
  try {
    await supplyOriginal(sid, fid, bytes, asDraft)
    if (context() === scope) { if (asDraft) await nextDraft(sid); else success(sid, fid) }
  } catch (e) {
    if (context() === scope) state.value = e instanceof ApiError && e.code === 'FILE_SHA256_MISMATCH' ? 'changed' : 'error'
  } finally { if (context() === scope) busy.value = false }
}
async function open(where:'open'|'folder') {
  const scope=context()
  try { const r = await nativeOriginal(props.sessionId, props.file, where); if (context()===scope && r.status !== 'cancelled' && r.status !== 'ready') state.value = r.status }
  catch { if (context()===scope) state.value = 'error' }
}
</script>

<template>
  <div v-if="file.storage_mode === 'local'" class="original-notice" :data-state="state">
    <SiNotice v-if="notice" type="warning" :closable="false" :title="notice[0]" :description="notice[1]">
      <template #actions>
        <el-button v-if="state === 'unavailable' || (state === 'error' && platform.isDesktop)" size="small" :disabled="busy" @click="inspect">重试</el-button>
        <el-button v-else size="small" :disabled="busy" @click="choose(false)">{{ !platform.isDesktop ? '临时提供匹配原件' : state === 'expired' ? '临时提供原件' : '重新关联文件' }}</el-button>
        <el-button v-if="state === 'changed'" size="small" :disabled="busy" @click="choose(true)">作为新稿复审</el-button>
      </template>
    </SiNotice>
    <div v-if="platform.isDesktop && (state === 'ready' || state === 'expired')" class="local-actions">
      <el-button link size="small" @click="open('open')">打开本机原件</el-button>
      <el-button link size="small" @click="open('folder')">打开所在文件夹</el-button>
    </div>
    <input v-if="!platform.isDesktop" ref="picker" hidden type="file" aria-label="选择匹配原件或新稿" @change="supplied">
  </div>
</template>
<style scoped>
.original-notice {flex:none}.original-notice:has(.si-notice) {margin-bottom:8px}
.local-actions {display:flex;justify-content:flex-end;gap:8px;color:var(--si-ink-3)}
</style>
