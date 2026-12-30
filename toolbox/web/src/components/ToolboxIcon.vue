<script setup lang="ts">
/**
 * 定稿单色线框图标（1:1 取自《页面对照册.html》各画面 SVG 路径）。
 */
export type IconName =
  | 'plus'
  | 'minus'
  | 'arrow-ur'
  | 'arrow-left'
  | 'arrow-right'
  | 'chevron-up'
  | 'chevron-down'
  | 'chevron-left'
  | 'chevron-right'
  | 'close'
  | 'check'
  | 'monitor'
  | 'server'
  | 'clock'
  | 'swap'
  | 'download'
  | 'print'
  | 'fit'
  | 'alert'

const PATHS: Record<IconName, string> = {
  plus: 'M5 12h14M12 5v14',
  minus: 'M5 12h14',
  'arrow-ur': 'M5 19 19 5M6 5h13v13',
  'arrow-left': 'M19 12H5m7-7-7 7 7 7',
  'arrow-right': 'M5 12h14M12 5l7 7-7 7',
  'chevron-up': 'M6 15l6-6 6 6',
  'chevron-down': 'M6 9l6 6 6-6',
  'chevron-left': 'M15 6l-6 6 6 6',
  'chevron-right': 'M9 6l6 6-6 6',
  close: 'M6 6l12 12M18 6 6 18',
  check: 'M4 12l5 5L20 6',
  monitor: 'M4 4h16q2 0 2 2v10H2V6q0-2 2-2ZM8 20h8m-4-4v4',
  server: 'M4 4h16q1 0 1 2v4H3V6q0-2 1-2Zm-1 10h18v4q0 2-1 2H4q-1 0-1-2ZM7 7h.1M7 17h.1',
  clock: 'M12 7v6l3 2M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0',
  swap: 'M3 7h17l-4-4M21 17H4l4 4',
  download: 'M12 3v12M7 10l5 5 5-5M4 15v5h16v-5',
  print: 'M6 8V3h12v5M6 17H2V9h20v8h-4M6 14h12v7H6ZM18 11h1',
  fit: 'M3 9V3h6m6 0h6v6m0 6v6h-6m-6 0H3v-6',
  alert: 'M12 9v4m0 4h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z',
}

defineProps<{ name: IconName }>()
</script>

<template>
  <svg
    class="si-ic"
    viewBox="0 0 24 24"
    stroke="currentColor"
    fill="none"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
  >
    <path :d="PATHS[name]" />
  </svg>
</template>
