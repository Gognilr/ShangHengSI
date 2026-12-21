<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts/core'
import {
  BarChart,
  HeatmapChart,
  LineChart,
  PieChart,
  type BarSeriesOption,
  type HeatmapSeriesOption,
  type LineSeriesOption,
  type PieSeriesOption,
} from 'echarts/charts'
import {
  GridComponent,
  LegendComponent,
  TooltipComponent,
  VisualMapComponent,
  type GridComponentOption,
  type LegendComponentOption,
  type TooltipComponentOption,
  type VisualMapComponentOption,
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

// 按需注册所需图表与组件，离线打包、无外网请求
echarts.use([
  BarChart,
  LineChart,
  PieChart,
  HeatmapChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  VisualMapComponent,
  CanvasRenderer,
])

export type SiChartOption = echarts.ComposeOption<
  | BarSeriesOption
  | LineSeriesOption
  | PieSeriesOption
  | HeatmapSeriesOption
  | GridComponentOption
  | TooltipComponentOption
  | LegendComponentOption
  | VisualMapComponentOption
>

const props = withDefaults(
  defineProps<{
    option: SiChartOption
    height?: string
    ariaLabel?: string
  }>(),
  {
    height: '300px',
    ariaLabel: '统计图表',
  },
)

const emit = defineEmits<{
  'chart-click': [params: echarts.ECElementEvent]
  'theme-change': []
}>()

const containerRef = ref<HTMLElement>()
let chart: echarts.ECharts | null = null
let resizeObserver: ResizeObserver | null = null
let themeObserver: MutationObserver | null = null

function applyOption() {
  if (!chart) return
  chart.setOption(props.option, { notMerge: true, lazyUpdate: true })
}

onMounted(() => {
  const el = containerRef.value
  if (!el) return
  chart = echarts.init(el, undefined, { renderer: 'canvas' })
  chart.on('click', (params) => {
    emit('chart-click', params)
  })
  applyOption()

  resizeObserver = new ResizeObserver(() => {
    chart?.resize()
  })
  resizeObserver.observe(el)

  // 监听外壳主题（data-shell）与字号（data-fs）变化，通知父组件重新读取 CSS 变量
  themeObserver = new MutationObserver(() => {
    emit('theme-change')
  })
  themeObserver.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ['data-shell', 'data-fs'],
  })
})

watch(
  () => props.option,
  () => applyOption(),
  { deep: true },
)

onBeforeUnmount(() => {
  themeObserver?.disconnect()
  themeObserver = null
  resizeObserver?.disconnect()
  resizeObserver = null
  chart?.dispose()
  chart = null
})
</script>

<template>
  <div
    ref="containerRef"
    class="si-chart"
    :style="{ height }"
    role="img"
    :aria-label="ariaLabel"
  />
</template>

<style scoped>
.si-chart {
  width: 100%;
  min-width: 0;
}
</style>
