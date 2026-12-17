<script setup lang="ts">
import InvoiceModeTabs from '@/components/invoice/InvoiceModeTabs.vue'
import InvoiceQuickCheck from '@/components/invoice/InvoiceQuickCheck.vue'
import { useAuthStore } from '@/stores/auth'
import { batchPage, quickCheckPage } from '@/utils/permissions'

const auth = useAuthStore()
</script>

<template>
  <section v-if="auth.can(...quickCheckPage.perms)" class="invoice-page invoice-check-page si-stagger">
    <header class="invoice-page-head">
      <h1 class="entry-title">{{ batchPage.label }}</h1>
      <InvoiceModeTabs />
    </header>
    <InvoiceQuickCheck :key="auth.user?.id" standalone />
  </section>
</template>

<style scoped>
:global(body:has(.invoice-check-page)) { min-width: 0; }
</style>
