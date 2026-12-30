<script setup lang="ts">
import { computed, ref } from 'vue'
import ToolCard from '../components/ToolCard.vue'
import ToolboxIcon from '../components/ToolboxIcon.vue'
import { formatBytes } from '../api/toolbox'
import { TOOL_CATALOG } from '../catalog/toolCatalog'
import { useToolboxState } from '../composables/useToolboxState'
import { classifySelectedFiles, getFileBadgeStyle } from '../utils/fileRouting'

const {
  selectedFiles,
  isToolInstalled,
  getToolAvailability,
  loadCapabilities,
  openFilesForMatching,
  appendSelectedFiles,
  removeSelectedFileAt,
  openDocumentTool,
  openCad,
  openInvoice,
  goHome,
} = useToolboxState()

const fileInputRef = ref<HTMLInputElement>()
const appendInputRef = ref<HTMLInputElement>()
const expanded = ref(false)
const retryingCaps = ref(false)

const classification = computed(() => classifySelectedFiles(selectedFiles.value))

const allMatchedTools = computed(() =>
  classification.value.allToolIds
    .filter(id => isToolInstalled(id))
    .map(id => TOOL_CATALOG[id])
    .filter(Boolean),
)

const displayedTools = computed(() => {
  if (expanded.value) return allMatchedTools.value
  return allMatchedTools.value.slice(0, 8)
})

const invoiceCompatibleFiles = computed(() =>
  selectedFiles.value.filter(f => /\.(pdf|ofd|xml|jpg|jpeg|png)$/i.test(f.name)),
)

const hasUnavailableMatchedTool = computed(() =>
  allMatchedTools.value.some(t => !getToolAvailability(t.id, classification.value.documentFiles).available),
)

function triggerRepick() {
  fileInputRef.value?.click()
}

function triggerAppend() {
  appendInputRef.value?.click()
}

function onRepick(event: Event) {
  const input = event.target as HTMLInputElement
  const picked = input.files ? Array.from(input.files) : []
  input.value = ''
  if (picked.length) {
    expanded.value = false
    openFilesForMatching(picked)
  }
}

function onAppend(event: Event) {
  const input = event.target as HTMLInputElement
  const picked = input.files ? Array.from(input.files) : []
  input.value = ''
  if (picked.length) {
    expanded.value = false
    appendSelectedFiles(picked)
  }
}

async function handleRetryCapabilities() {
  retryingCaps.value = true
  try {
    await loadCapabilities(true)
  } finally {
    retryingCaps.value = false
  }
}

function openSingleCad(file: File) {
  openCad([file], 'match')
}

