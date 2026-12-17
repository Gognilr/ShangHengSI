<script setup lang="ts">
import type { QuickCheckItem, QuickCheckOrder } from '@/api/invoiceFolder'
import QuickCheckOrderNumber from './QuickCheckOrderNumber.vue'
import { quickReason, quickStatus } from './quickCheck'

defineProps<{ item: QuickCheckItem; orders: QuickCheckOrder[]; orderCount: number }>()
</script>

<template>
  <div v-if="orders.length" class="proof">
    <div class="proof-head">
      <b>关联 OA 表单（{{ orderCount }} 张）</b>
      <span v-if="orders.some(o => o.payment_status === 'paid')">OA 登记不代表银行到账</span>
    </div>
    <ul class="order-list">
      <li v-for="(order, i) in orders" :key="i">
        <span v-if="order.company || order.flow_name" class="company">{{ [order.company, order.flow_name].filter(Boolean).join(' / ') }}</span>
        <QuickCheckOrderNumber :order="order" />
        <span v-if="order.declared_date">申报 {{ order.declared_date }}</span>
        <span class="payment" :class="{ paid: order.payment_status === 'paid' }">
          {{ order.payment_status === 'paid' ? 'OA 已登记支付' : '支付待确认' }}<template v-if="order.payment_status === 'paid' && order.paid_date"> · {{ order.paid_date }}</template>
        </span>
      </li>
    </ul>
    <p v-if="orderCount > orders.length" class="scope-text">此处显示前 {{ orders.length }} 张；其余请在 OA 查看。</p>
  </div>
  <div v-else class="proof scope-text">
    <p v-if="item.covered_from && item.covered_to">本次核验共同覆盖 {{ item.covered_from }} 至 {{ item.covered_to }}</p>
    <p v-if="item.reason">{{ quickReason(item) }}</p>
    <p v-else-if="quickStatus(item) === 'paid'">OA 已登记支付，不代表银行到账。</p>
    <p v-else-if="quickStatus(item) === 'closed'">已有报销申请，请向经办人核实支付状态。</p>
    <p v-else-if="quickStatus(item) === 'not_found' && item.covered_from && item.covered_to">未查到不代表尚未报销。</p>
    <p v-else>请核对发票原件和 OA 记录。</p>
  </div>
</template>

<style scoped>
.proof { padding: 10px 14px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: color-mix(in srgb, var(--si-card-2) 80%, var(--si-blue-tint)); }
.proof-head { display: flex; justify-content: space-between; align-items: baseline; flex-wrap: wrap; gap: 4px 12px; padding-bottom: 4px; color: var(--si-ink-3); font: var(--si-font-meta); }
.proof-head b { color: var(--si-ink-1); font: var(--si-font-h4); }
.order-list { margin: 0; padding: 0; list-style: none; }
.order-list li { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 4px 12px; min-height: 34px; align-items: center; color: var(--si-ink-2); font: var(--si-font-meta); overflow-wrap: anywhere; }
.order-list li + li { border-top: 1px solid var(--si-hair-faint); }
.payment { color: var(--si-info-ink); font-weight: 500; }
.payment.paid { color: var(--si-warn-ink); }
.scope-text { color: var(--si-ink-3); font: var(--si-font-meta); }
.scope-text p, p.scope-text { margin: 3px 0; }
@container quick-results (max-width: 740px) {
  .order-list li { grid-template-columns: repeat(2, minmax(0, 1fr)); padding-block: 5px; }
  .order-list .company { grid-column: 1 / -1; }
}
@container quick-results (max-width: 420px) {
  .order-list li { grid-template-columns: minmax(0, 1fr); }
}
</style>
