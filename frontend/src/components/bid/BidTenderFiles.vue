<script setup lang="ts">
import { UploadCloud } from '@lucide/vue'
import type { BidFile } from '@/api/bid'
import BidFiles from './BidFiles.vue'

defineProps<{ projectId: string; files: BidFile[]; disabled: boolean; busy: boolean; canAdd: boolean; rowErrors: Record<string, string> }>()
const emit = defineEmits<{ remove: [id: string]; password: [id: string, password: string]; pick: []; drop: [event: DragEvent] }>()
</script>

<template>
  <div class="tender-files">
    <BidFiles v-if="files.length" :project-id="projectId" :files="files" :disabled="disabled" :busy="busy" :row-errors="rowErrors"
      @remove="id => emit('remove', id)" @password="(id, password) => emit('password', id, password)" />
    <button v-if="canAdd" type="button" class="si-drop slim" :disabled="disabled"
      @click="emit('pick')" @dragover.prevent @drop.prevent="!disabled && emit('drop', $event)">
      <UploadCloud :size="18" :stroke-width="1.75" aria-hidden="true" /><span>{{ files.length ? '加入发标单位一览表、答疑或补遗文件' : '拖入招标文件，或点击选择' }}</span>
    </button>
  </div>
</template>

<style scoped>
.si-drop.slim { flex-direction: row; justify-content: center; gap: 10px; width: 100%; margin-top: 12px; padding: 10px 12px; color: var(--si-ink-2); font: var(--si-font-label); }
.slim:disabled { cursor: not-allowed; opacity: .65; }
</style>