function openDocumentSubset() {
  if (classification.value.documentFiles.length) {
    openFilesForMatching(classification.value.documentFiles)
  }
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
      aria-label="重新选择文件"
      @change="onRepick"
    />
    <input
      ref="appendInputRef"
      type="file"
      multiple
      accept=".pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.jpg,.jpeg,.png,.dwg,.dxf,.ofd,.xml"
      class="si-hidden-input"
      aria-label="追加文件"
      @change="onAppend"
    />

    <!-- 顶栏：返回首页 + 标题 + 未上传标签 -->
    <div class="si-bar si-head">
      <div class="si-line">
        <button type="button" class="si-return" @click="goHome()">
          <ToolboxIcon name="arrow-left" />首页
        </button>
        <h1>适用工具</h1>
      </div>
      <span class="si-tag si-teal">
        <ToolboxIcon name="monitor" />未上传
      </span>
    </div>

    <!-- 已选文件卡片 -->
    <div class="si-box">
      <div class="si-bar">
        <h2>已选 {{ selectedFiles.length }} 个文件</h2>
        <div class="si-line">
          <button type="button" class="si-return" @click="triggerAppend">
            <ToolboxIcon name="plus" />追加文件
          </button>
          <button type="button" class="si-return" @click="triggerRepick">
            <ToolboxIcon name="plus" />重新选择
          </button>
        </div>
      </div>
      <div class="si-line si-picks">
        <span
          v-for="(file, idx) in selectedFiles"
          :key="`${file.name}-${file.size}-${idx}`"
          class="si-chip"
          :title="file.name"
        >
          <span class="si-chip-name">{{ file.name }}</span>
          <button
            type="button"
            class="si-sm"
            :aria-label="`移除${file.name}`"
            @click="removeSelectedFileAt(idx)"
          >
            <ToolboxIcon name="close" />
          </button>
        </span>
      </div>

      <!-- 逐项说明不支持的文件，不静默跳过 -->
      <div v-if="classification.rejectedFiles.length" class="si-warn-box" style="margin-top:12px">
        <div v-for="(item, i) in classification.rejectedFiles" :key="i">
          {{ item.name }}：{{ item.reason }}
        </div>
      </div>
    </div>

    <!-- 冲突分组（图纸混其他文件，或 OFD/XML 混 Office） -->
    <div v-if="classification.kind === 'conflict'" class="si-box" style="margin-top:14px">
      <h2>{{ classification.conflictTitle }}</h2>
      <p class="si-desc" style="margin:5px 0 16px">{{ classification.conflictReason }}</p>
      <div class="si-line">
        <button
          v-if="classification.cadFiles.length"
          type="button"
          class="si-outline"
          @click="openSingleCad(classification.cadFiles[0])"
        >
          先看图纸（{{ classification.cadFiles[0].name }}）
        </button>
        <button
          v-if="classification.invoiceOnlyFiles.length"
          type="button"
          class="si-outline"
          @click="openInvoice(invoiceCompatibleFiles, 'match')"
        >
          先排发票（{{ invoiceCompatibleFiles.length }} 件 · 仅本机）
        </button>
        <button
          v-if="classification.documentFiles.length"
          type="button"
          class="si-action"
          @click="openDocumentSubset"
        >
          处理其余 {{ classification.documentFiles.length }} 份文档
        </button>
      </div>
    </div>

    <!-- 多张 CAD 图纸：列出供逐件打开，不静默截取首张 -->
    <div v-else-if="classification.kind === 'cad_multi'" class="si-box" style="margin-top:14px">
      <h2>{{ classification.conflictTitle }}</h2>
      <p class="si-desc" style="margin:5px 0 12px">{{ classification.conflictReason }}</p>
      <div class="si-rows">
        <div
          v-for="(file, idx) in classification.cadFiles"
          :key="`${file.name}-${idx}`"
          class="si-filerow"
        >
          <span class="si-mini">{{ idx + 1 }}</span>
          <span class="si-type" :style="{ '--c': getFileBadgeStyle(file.name).color }">
            {{ getFileBadgeStyle(file.name).label }}
          </span>
          <div class="si-text">
            <b>{{ file.name }}</b>
            <small>{{ formatBytes(file.size) }} · 仅本机打开</small>
          </div>
          <button type="button" class="si-outline" @click="openSingleCad(file)">
            打开这张图纸
          </button>
        </div>
      </div>
    </div>

    <!-- 格式全部不支持 -->
    <div v-else-if="classification.kind === 'unsupported'" class="si-box" style="margin-top:14px">
      <h2>{{ classification.conflictTitle }}</h2>
      <p class="si-desc" style="margin:5px 0 16px">{{ classification.conflictReason }}</p>
      <button type="button" class="si-action" @click="triggerRepick">重新选择文件</button>
    </div>

    <!-- 正常匹配视图（D2） -->
    <template v-else>
      <!-- 仅在本机 · 发票打印独立行 -->
      <div v-if="classification.showInvoiceHint" class="si-bar si-box" style="margin-top:14px">
        <div class="si-line">
          <span class="si-tag si-teal">
            <ToolboxIcon name="monitor" />仅在本机
          </span>
          <b>需要排版打印发票？</b>
        </div>
        <button
          type="button"
          class="si-return"
          @click="openInvoice(invoiceCompatibleFiles, 'match')"
        >
          发票打印<ToolboxIcon name="arrow-right" />
        </button>
      </div>

      <!-- 内网临时处理工具区 -->
      <div v-if="allMatchedTools.length" class="si-bar">
        <div class="si-line">
          <h2 class="si-set">内网临时处理</h2>
          <button
            v-if="hasUnavailableMatchedTool"
            type="button"
            class="si-return"
            :disabled="retryingCaps"
            @click="handleRetryCapabilities"
          >
            {{ retryingCaps ? '正在检测…' : '重新检测服务' }}
          </button>
        </div>
        <button
          v-if="allMatchedTools.length > 8"
          type="button"
          class="si-return"
          @click="expanded = !expanded"
        >
          {{ expanded ? '收起其余工具' : `查看全部 ${allMatchedTools.length} 项` }}
          <ToolboxIcon :name="expanded ? 'chevron-up' : 'chevron-down'" />
        </button>
      </div>

      <div v-if="allMatchedTools.length" class="si-grid">
        <ToolCard
          v-for="tool in displayedTools"
          :key="tool.id"
          :tool="tool"
          :disabled="!getToolAvailability(tool.id, classification.documentFiles).available"
          :reason="getToolAvailability(tool.id, classification.documentFiles).reason"
          @select="id => openDocumentTool(id, 'match', classification.documentFiles)"
        />
      </div>
    </template>
  </div>
</template>
