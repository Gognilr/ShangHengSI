<script setup lang="ts">
import InvoicePageHead from '@/components/invoice/InvoicePageHead.vue'
import InvoiceQuickCheck from '@/components/invoice/InvoiceQuickCheck.vue'
import { useAuthStore } from '@/stores/auth'
import { quickCheckPage } from '@/utils/permissions'

const auth = useAuthStore()
</script>

<template>
  <section v-if="auth.can(...quickCheckPage.perms)" class="invoice-page invoice-check-page">
    <InvoicePageHead mode="check" />
    <InvoiceQuickCheck :key="auth.user?.id" standalone />
  </section>
</template>
