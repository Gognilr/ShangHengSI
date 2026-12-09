<script setup lang="ts">
import SiBadge from '@/components/ui/SiBadge.vue'
defineProps<{mode?: 'server' | 'local'}>()
</script>
<template><SiBadge :tone="mode === 'local' ? 'brand' : 'neutral'" class="original-badge">{{ mode === 'local' ? '本地保留' : '服务器保留' }}</SiBadge></template>
