<script setup lang="ts">
import SiBadge from '@/components/ui/SiBadge.vue'
import type { ReleaseNote } from '@/api/releaseNotes'
defineProps<{ note: ReleaseNote }>()
</script>

<template>
  <ul class="changes">
    <li v-for="change in note.changes" :key="change.title">
      <div class="change-title">{{ change.title }} <SiBadge v-if="change.surface === 'windows'" tone="neutral">仅 Windows</SiBadge></div>
      <p>{{ change.detail }}</p>
    </li>
  </ul>
</template>

<style scoped>
.changes { list-style: none; padding: 0; margin: 0; }
.changes li { padding: 12px 0; border-bottom: 1px solid var(--si-hair); }
.changes li:first-child { padding-top: 0; }
.changes li:last-child { padding-bottom: 0; border-bottom: 0; }
.change-title { display: flex; align-items: center; gap: 8px; font: var(--si-font-h3); color: var(--si-ink-1); }
.changes p { margin: 4px 0 0; font: var(--si-font-body); color: var(--si-ink-2); }
</style>
