<script setup lang="ts">
import { computed, ref } from 'vue'
import { FileText } from '@lucide/vue'
import type { ReviewFlow, RunDetail } from '@/api/runs'
import SentDrawer from '@/components/result/SentDrawer.vue'
import { NOT_SENT, redactionCategoryLabel } from '@/utils/labels'
import { formatDateTime } from '@/utils/time'

/** 结果页工具条上的外发回执：只展示所选审核轮次的服务器记录。 */
const props = defineProps<{ run: Pick<RunDetail, 'id' | 'receipt' | 'restore_stats' | 'flow'>; fileNames: string[] }>()
const sentOpen = ref(false)
const popOpen = ref(false)

// 早期被拦截轮次可能只留下 outbound_block，不能把缺失的数字展示成零。
const receipt = computed(() => typeof props.run.receipt?.protected_total === 'number' ? props.run.receipt : null)
const flow = computed(() => props.run.flow)
const statusLabels: Record<ReviewFlow['state'], string> = {
  confirmed: '模型已回复', unconfirmed: '有送达未确认的请求', blocked: '有请求被拦截',
  no_record: '暂无发送尝试记录', legacy_unknown: '外发状态未记录',
}
const status = computed(() => statusLabels[flow.value?.state ?? 'legacy_unknown'])
const restored = computed(() => props.run.restore_stats.restored ?? 0)
const marked = computed(() => props.run.restore_stats.marked ?? 0)
const invented = computed(() => props.run.restore_stats.invented ?? 0)
const categories = computed(() => Object.entries(receipt.value?.protected ?? {}).filter(([, n]) => n > 0))
const notSent = computed(() => {
  const parts = [`原件 · ${props.fileNames.join('、')}`]
  for (const [key, n] of Object.entries(receipt.value?.not_sent ?? {})) if (n > 0) parts.push(`${NOT_SENT[key] ?? key} ${n}`)
  return parts.join(' · ')
})

function openSent() {
  popOpen.value = false
  sentOpen.value = true
}
</script>

