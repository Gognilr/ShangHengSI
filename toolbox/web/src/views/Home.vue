<script setup lang="ts">
import { computed, ref } from 'vue'
import { Compass, Eraser, FileText, HardDrive, ReceiptText, Server } from '@lucide/vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import FilePicker from '../components/FilePicker.vue'
import { formatBytes } from '../api/toolbox'
import { useToolboxState } from '../composables/useToolboxState'
import { classifySelectedFiles, type FileClassification, type ToolTarget } from '../utils/fileRouting'

const emit = defineEmits<{
  openTool: [target: ToolTarget, files?: File[]]
  clearAll: []
}>()

const { capabilities, capabilitiesError, stagedFiles } = useToolboxState()

const pendingChoice = ref<FileClassification | null>(null)
const noticeMessage = ref('')

const pdfLimits = computed(() => capabilities.value.limits.pdf)
const cadLimits = computed(() => capabilities.value.limits.cad)
const invoiceLimits = computed(() => capabilities.value.limits.invoice)
const pdfAvailable = computed(() => capabilities.value.service.pdf_available)

function handleFilesSelected(files: File[]) {
  noticeMessage.value = ''
  const result = classifySelectedFiles(files)

  if (result.kind === 'unsupported') {
    pendingChoice.value = null
    noticeMessage.value = result.message
    return
  }

  if (result.kind === 'cad') {
    pendingChoice.value = null
    emit('openTool', 'cad', result.acceptedFiles.slice(0, 1))
    return
  }

  if (result.kind === 'invoice_only') {
    pendingChoice.value = null
    emit('openTool', 'invoice', result.acceptedFiles)
    return
  }

  // PDF、图片或混合文件：留在首页由用户明确选择入口，不自动上传
  pendingChoice.value = result
}

function chooseTarget(target: ToolTarget) {
  if (!pendingChoice.value) return
  const files = pendingChoice.value.acceptedFiles
  pendingChoice.value = null
  emit('openTool', target, files)
}

function clearSelection() {
  pendingChoice.value = null
  noticeMessage.value = ''
  emit('clearAll')
}
</script>

