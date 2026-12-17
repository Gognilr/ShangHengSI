<script setup lang="ts">
import { computed } from 'vue'
import { Copy } from '@lucide/vue'
import { ElMessage } from 'element-plus'
import type { QuickCheckOrder } from '@/api/invoiceFolder'
import { useAuthStore } from '@/stores/auth'

const props = defineProps<{ order: QuickCheckOrder }>()
const auth = useAuthStore()
const allowed = computed(() => auth.can('content.invoice_audit_view', 'content.invoice_audit'))
const number = computed(() => {
  if (props.order.order_number_masked === true && /^••••.{0,4}$/u.test(props.order.order_number ?? '')) {
    return props.order.order_number
  }
  return allowed.value && props.order.order_number_masked === false ? props.order.order_number : null
})
const canCopy = computed(() => !!number.value && allowed.value && props.order.order_number_masked === false)
async function copy() {
  if (!canCopy.value || !number.value) return
  try {
    await navigator.clipboard.writeText(number.value)
    ElMessage.success('已复制 OA 表单号')
  } catch {
    ElMessage.warning('未能自动复制，可选中表单号手动复制')
  }
}
</script>

<template>
  <span class="number">
    <b v-if="number" :class="{ masked: order.order_number_masked }"><bdi>{{ number }}</bdi></b>
    <span v-else>{{ order.order_number ? '—' : 'OA 未返回编号' }}</span>
    <button v-if="canCopy" type="button" :aria-label="`复制 OA 表单号 ${number}`" title="复制 OA 表单号" @click="copy">
      <Copy :size="15" :stroke-width="1.75" aria-hidden="true" />
    </button>
  </span>
</template>

<style scoped>
.number { display: inline-flex; align-items: center; gap: 3px; min-width: 0; max-width: 100%; font: var(--si-font-meta); color: var(--si-ink-3); overflow-wrap: anywhere; }
.number b { color: var(--si-blue-ink); font: var(--si-font-label); font-weight: 600; font-variant-numeric: tabular-nums; user-select: text; }
.number b.masked { color: var(--si-ink-3); font-weight: 500; }
.number button { flex: none; display: inline-grid; place-items: center; width: 30px; height: 30px; padding: 0; border: 0; background: transparent; color: var(--si-blue-ink); border-radius: var(--si-radius-sm); cursor: pointer; }
.number button:hover { background: var(--si-blue-tint); }
.number button:focus-visible { outline: 2px solid var(--si-focus); }
</style>