<template>
  <div class="receipt-wrap">
    <el-popover v-model:visible="popOpen" trigger="click" placement="bottom-start" :width="360" popper-class="receipt-pop">
      <template #reference>
        <button type="button" class="strip" aria-haspopup="dialog" :aria-expanded="popOpen">
          <FileText class="icon" :size="14" :stroke-width="1.75" aria-hidden="true" />
          <span>{{ status }}</span><span v-if="receipt" class="dot recheck">·</span>
          <span v-if="receipt" class="recheck">已保护 {{ receipt.protected_total }} 处</span>
          <!-- V31Q-87：只写计数。比例会把“模型只提到一个文件中没有的代号”显示成“还原 0%”，像是还原失败 -->
          <template v-if="restored"><span class="dot">·</span><span>还原 {{ restored }}</span></template>
          <template v-if="marked"><span class="dot">·</span><span class="marked">标出 {{ marked }}</span></template>
        </button>
      </template>
      <dl class="rows">
        <dt>回执范围</dt><dd>仅本轮文件审核，不含追问和其他轮次。</dd>
        <dt>模型网关</dt>
        <dd>
          <template v-if="flow?.confirmed">已有 {{ flow.confirmed }} 次请求收到模型回复。发送内容经出口复检。</template>
          <template v-if="flow?.unconfirmed">有 {{ flow.unconfirmed }} 次发送尝试未确认送达，不能断定未外发。</template>
          <template v-if="flow?.blocked">{{ flow.blocked }} 次请求在发送前被拦截。</template>
          <template v-if="!flow || flow.state === 'legacy_unknown'">本轮缺少足以判断外发情况的记录。</template>
          <template v-else-if="flow.state === 'no_record'">暂无发送尝试记录，不能据此断定未外发。</template>
        </dd>
        <template v-if="receipt">
          <template v-if="receipt.calls > 0"><dt>已回复调用</dt>
          <dd>{{ receipt.model ?? '—' }} · {{ formatDateTime(receipt.sent_at) }} · {{ receipt.calls }} 次 · 共 {{ receipt.chars }} 字</dd></template>
          <dt>服务器已保护</dt>
          <dd>
            {{ receipt.protected_total }} 处
            <span class="chips"><span v-for="[cat, n] in categories" :key="cat" class="chip">{{ redactionCategoryLabel(cat) }} {{ n }}</span></span>
          </dd>
          <template v-if="receipt.kept > 0"><dt>不确定项</dt><dd>保留原文 {{ receipt.kept }} 组</dd></template>
          <template v-if="receipt.date_shifted || receipt.ratios_sent">
            <dt>处理</dt>
            <dd>{{ [receipt.date_shifted && '日期已整体平移', receipt.ratios_sent && '附带本地财务比率'].filter(Boolean).join(' · ') }}</dd>
          </template>
          <dt>排除的内容</dt>
          <dd>{{ notSent }}</dd>
          <template v-if="receipt.coverage_scope_unknown"><dt>审核覆盖</dt><dd>基准轮只有部分结果，原覆盖范围未核实。</dd></template>
          <template v-else-if="receipt.coverage_gap_count !== undefined"><dt>审核覆盖</dt>
            <dd v-if="receipt.coverage_gap_count">有 {{ receipt.coverage_gap_count }} 处未答、失败或无法判断，详见覆盖说明。</dd>
            <dd v-else>覆盖记录中未列出缺口。</dd></template>
          <dt>出口复检</dt>
          <dd>{{ receipt.rechecks }} 次 · 拦截 {{ receipt.blocked }} 次</dd>
          <dt>服务器还原</dt>
          <dd v-if="restored || marked">已还原 {{ restored }} 处<template v-if="marked > 0">；标出 {{ marked }} 处模型写法无法对应到原文<template v-if="invented > 0">（其中 {{ invented }} 处是模型自造的代号，对照表里没有）</template>，见虚线标记</template></dd>
          <dd v-else>没有已还原或待标记的条目</dd>
        </template>
      </dl>
      <el-button v-if="flow?.confirmed" link type="primary" class="sent-link" @click="openSent">查看已回复请求的审核文字</el-button>
    </el-popover>
    <SentDrawer v-model="sentOpen" :run-id="run.id" />
  </div>
</template>

<style scoped>
.receipt-wrap { display: inline-flex; min-width: 0; max-width: 100%; }
.strip { display: inline-flex; align-items: center; gap: 4px; max-width: 100%; min-width: 0; overflow: hidden; height: 28px; padding: 0 10px; border: 1px solid var(--si-hair); border-radius: var(--el-border-radius-round); background: transparent; font: var(--si-font-label-sm); color: var(--si-ink-2); font-variant-numeric: tabular-nums; white-space: nowrap; cursor: pointer; }
.strip:hover { background: var(--si-surface-2); }
.strip:focus-visible { outline: 2px solid var(--el-color-primary); outline-offset: 2px; }
.icon { color: var(--el-color-primary); }
.dot { color: var(--si-ink-3); }
.marked { color: var(--si-warn-ink); }
/* 窄工具条保留流向状态，保护数移到弹层。 */
@container result-toolbar (max-width: 1200px) { .recheck { display: none; } }
.rows { display: grid; grid-template-columns: 84px 1fr; gap: 6px 10px; margin: 0; font: var(--si-font-meta); }
.rows dt { color: var(--si-ink-3); }
.rows dd { margin: 0; color: var(--el-text-color-primary); overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
.chips { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 4px; }
.chip { padding: 0 6px; border-radius: var(--si-radius-tag); background: var(--si-surface-2); font: var(--si-font-label-sm); line-height: 20px; color: var(--si-ink-2); }
.sent-link { margin-top: 10px; padding: 0; }
</style>