<template>
  <main class="home-page">
    <section class="home-hero">
      <div class="hero-copy">
        <h1>匿名工具箱</h1>
        <p class="hero-desc">
          无需登录，不留存账号或历史记录。CAD 看图与发票打印全程在浏览器本机完成；通用 PDF 仅在您点击“开始内网处理”后送往公司内网临时处理，下完即删。
        </p>
      </div>
      <div class="hero-actions">
        <button
          type="button"
          class="tb-btn"
          :disabled="!pendingChoice && !stagedFiles.length"
          @click="clearSelection"
        >
          <Eraser :size="16" />清空本次文件
        </button>
      </div>
    </section>

    <SiNotice
      v-if="capabilitiesError"
      type="warning"
      title="未能读取内网 PDF 服务状态"
      :description="capabilitiesError + '（CAD 看图与发票打印仍可在本机正常使用）'"
    />

    <SiNotice
      v-else-if="!pdfAvailable"
      type="warning"
      title="PDF 内网处理暂不可用"
      :description="capabilities.service.pdf_unavailable_reason || 'CAD 看图与发票打印仍可在本机使用。'"
    />

    <section class="picker-section" aria-label="选择文件">
      <FilePicker @select="handleFilesSelected" />

      <SiNotice
        v-if="noticeMessage"
        type="warning"
        :title="noticeMessage"
      />

      <div v-if="pendingChoice" class="choice-card" role="region" aria-label="选择处理方式">
        <div class="choice-head">
          <strong>已选 {{ pendingChoice.acceptedFiles.length }} 个文件（未上传）</strong>
          <span class="choice-msg">{{ pendingChoice.message }}</span>
        </div>
        <div class="choice-files">
          <span v-for="file in pendingChoice.acceptedFiles.slice(0, 6)" :key="file.name + file.size" class="file-chip">
            {{ file.name }} · {{ formatBytes(file.size) }}
          </span>
          <span v-if="pendingChoice.acceptedFiles.length > 6" class="file-chip">
            等共 {{ pendingChoice.acceptedFiles.length }} 个文件
          </span>
        </div>
        <div class="choice-actions">
          <button
            v-if="pendingChoice.kind === 'pdf_choice' || pendingChoice.kind === 'image_choice'"
            type="button"
            class="tb-btn tb-btn-primary"
            :disabled="!pdfAvailable"
            @click="chooseTarget('pdf')"
          >
            <FileText :size="16" />
            {{ pendingChoice.kind === 'image_choice' ? '图片转 PDF（内网临时处理）' : '处理 PDF（内网临时处理）' }}
          </button>
          <button
            v-if="pendingChoice.kind === 'pdf_choice' || pendingChoice.kind === 'image_choice'"
            type="button"
            class="tb-btn"
            @click="chooseTarget('invoice')"
          >
            <ReceiptText :size="16" />打印发票（仅本机）
          </button>
          <button type="button" class="tb-btn tb-btn-sm" @click="clearSelection">取消</button>
        </div>
      </div>
    </section>

    <section class="entry-grid" aria-label="工具入口">
      <article class="entry-card" @click="emit('openTool', 'pdf')">
        <div class="entry-top">
          <span class="entry-icon is-pdf" aria-hidden="true"><FileText :size="22" :stroke-width="1.75" /></span>
          <span class="tb-pill tb-pill-lan"><Server :size="12" />内网临时处理</span>
        </div>
        <h2>PDF 工具</h2>
        <p class="entry-desc">
          合并、提取重排、删页、旋转、拆分 ZIP、压缩、文字/图片水印、已知口令加解密与 PDF/图片互转。
        </p>
        <ul class="entry-meta">
          <li>单件 ≤ {{ formatBytes(pdfLimits.max_single_file_bytes) }}，单批 ≤ {{ pdfLimits.max_batch_files }} 件 / {{ formatBytes(pdfLimits.max_batch_bytes) }} / {{ pdfLimits.max_batch_pages }} 页</li>
          <li>仅点击“开始内网处理”后上传，结果最多保留 {{ Math.round(pdfLimits.result_ttl_seconds / 60) }} 分钟，下完即删</li>
        </ul>
        <div class="entry-foot">
          <button type="button" class="tb-btn tb-btn-primary" @click.stop="emit('openTool', 'pdf')">
            进入 PDF 工作台
          </button>
        </div>
      </article>

      <article class="entry-card" @click="emit('openTool', 'cad')">
        <div class="entry-top">
          <span class="entry-icon is-cad" aria-hidden="true"><Compass :size="22" :stroke-width="1.75" /></span>
          <span class="tb-pill tb-pill-local"><HardDrive :size="12" />仅本机 · 不上传</span>
        </div>
        <h2>CAD 看图与出图</h2>
        <p class="entry-desc">
          离线打开 DWG / DXF 图纸，缩放平移、图层控制、模型与布局切换，按矢量引擎生成 PDF 预览打印。
        </p>
        <ul class="entry-meta">
          <li>每次 1 张图纸，上限 {{ formatBytes(cadLimits.max_file_bytes) }}</li>
          <li>图纸、字体与出图全程在浏览器本机运行，不发往服务器</li>
        </ul>
        <div class="entry-foot">
          <button type="button" class="tb-btn" @click.stop="emit('openTool', 'cad')">
            进入 CAD 看图
          </button>
        </div>
      </article>

      <article class="entry-card" @click="emit('openTool', 'invoice')">
        <div class="entry-top">
          <span class="entry-icon is-inv" aria-hidden="true"><ReceiptText :size="22" :stroke-width="1.75" /></span>
          <span class="tb-pill tb-pill-local"><HardDrive :size="12" />仅本机 · 不上传</span>
        </div>
        <h2>发票打印</h2>
        <p class="entry-desc">
          复用商衡本机发票排版引擎，支持 PDF、OFD、XML、JPG、PNG 散件选票、本机查重、拼版预览、打印与副本下载。
        </p>
        <ul class="entry-meta">
          <li>单件 ≤ {{ formatBytes(invoiceLimits.max_single_bytes) }}，累计 ≤ {{ invoiceLimits.max_files }} 件 / {{ formatBytes(invoiceLimits.max_total_bytes) }}</li>
          <li>仅本页有效，不接发票后台或账号清单，文件名与内容均不出浏览器</li>
        </ul>
        <div class="entry-foot">
          <button type="button" class="tb-btn" @click.stop="emit('openTool', 'invoice')">
            进入发票打印
          </button>
        </div>
      </article>
    </section>
  </main>
