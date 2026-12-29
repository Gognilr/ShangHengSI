<script setup lang="ts">
import { computed, ref } from 'vue'
import ToolCard from '../components/ToolCard.vue'
import ToolboxIcon from '../components/ToolboxIcon.vue'
import { CATEGORY_TABS, TOOL_CATALOG } from '../catalog/toolCatalog'
import { useToolboxState } from '../composables/useToolboxState'

const {
  capabilitiesError,
  state,
  isToolInstalled,
  getToolAvailability,
  loadCapabilities,
  openFilesForMatching,
  openDocumentTool,
  openCad,
  openInvoice,
  setCategory,
} = useToolboxState()

const fileInputRef = ref<HTMLInputElement>()
const dragOver = ref(false)

const currentTab = computed(() => CATEGORY_TABS[state.activeCategory] ?? CATEGORY_TABS[0])

const visibleSingleList = computed(() => {
  const ids = currentTab.value.toolIds ?? []
  return ids.filter(id => isToolInstalled(id)).map(id => TOOL_CATALOG[id]).filter(Boolean)
})

const visibleGroups = computed(() => {
  const groups = currentTab.value.groups ?? []
  return groups
    .map(g => ({
      title: g.title,
      tools: g.toolIds.filter(id => isToolInstalled(id)).map(id => TOOL_CATALOG[id]).filter(Boolean),
    }))
    .filter(g => g.tools.length > 0)
})

function triggerPick() {
  fileInputRef.value?.click()
}

function onFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const picked = input.files ? Array.from(input.files) : []
  input.value = ''
  if (picked.length) openFilesForMatching(picked)
}

function onDrop(event: DragEvent) {
  dragOver.value = false
  const dropped = event.dataTransfer?.files ? Array.from(event.dataTransfer.files) : []
  if (dropped.length) openFilesForMatching(dropped)
}

function handleSelectTool(toolId: string) {
  const origin = state.activeCategory === 4 ? 'all' : 'home'
  openDocumentTool(toolId, origin)
}
</script>

<template>
  <div>
    <input
      ref="fileInputRef"
      type="file"
      multiple
      accept=".pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.jpg,.jpeg,.png,.dwg,.dxf,.ofd,.xml"
      class="si-hidden-input"
      aria-label="选择要处理的文件"
      @change="onFileChange"
    />

    <!-- 首行三入口：2.08fr / 1fr / 1fr，整块单一交互目标，不嵌套按钮 -->
    <div class="si-intro">
      <button
        type="button"
        class="si-feature si-hero"
        :class="{ 'is-dragover': dragOver }"
        @click="triggerPick"
        @dragover.prevent="dragOver = true"
        @dragleave.prevent="dragOver = false"
        @drop.prevent="onDrop"
      >
        <span class="si-title">拖入文件，匹配工具</span>
        <span class="si-desc">选择后不会自动上传</span>
        <span class="si-action">
          <ToolboxIcon name="plus" />选择文件
        </span>
        <svg class="si-art" viewBox="0 0 225 180" aria-hidden="true">
          <use href="#si-folder" />
        </svg>
      </button>

      <button
        type="button"
        class="si-feature si-cad"
        @click="openCad(undefined, 'all')"
      >
        <strong>CAD 看图 <ToolboxIcon name="arrow-ur" /></strong>
        <span class="si-desc">打开 DWG、DXF 图纸</span>
        <span class="si-local">
          <ToolboxIcon name="monitor" />仅本机
        </span>
        <svg class="si-art" viewBox="0 0 155 110" aria-hidden="true">
          <use href="#si-plan" />
        </svg>
      </button>

      <button
        type="button"
        class="si-feature si-bill"
        @click="openInvoice(undefined, 'all')"
      >
        <strong>发票打印 <ToolboxIcon name="arrow-ur" /></strong>
        <span class="si-desc">多张排版，合并打印</span>
        <span class="si-local">
          <ToolboxIcon name="monitor" />仅本机
        </span>
        <svg class="si-art" viewBox="0 0 155 110" aria-hidden="true">
          <use href="#si-inv" />
        </svg>
      </button>
    </div>

    <!-- 若能力接口不可达，提示重试但不阻塞本机 CAD 与发票 -->
    <div v-if="capabilitiesError" class="si-box si-bar" style="margin-top:14px">
      <div class="si-mini">内网处理服务暂不可达（{{ capabilitiesError }}），CAD 看图与发票打印仍可在本机使用。</div>
      <button type="button" class="si-outline" @click="loadCapabilities(true)">重新检测</button>
    </div>

    <!-- 五个固定分类标签 -->
    <div class="si-group si-bar">
      <nav class="si-cats" aria-label="工具分类">
        <button
          v-for="tab in CATEGORY_TABS"
          :key="tab.index"
          type="button"
          class="si-tab"
          :aria-pressed="state.activeCategory === tab.index"
          @click="setCategory(tab.index)"
        >
          {{ tab.label }}
        </button>
      </nav>
      <span class="si-meta">
        <ToolboxIcon name="server" />内网临时处理，下载后删除
      </span>
    </div>

    <!-- 全部工具分组视图 -->
    <template v-if="currentTab.groups">
      <template v-for="group in visibleGroups" :key="group.title">
        <h2 class="si-set">{{ group.title }}</h2>
        <div class="si-grid">
          <ToolCard
            v-for="tool in group.tools"
            :key="tool.id"
            :tool="tool"
            :disabled="!getToolAvailability(tool.id).available"
            :reason="getToolAvailability(tool.id).reason"
            @select="handleSelectTool"
          />
        </div>
      </template>
    </template>

    <!-- 常用工具 / PDF 编辑 / 格式转换 / 文字与表格 -->
    <div v-else class="si-grid">
      <ToolCard
        v-for="tool in visibleSingleList"
        :key="tool.id"
        :tool="tool"
        :disabled="!getToolAvailability(tool.id).available"
        :reason="getToolAvailability(tool.id).reason"
        @select="handleSelectTool"
      />
    </div>
  </div>
</template>
