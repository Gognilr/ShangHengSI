<script setup lang="ts">
import { ref, watch } from 'vue'
import { releaseNotesApi, type ReleaseNote } from '@/api/releaseNotes'
import { useAuthStore } from '@/stores/auth'
import SettingSection from '@/components/SettingSection.vue'
import ReleaseHighlights from '@/components/ReleaseHighlights.vue'
const auth = useAuthStore()
const items = ref<ReleaseNote[]>([]), state = ref<'loading' | 'ready' | 'error'>('loading')
const retry = ref(0)
watch(() => [auth.user?.id, auth.version, retry.value] as const, async ([owner, version], _, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  items.value = []; state.value = 'loading'
  try {
    const data = await releaseNotesApi.list()
    if (!current) return
    if (data.user_id !== owner || data.server_version !== version) { state.value = 'error'; return }
    items.value = data.items; state.value = 'ready'
  } catch { if (current) state.value = 'error' }
}, { immediate: true })
</script>

<template>
  <SettingSection title="版本更新">
    <template v-if="auth.version" #actions><span class="current-label">当前服务器版本 · V{{ auth.version }}</span></template>
    <p v-if="state === 'loading'" role="status">正在读取更新说明…</p>
    <div v-else-if="state === 'error'" role="status">暂时无法读取更新说明。<el-button link type="primary" @click="retry++">重试</el-button></div>
    <p v-else-if="!items.length">此服务器版本暂未提供更新说明。</p>
    <details v-for="entry in items" :key="entry.version" :open="entry.version === auth.version">
      <summary><span class="num">V{{ entry.version }}</span><span>{{ entry.title }}</span>
        <small v-if="entry.version === auth.version">当前版本</small></summary>
      <ReleaseHighlights :note="entry" />
    </details>
  </SettingSection>
</template>

<style scoped>
p { margin: 0; color: var(--si-ink-3); }
details { padding: 10px 12px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); min-width: 0; }
details[open] { background: var(--si-surface-2); }
summary { cursor: pointer; color: var(--si-ink-1); font: var(--si-font-body); overflow-wrap: anywhere; }
summary > span, summary > small { margin-inline-start: 8px; }
summary .num { color: var(--si-blue-ink); font-weight: 600; white-space: nowrap; }
details[open] summary { margin-bottom: 10px; }
.current-label, small { padding: 3px 7px; border-radius: var(--si-radius-badge); background: var(--si-blue-tint); color: var(--si-blue-ink); font: var(--si-font-meta); }
</style>