</template>

<style scoped>
.home-page {
  width: min(1240px, 100%);
  margin: 0 auto;
  padding: 36px 40px 56px;
  display: flex;
  flex-direction: column;
  gap: 28px;
}
.home-hero {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 24px;
}
.hero-copy h1 {
  margin: 0;
  font-size: 28px;
  line-height: 36px;
  font-weight: 600;
  color: var(--si-ink-1);
  letter-spacing: -0.01em;
}
.hero-desc {
  margin: 8px 0 0;
  max-width: 760px;
  font: var(--si-font-reading);
  color: var(--si-ink-2);
}
.picker-section {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.choice-card {
  padding: 18px 22px;
  border-radius: var(--si-radius-md);
  border: 1px solid var(--si-brand-line);
  background: var(--si-surface-1);
  box-shadow: var(--si-shadow-1);
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.choice-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 10px;
}
.choice-head strong {
  font-size: 15px;
  color: var(--si-ink-1);
}
.choice-msg {
  font: var(--si-font-aux);
  color: var(--si-ink-3);
}
.choice-files {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.file-chip {
  padding: 4px 10px;
  border-radius: var(--si-radius-xs);
  background: var(--si-surface-2);
  color: var(--si-ink-2);
  font: var(--si-font-aux);
}
.choice-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
.entry-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 16px;
}
.entry-card {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 24px;
  border-radius: var(--si-radius-lg);
  border: 1px solid var(--si-hair);
  background: var(--si-surface-1);
  box-shadow: var(--si-shadow-1);
  cursor: pointer;
  transition: transform 200ms ease, box-shadow 200ms ease, border-color 200ms ease;
}
.entry-card:hover {
  transform: translateY(-3px);
  box-shadow: var(--si-shadow-2);
  border-color: var(--si-hair-strong);
}
.entry-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.entry-icon {
  width: 44px;
  height: 44px;
  border-radius: 12px;
  display: grid;
  place-items: center;
}
.entry-icon.is-pdf {
  background: var(--si-m-pdf-soft);
  color: var(--si-m-pdf);
}
.entry-icon.is-cad {
  background: var(--si-m-cad-soft);
  color: var(--si-m-cad);
}
.entry-icon.is-inv {
  background: var(--si-m-inv-soft);
  color: var(--si-m-inv);
}
.entry-card h2 {
  margin: 0;
  font-size: 18px;
  line-height: 26px;
  font-weight: 600;
  color: var(--si-ink-1);
}
.entry-desc {
  margin: 0;
  font: var(--si-font-body);
  color: var(--si-ink-2);
}
.entry-meta {
  margin: 0;
  padding-left: 16px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font: var(--si-font-aux);
  color: var(--si-ink-3);
}
.entry-foot {
  margin-top: auto;
  padding-top: 6px;
}
@media (max-width: 1080px) {
  .home-page {
    padding: 24px 24px 40px;
  }
  .entry-grid {
    grid-template-columns: 1fr;
  }
  .home-hero {
    flex-direction: column;
    align-items: flex-start;
  }
}
</style>
