<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Search } from '@lucide/vue'
import type { OaPicker, OaSamplePage } from '@/api/invoiceOa'

const props = defineProps<{ page: OaSamplePage; busy: boolean; checking: boolean }>()
const emit = defineEmits<{ request: [picker: OaPicker]; change: [] }>()
const search = ref('')
const selected = ref<number | null>(null)
const matches = computed(() => {
  const key = search.value.trim().toUpperCase()
  return props.page.items.filter(item => item.order_number.toUpperCase().includes(key))
})
const chosen = computed(() => matches.value.find(item => item.index === selected.value))
const hasMore = computed(() => props.page.next_offset < props.page.total)
watch(search, () => { selected.value = null; emit('change') })
watch(selected, () => emit('change'))
function verify() {
  if (props.busy || !chosen.value) return
  const { index, proof } = chosen.value
  emit('request', { index, proof, revision: props.page.revision })
}
</script>

<template>
  <div class="picker">
    <div class="filter">
      <el-input v-model="search" aria-label="筛选报销单号" placeholder="输入报销单号，筛选已读取的单据" maxlength="128" autocomplete="off" clearable>
        <template #prefix><Search :size="16" aria-hidden="true" /></template>
      </el-input>
      <span role="status">已读取 {{ page.next_offset }} / {{ page.total }} 条 · 匹配 {{ matches.length }} 条</span>
    </div>
    <div v-if="matches.length" role="radiogroup" aria-label="选择报销单" class="options">
      <label v-for="item in matches" :key="item.index" :class="{ chosen: selected === item.index }">
        <input v-model="selected" type="radio" name="sample" :value="item.index" :disabled="busy" />
        <span>{{ item.order_number }}</span>
        <small>第 {{ item.index + 1 }} 条</small>
      </label>
    </div>
    <p v-else-if="search.trim()" role="status">已读取的单号中没有匹配项。{{ hasMore ? '可继续读取下一批。' : '请核对来源或缩短日期范围再查。' }}</p>
    <p v-if="page.skipped" class="caution">{{ page.skipped }} 条无法确定单号，已跳过。请核对申报编号映射。</p>
    <div class="actions">
      <el-button v-if="hasMore" @click="emit('request', { offset: page.next_offset, revision: page.revision })">继续读取</el-button>
      <el-button type="primary" :disabled="busy || !chosen" @click="verify">{{ checking ? '正在验证…' : '验证详情和附件' }}</el-button>
      <span v-if="chosen">已选 {{ chosen.order_number }}</span>
    </div>
    <p>只显示本次 OA 返回的已结束流程。未找到单据不代表它不在日期范围内。</p>
  </div>
</template>

<style scoped>
.picker { display: grid; min-width: 0; gap: 12px; color: var(--si-ink-3); font: var(--si-font-body); }
.filter, .actions { display: flex; gap: 8px 12px; align-items: center; flex-wrap: wrap; }
.actions span, .options span { overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
.actions :deep(.el-button) { margin: 0; }
.options { border: 1px solid var(--si-hair); border-radius: var(--si-radius-control); max-height: 212px; overflow-y: auto; }
.options label { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: center; gap: 12px; padding: 10px 12px; color: var(--si-ink-1); cursor: pointer; }
.options label + label { border-top: 1px solid var(--si-hair-faint); }
.options label:hover { background: var(--si-card-2); }
.options label.chosen { background: var(--si-blue-tint); color: var(--si-blue-ink); font-weight: 600; }
.options label:focus-within { outline: 2px solid var(--si-focus); outline-offset: -2px; }
.options input { margin: 0; width: 16px; height: 16px; accent-color: var(--si-brand); }
small { color: var(--si-ink-3); font: var(--si-font-meta); }
p { margin: 0; }
.caution { color: var(--si-warn-ink); }
</style>
