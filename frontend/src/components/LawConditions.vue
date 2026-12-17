<script setup lang="ts">
import { computed } from 'vue'
import { ArrowLeftRight, ChevronDown } from '@lucide/vue'
import type { ConditionCheck, ConditionSpan } from '@/api/runs'

const props = defineProps<{ result: ConditionCheck; contract?: string | null; law: string }>()
const reasons: Record<string, string> = {
  contract_source: '合同原句不足，请定位原文',
  law_excerpt: '引文未覆盖完整条文，暂不直接比较',
  exception: '条文或合同含适用前提或例外',
  cross_reference: '条文或合同引用其他规定，请核对',
  structure: '条款结构不明确，需人工核对',
  subject: '主体关系待确认',
  matter: '事项或对象不同，需核对',
  direction: '义务表述不同',
  start_missing: '缺少明确起算条件，暂不比较期限',
  start: '起算条件不同，期限暂不直接比较',
  deadline_missing: '两侧期限未写全，暂不比较',
  unit: '期限单位不同，暂不比较大小',
  limit: '期限限定词不同，暂不比较大小',
  deadline: '期限表述不同',
  listed_same: '所列文字一致',
}
const labels: Record<string, string> = {
  subject: '主体', matter: '事项', direction: '义务', start: '起算', deadline: '期限',
  exception: '前提或例外', cross_reference: '引用其他规定',
}
const op = computed(() => props.result.reasons.map(code => reasons[code]).filter(Boolean))
const contractText = computed(() => Array.from(props.contract ?? ''))
const lawText = computed(() => Array.from(props.law))
function snippet(chars: string[], span?: ConditionSpan | null) {
  // 码点下标来自服务端；不以 JS UTF-16 下标切原文。
  if (!span) return ''
  const [start, end] = span
  return Number.isInteger(start) && Number.isInteger(end) && start >= 0 && end > start && end <= chars.length
    ? chars.slice(start, end).join('') : ''
}
const contract = computed(() => snippet(contractText.value, props.result.contract_span))
const statute = computed(() => snippet(lawText.value, props.result.law_span))
const dimensions = computed(() => props.result.dimensions.map(d => ({
  ...d, label: labels[d.key],
  left: snippet(contractText.value, d.contract_span), right: snippet(lawText.value, d.law_span),
})).filter(d => d.label && (d.left || d.right)))
</script>

<template>
  <details class="law-conditions">
    <summary :class="{ attention: result.status !== 'same' }">
      <ArrowLeftRight :size="16" :stroke-width="1.75" aria-hidden="true" />
      <span class="heading"><strong>条件核对</strong><span>{{ op[0] || '条件需确认' }}</span></span>
      <ChevronDown class="chevron" :size="16" :stroke-width="1.75" aria-hidden="true" />
    </summary>
    <div class="condition-body">
      <ul v-if="op.length > 1" class="reasons">
        <li v-for="text in op.slice(1)" :key="text">{{ text }}</li>
      </ul>
      <div v-if="contract || statute" class="pair">
        <figure v-if="contract">
          <figcaption>合同原句</figcaption>
          <blockquote>{{ contract }}</blockquote>
        </figure>
        <figure v-if="statute">
          <figcaption>审查时条文</figcaption>
          <blockquote>{{ statute }}</blockquote>
        </figure>
      </div>
      <dl v-if="dimensions.length" class="dimensions">
        <div v-for="dim in dimensions" :key="dim.key">
          <dt>{{ dim.label }}</dt>
          <dd :class="{ attention: dim.relation === 'different' }">
            <span v-if="dim.relation === 'same' && dim.left === dim.right">两侧均为 {{ dim.left }}</span>
            <template v-else>
              <span v-if="dim.left">合同 {{ dim.left }}</span>
              <span v-if="dim.right">条文 {{ dim.right }}</span>
            </template>
          </dd>
        </div>
      </dl>
      <p class="limitation">按已存快照辅助核对。仅比较所示文字，适用性须人工判断。</p>
    </div>
  </details>
</template>

<style scoped>
.law-conditions { margin-top: 8px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); min-width: 0; }
summary { display: flex; align-items: center; gap: 8px; min-height: 36px; padding: 8px 12px; border-radius: inherit;
  cursor: pointer; background: var(--si-surface-2); color: var(--si-ink-1); font: var(--si-font-body); scroll-margin-block: 108px 64px; }
summary::-webkit-details-marker { display: none; }
summary svg { flex: none; }
summary:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; }
summary:hover { background: var(--si-hover-bg); }
.heading { display: flex; flex-wrap: wrap; gap: 2px 8px; flex: 1; min-width: 0; }
.attention { color: var(--si-warn-ink); }
[open] > summary .chevron { transform: rotate(180deg); }
.condition-body { padding: 8px 12px 12px; display: grid; gap: 12px; }
.pair { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 140px), 1fr)); gap: 8px; }
figure, blockquote, dl, dd, p, ul { margin: 0; }
figure { min-width: 0; padding: 8px; border-radius: 8px; background: var(--si-surface-2); }
figcaption { margin-bottom: 4px; font: var(--si-font-meta); color: var(--si-ink-3); }
blockquote { white-space: pre-wrap; overflow-wrap: anywhere; color: var(--si-ink-1); font: var(--si-font-reading, var(--si-font-body)); }
.dimensions { border-top: 1px solid var(--si-hair); }
.dimensions > div { display: grid; grid-template-columns: minmax(3.5em, auto) minmax(0, 1fr); gap: 8px;
  padding: 4px 0; border-bottom: 1px solid var(--si-hair-soft, var(--si-hair)); }
dt { color: var(--si-ink-3); }
dd { display: flex; flex-wrap: wrap; gap: 0 12px; white-space: pre-wrap; overflow-wrap: anywhere; }
.reasons { padding-inline-start: 1.2em; color: var(--si-warn-ink); }
.limitation { color: var(--si-ink-3); }
</style>
