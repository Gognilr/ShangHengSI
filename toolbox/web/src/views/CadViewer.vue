<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import {
  ArrowLeft,
  Download,
  Eraser,
  Eye,
  EyeOff,
  FilePlus2,
  HardDrive,
  Layers,
  Maximize2,
  Printer,
  Ruler,
  ZoomIn,
  ZoomOut,
} from '@lucide/vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import FilePicker from '../components/FilePicker.vue'
import { formatBytes } from '../api/toolbox'
import { useToolboxState } from '../composables/useToolboxState'
import { saveBlob } from '../shims/save'
import { getFileExtension } from '../utils/fileRouting'

const props = defineProps<{
  initialFiles?: File[]
}>()

const emit = defineEmits<{
  back: []
}>()

const { capabilities, state } = useToolboxState()

interface CadLayerItem {
  name: string
  visible: boolean
  colorHex: string
}

interface CadLayoutItem {
  name: string
  isModel: boolean
}

const canvasHost = ref<HTMLElement>()
const viewerShell = ref<HTMLElement>()
const pickerRef = ref<InstanceType<typeof FilePicker>>()

const currentFile = shallowRef<File | null>(null)
const loading = ref(false)
const exporting = ref(false)
const errorMessage = ref('')
const warnings = ref<string[]>([])
const layers = ref<CadLayerItem[]>([])
const layouts = ref<CadLayoutItem[]>([])
const activeLayout = ref<string>('Model')
const unitLabel = ref<string>('图形单位')
const measureAvailable = ref(false)
const activeMeasureCmd = ref<string>('')

// 矢量出图面板与本机 PDF 预览
const plotOpen = ref(false)
const plotPreviewUrl = ref<string>('')
const plotPdfBlob = shallowRef<Blob | null>(null)
const plotNotice = ref('')
const plotOptions = reactive({
  scope: 'extents' as 'extents' | 'smart' | 'display',
  exportLayouts: true,
  paperOrientation: 'auto' as 'auto' | 'landscape' | 'portrait',
  scaleMode: 'fit' as 'fit' | 'fixed',
  scaleRatio: '1:100',
  colorMode: 'color' as 'color' | 'monochrome',
  textMode: 'vector' as 'vector' | 'text',
})

// MLightCAD 运行时引用（按需动态加载，避免阻塞首页）
let viewerModule: typeof import('@mlightcad/cad-simple-viewer') | null = null
let docManager: import('@mlightcad/cad-simple-viewer').AcApDocManager | null = null
let converterRegistered = false

const cadLimits = computed(() => capabilities.value.limits.cad)

function clearPlotPreview() {
  if (plotPreviewUrl.value) {
    URL.revokeObjectURL(plotPreviewUrl.value)
    plotPreviewUrl.value = ''
  }
  plotPdfBlob.value = null
  plotNotice.value = ''
}

async function ensureViewerInitialized() {
  if (!canvasHost.value) return
  if (!viewerModule) {
    viewerModule = await import('@mlightcad/cad-simple-viewer')
  }

  // 注册 LibreDWG 离线转换器（只注册一次）
  if (!converterRegistered) {
    const [{ AcDbDatabaseConverterManager, AcDbFileType }, { AcDbLibreDwgConverter }] = await Promise.all([
      import('@mlightcad/data-model'),
      import('@mlightcad/libredwg-converter'),
    ])
    const baseOrigin = window.location.origin + import.meta.env.BASE_URL
    const dwgWorkerUrl = `${baseOrigin}cad-assets/workers/libredwg-parser-worker.js`
    const converter = new AcDbLibreDwgConverter({
      useWorker: true,
      parserWorkerUrl: dwgWorkerUrl,
    })
    AcDbDatabaseConverterManager.instance.register(AcDbFileType.DWG, converter)
    converterRegistered = true
  }

  const baseOrigin = window.location.origin + import.meta.env.BASE_URL
  const cadAssetsBase = `${baseOrigin}cad-assets/`

  if (!docManager) {
    const existing = (viewerModule.AcApDocManager as unknown as { _instance?: import('@mlightcad/cad-simple-viewer').AcApDocManager })._instance
    if (existing) {
      docManager = existing
    } else {
      docManager = viewerModule.AcApDocManager.createInstance({
        container: canvasHost.value,
        autoResize: true,
        baseUrl: cadAssetsBase,
        useMainThreadDraw: false,
        preloadDefaultFonts: false,
        builtinOpenFileDialog: false,
        openFileProgressShowBrand: false,
        busyIndicatorHost: viewerShell.value ?? canvasHost.value,
        webworkerFileUrls: {
          mtextRender: `${cadAssetsBase}workers/mtext-renderer-worker.js`,
          dwgParser: `${cadAssetsBase}workers/libredwg-parser-worker.js`,
        },
      }) ?? null
    }
  }

  // 检查上游测量命令是否已注册，不可用则隐藏
  const cmdStack = (viewerModule.AcEdCommandStack as unknown as {
    instance?: { lookupGlobalCmd?: (name: string) => unknown }
  })?.instance
  if (cmdStack?.lookupGlobalCmd) {
    const hasDist = !!cmdStack.lookupGlobalCmd('DIST') || !!cmdStack.lookupGlobalCmd('MEASUREGEOM')
    measureAvailable.value = hasDist
  }
}

function readDrawingMetadata() {
  if (!docManager) return
  const doc = docManager.curDocument
  const db = doc?.database
  if (!db) return

  // 1. 提取图层列表
  const nextLayers: CadLayerItem[] = []
  try {
    const layerTable = db.tables.layerTable
    const iter = layerTable.newIterator()
    for (const rec of iter) {
      const rgb = rec.color?.RGB ?? 0x334155
      const hex = `#${(rgb & 0xffffff).toString(16).padStart(6, '0')}`
      nextLayers.push({
        name: rec.name,
        visible: !rec.isOff && !rec.isFrozen,
        colorHex: hex,
      })
    }
  } catch {
    /* 部分精简图纸可能无完整图层表 */
  }
  layers.value = nextLayers

  // 2. 提取模型与布局列表
  const nextLayouts: CadLayoutItem[] = [{ name: 'Model', isModel: true }]
  try {
    const layoutDict = (db as unknown as {
      dictionaries?: { layouts?: { newIterator(): Iterable<{ layoutName?: string }> } }
    }).dictionaries?.layouts
    if (layoutDict) {
      for (const layout of layoutDict.newIterator()) {
        if (layout.layoutName && layout.layoutName !== 'Model') {
          nextLayouts.push({ name: layout.layoutName, isModel: false })
        }
      }
    }
  } catch {
    /* ignore */
  }
  layouts.value = nextLayouts
  activeLayout.value = 'Model'

  // 3. 识别图形单位（不明时显示“图形单位”）
  const insunitsMap: Record<number, string> = {
    1: '英寸 (in)',
    2: '英尺 (ft)',
    4: '毫米 (mm)',
    5: '厘米 (cm)',
    6: '米 (m)',
  }
  const insunits = (db as unknown as { insunits?: number }).insunits ?? 0
  unitLabel.value = insunitsMap[insunits] ?? '图形单位'

  // 4. 检测缺外参或字体替换提示（不向外取资源）
  const nextWarnings: string[] = []
  try {
    const blockIter = db.tables.blockTable.newIterator()
    let xrefCount = 0
    for (const blk of blockIter) {
      if ((blk as unknown as { isFromExternalReference?: boolean }).isFromExternalReference) {
        xrefCount += 1
      }
    }
    if (xrefCount > 0) {
      nextWarnings.push(`检测到 ${xrefCount} 个外部参照（Xref），离线模式下不会向外拉取外部文件，相关内容可能缺失。`)
    }
  } catch {
    /* ignore */
  }

  try {
    const missingFonts = (docManager as unknown as { curView?: { missedData?: { fonts?: Record<string, number> } } })
      .curView?.missedData?.fonts
    if (missingFonts && Object.keys(missingFonts).length > 0) {
      nextWarnings.push(`以下图纸字体本地字库未包含，已使用本机中文字体替代显示（不向外下载）：${Object.keys(missingFonts).join('、')}`)
    }
  } catch {
    /* ignore */
  }

  warnings.value = nextWarnings
}

async function openCadFile(files: File[]) {
  const file = files[0]
  if (!file) return
  errorMessage.value = ''
  warnings.value = []
  clearPlotPreview()

  const ext = getFileExtension(file.name)
  if (ext !== 'dwg' && ext !== 'dxf') {
    errorMessage.value = `“${file.name}”不是 DWG 或 DXF 图纸文件。`
    return
  }
  if (file.size > cadLimits.value.max_file_bytes) {
    errorMessage.value = `“${file.name}”超过本机看图上限 ${formatBytes(cadLimits.value.max_file_bytes)}（不转服务器处理）。`
    return
  }

  currentFile.value = file
  loading.value = true
  await nextTick()

  try {
    await ensureViewerInitialized()
    if (!docManager || !viewerModule) throw new Error('CAD 查看器初始化失败。')
    const buffer = await file.arrayBuffer()
    const ok = await docManager.openDocument(file.name, buffer, {
      mode: viewerModule.AcEdOpenMode.Read,
      minimumChunkSize: 1000,
      progressiveRendering: true,
      convertAllLayouts: true,
    })
    if (!ok) {
      throw new Error('图纸解析失败，请确认文件未损坏且为标准 DWG / DXF 格式。')
    }
    readDrawingMetadata()
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : '无法在浏览器本机打开此图纸。'
  } finally {
    loading.value = false
  }
}

function toggleLayer(item: CadLayerItem) {
  if (!docManager?.curDocument?.database) return
  try {
    const rec = docManager.curDocument.database.tables.layerTable.getAt(item.name)
    if (rec) {
      item.visible = !item.visible
      rec.isOff = !item.visible
      ;(docManager.curView as unknown as { updateLayer?: (layer: unknown) => void })?.updateLayer?.(rec)
    }
  } catch {
    /* ignore */
  }
}

function switchLayout(layoutName: string) {
  if (!docManager) return
  activeLayout.value = layoutName
  try {
    const dm = docManager as unknown as {
      setActiveLayout?: (name: string) => void
      curView?: { activeLayoutName?: string; zoomToFitDrawing?: () => void }
    }
    if (typeof dm.setActiveLayout === 'function') {
      dm.setActiveLayout(layoutName)
    } else if (dm.curView) {
      dm.curView.activeLayoutName = layoutName
    }
    dm.curView?.zoomToFitDrawing?.()
  } catch {
    /* ignore */
  }
}

function zoomFit() {
  try {
    ;(docManager?.curView as unknown as { zoomToFitDrawing?: () => void })?.zoomToFitDrawing?.()
  } catch {
    /* ignore */
  }
}

function zoomStep(factor: number) {
  try {
    const view = docManager?.curView as unknown as { zoomBy?: (f: number) => void }
    view?.zoomBy?.(factor)
  } catch {
    /* ignore */
  }
}

function runMeasure(cmd: 'DIST' | 'AREA' | 'MEASUREGEOM') {
  if (!docManager || !measureAvailable.value) return
  activeMeasureCmd.value = cmd
  try {
    docManager.sendStringToExecute(cmd)
  } catch {
    activeMeasureCmd.value = ''
  }
}

/** 使用 MLightCAD 原生矢量引擎（@mlightcad/cad-pdf-core，同 cpdf）生成矢量 PDF，绝不使用截图冒充。 */
async function generateVectorPdf() {
  if (!docManager?.curDocument?.database || exporting.value) return
  exporting.value = true
  clearPlotPreview()
  errorMessage.value = ''

  try {
    const { acexPdfExportDatabase } = await import('@mlightcad/cad-pdf-core')
    const db = docManager.curDocument.database

    const bytes = await acexPdfExportDatabase(db, {
      title: currentFile.value?.name || 'CAD 出图',
      modelSpaceFit: plotOptions.scope,
      exportLayouts: plotOptions.exportLayouts,
      colorMode: plotOptions.colorMode,
      textMode: plotOptions.textMode,
      drawNoPlotLayers: false,
    })

    const copy = new Uint8Array(bytes.byteLength)
    copy.set(bytes)
    const blob = new Blob([copy.buffer], { type: 'application/pdf' })
    plotPdfBlob.value = blob
    plotPreviewUrl.value = URL.createObjectURL(blob)

    plotNotice.value = plotOptions.scaleMode === 'fixed'
      ? `已按矢量引擎生成 PDF（指定比例 ${plotOptions.scaleRatio} 需以实际纸样 100 mm 标尺核准，请勿直接按屏幕缩放估计）。`
      : '已按矢量引擎生成适合纸张的 PDF，请先核对标题栏、边角与中文标注后再打印或下载。'
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : '本机生成矢量 PDF 失败，请重试。'
  } finally {
    exporting.value = false
  }
}

async function downloadPlotPdf() {
  if (!plotPdfBlob.value) return
  const baseName = (currentFile.value?.name || 'drawing').replace(/\.(dwg|dxf)$/i, '')
  await saveBlob(plotPdfBlob.value, `${baseName}-出图.pdf`)
}

function printPlotPdf() {
  if (!plotPreviewUrl.value) return
  const iframe = document.createElement('iframe')
  iframe.style.cssText = 'position:fixed;right:-9999px;bottom:0;width:1px;height:1px;border:0;'
  iframe.src = plotPreviewUrl.value
  iframe.onload = () => {
    setTimeout(() => {
      try {
        iframe.contentWindow?.focus()
        iframe.contentWindow?.print()
        plotNotice.value = '已打开打印窗口，请在打印设置中确认“实际大小 / 100%”与纸张方向。'
      } catch {
        errorMessage.value = '未能自动调起打印窗口，请先下载 PDF 后打印。'
      } finally {
        setTimeout(() => iframe.remove(), 60_000)
      }
    }, 200)
  }
  document.body.appendChild(iframe)
}

function clearDrawing() {
  clearPlotPreview()
  plotOpen.value = false
  currentFile.value = null
  layers.value = []
  layouts.value = []
  warnings.value = []
  errorMessage.value = ''
  activeMeasureCmd.value = ''
  try {
    ;(docManager as unknown as { curDocument?: { database?: { clear?: () => void } } })?.curDocument?.database?.clear?.()
  } catch {
    /* ignore */
  }
}

watch(() => state.clearVersion, () => {
  clearDrawing()
})

onMounted(() => {
  if (props.initialFiles?.length) {
    void openCadFile(props.initialFiles)
  }
})

onBeforeUnmount(() => {
  clearPlotPreview()
  currentFile.value = null
})
</script>

<template>
  <section ref="viewerShell" class="cad-work">
    <header class="work-bar">
      <div class="bar-left">
        <button type="button" class="tb-btn tb-btn-sm" @click="emit('back')">
          <ArrowLeft :size="15" />返回首页
        </button>
        <h1>CAD 看图与出图</h1>
        <span class="tb-pill tb-pill-local"><HardDrive :size="12" />仅本机 · 不上传</span>
        <span v-if="currentFile" class="file-tag">
          {{ currentFile.name }} · {{ formatBytes(currentFile.size) }} · 单位：{{ unitLabel }}
        </span>
      </div>

      <div class="bar-right">
        <button type="button" class="tb-btn tb-btn-sm" @click="pickerRef?.openPicker()">
          <FilePlus2 :size="15" />打开图纸
        </button>
        <template v-if="currentFile">
          <button type="button" class="tb-btn tb-btn-sm" title="全图" @click="zoomFit">
            <Maximize2 :size="15" />全图
          </button>
          <button type="button" class="tb-btn tb-btn-sm" title="放大" @click="zoomStep(1.25)">
            <ZoomIn :size="15" />
          </button>
          <button type="button" class="tb-btn tb-btn-sm" title="缩小" @click="zoomStep(0.8)">
            <ZoomOut :size="15" />
          </button>
          <button
            v-if="measureAvailable"
            type="button"
            class="tb-btn tb-btn-sm"
            :class="{ 'tb-btn-primary': activeMeasureCmd === 'DIST' }"
            @click="runMeasure('DIST')"
          >
            <Ruler :size="15" />测距
          </button>
          <button
            v-if="measureAvailable"
            type="button"
            class="tb-btn tb-btn-sm"
            :class="{ 'tb-btn-primary': activeMeasureCmd === 'AREA' }"
            @click="runMeasure('AREA')"
          >
            测面积
          </button>
          <button type="button" class="tb-btn tb-btn-primary tb-btn-sm" @click="plotOpen = !plotOpen">
            <Printer :size="15" />出图 / PDF
          </button>
          <button type="button" class="tb-btn tb-btn-sm" @click="clearDrawing">
            <Eraser :size="15" />清空本次文件
          </button>
        </template>
      </div>
    </header>

    <SiNotice v-if="errorMessage" type="error" title="CAD 看图或出图提示" :description="errorMessage" />
    <SiNotice
      v-for="(w, idx) in warnings"
      :key="idx"
      type="warning"
      title="离线图纸显示说明"
      :description="w"
    />

    <div class="hidden-picker">
      <FilePicker ref="pickerRef" accept=".dwg,.dxf" :multiple="false" :compact="true" @select="openCadFile" />
    </div>

    <div v-if="!currentFile" class="empty-stage">
      <FilePicker
        accept=".dwg,.dxf"
        :multiple="false"
        title="拖入或选择 DWG / DXF 图纸（浏览器本机离线打开）"
        :hint="`每次打开 1 张图纸，上限 ${formatBytes(cadLimits.max_file_bytes)}。使用离线字库与矢量出图引擎，全程不出浏览器。`"
        button-label="选择图纸"
        @select="openCadFile"
      />
    </div>

    <div v-else class="cad-body" :class="{ 'has-plot': plotOpen }">
      <!-- 左侧：图层开关 -->
      <aside class="layer-pane">
        <div class="pane-head">
          <strong><Layers :size="14" /> 图层（{{ layers.length }}）</strong>
        </div>
        <ul v-if="layers.length" class="layer-list">
          <li v-for="layer in layers" :key="layer.name" class="layer-row">
            <button type="button" class="layer-btn" @click="toggleLayer(layer)">
              <Eye v-if="layer.visible" :size="14" />
              <EyeOff v-else :size="14" />
              <span class="swatch" :style="{ backgroundColor: layer.colorHex }" />
              <span class="layer-name" :title="layer.name">{{ layer.name }}</span>
            </button>
          </li>
        </ul>
        <p v-else class="pane-empty">暂无图层信息</p>
      </aside>

      <!-- 中间：画布与底部模型/布局切换 -->
      <section class="canvas-pane">
        <div ref="canvasHost" class="canvas-host">
          <div v-if="loading" class="canvas-mask">正在本机解析图纸与离线字库…</div>
        </div>
        <footer class="layout-bar" aria-label="模型与布局切换">
          <button
            v-for="item in layouts"
            :key="item.name"
            type="button"
            class="layout-tab"
            :class="{ 'is-active': activeLayout === item.name }"
            @click="switchLayout(item.name)"
          >
            {{ item.isModel ? '模型 (Model)' : item.name }}
          </button>
        </footer>
      </section>

      <!-- 右侧：矢量出图面板（按需展开） -->
      <aside v-if="plotOpen" class="plot-pane">
        <div class="pane-head">
          <strong>矢量出图 · 生成 PDF</strong>
          <button type="button" class="tb-btn tb-btn-sm" @click="plotOpen = false">收起</button>
        </div>
        <div class="plot-body">
          <label class="field">
            <span>出图范围</span>
            <select v-model="plotOptions.scope" class="select-input">
              <option value="extents">全图范围 (Extents)</option>
              <option value="smart">智能主体范围 (Smart)</option>
              <option value="display">当前视图范围 (Display)</option>
            </select>
          </label>

          <label class="check-row">
            <input v-model="plotOptions.exportLayouts" type="checkbox" />
            <span>同时导出图纸空间布局页</span>
          </label>

          <label class="field">
            <span>比例方式</span>
            <select v-model="plotOptions.scaleMode" class="select-input">
              <option value="fit">适合纸张（自动居中适配）</option>
              <option value="fixed">指定比例（需纸样 100 mm 标尺核准）</option>
            </select>
          </label>

          <label v-if="plotOptions.scaleMode === 'fixed'" class="field">
            <span>标注参考比例</span>
            <select v-model="plotOptions.scaleRatio" class="select-input">
              <option value="1:1">1:1</option>
              <option value="1:50">1:50</option>
              <option value="1:100">1:100</option>
              <option value="1:200">1:200</option>
            </select>
            <span class="field-sub">未经现场纸样校尺前不承诺毫米级精确比例。</span>
          </label>

          <label class="field">
            <span>颜色模式</span>
            <select v-model="plotOptions.colorMode" class="select-input">
              <option value="color">保留原色（彩色）</option>
              <option value="monochrome">黑白线条（白底黑线）</option>
            </select>
          </label>

          <label class="field">
            <span>文字输出</span>
            <select v-model="plotOptions.textMode" class="select-input">
              <option value="vector">矢量轮廓（防缺字，推荐中文图纸）</option>
              <option value="text">PDF 文字（可选中检索）</option>
            </select>
          </label>

          <button
            type="button"
            class="tb-btn tb-btn-primary full-btn"
            :disabled="exporting || loading"
            @click="generateVectorPdf"
          >
            {{ exporting ? '正在本机生成矢量 PDF…' : '生成 PDF 预览' }}
          </button>

          <SiNotice v-if="plotNotice" type="info" :title="plotNotice" />

          <div v-if="plotPreviewUrl" class="pdf-preview-box">
            <iframe :src="plotPreviewUrl" title="CAD 出图 PDF 预览" class="pdf-frame" />
            <div class="plot-actions">
              <button type="button" class="tb-btn tb-btn-primary tb-btn-sm" @click="printPlotPdf">
                <Printer :size="14" />打印
              </button>
              <button type="button" class="tb-btn tb-btn-sm" @click="downloadPlotPdf">
                <Download :size="14" />下载 PDF
              </button>
            </div>
          </div>
        </div>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.cad-work {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 24px 20px;
}
.work-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 16px;
  border-radius: var(--si-radius-md);
  border: 1px solid var(--si-hair);
  background: var(--si-surface-1);
}
.bar-left, .bar-right {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.work-bar h1 {
  margin: 0;
  font-size: 18px;
  line-height: 24px;
  font-weight: 600;
  color: var(--si-ink-1);
}
.file-tag {
  font: var(--si-font-aux);
  color: var(--si-ink-3);
}
.hidden-picker {
  display: none;
}
.empty-stage {
  width: min(860px, 100%);
  margin: 40px auto 0;
}
.cad-body {
  flex: 1;
  min-height: 620px;
  display: grid;
  grid-template-columns: 230px minmax(0, 1fr);
  gap: 12px;
}
.cad-body.has-plot {
  grid-template-columns: 220px minmax(0, 1fr) 360px;
}
.layer-pane, .canvas-pane, .plot-pane {
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-radius: var(--si-radius-md);
  border: 1px solid var(--si-hair);
  background: var(--si-surface-1);
  overflow: hidden;
}
.pane-head {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--si-hair);
  background: var(--si-card-2);
}
.pane-head strong {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 14px;
  color: var(--si-ink-1);
}
.layer-list {
  list-style: none;
  margin: 0;
  padding: 6px;
  overflow: auto;
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.layer-btn {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border: 0;
  border-radius: var(--si-radius-xs);
  background: transparent;
  color: var(--si-ink-2);
  font-size: 13px;
  cursor: pointer;
  text-align: left;
}
.layer-btn:hover {
  background: var(--si-hover-bg);
}
.swatch {
  width: 10px;
  height: 10px;
  border-radius: 2px;
  flex: none;
  border: 1px solid var(--si-hair-strong);
}
.layer-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pane-empty {
  padding: 16px;
  font: var(--si-font-aux);
  color: var(--si-ink-3);
}
.canvas-host {
  position: relative;
  flex: 1;
  min-height: 520px;
  background: var(--si-stage);
  overflow: hidden;
}
.canvas-mask {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  background: rgba(243, 246, 249, 0.85);
  color: var(--si-ink-1);
  font-weight: 500;
  z-index: 4;
}
.layout-bar {
  flex: none;
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 6px 10px;
  border-top: 1px solid var(--si-hair);
  background: var(--si-card-2);
  overflow-x: auto;
}
.layout-tab {
  height: 28px;
  padding: 0 12px;
  border: 1px solid transparent;
  border-radius: var(--si-radius-xs);
  background: transparent;
  color: var(--si-ink-2);
  font-size: 13px;
  cursor: pointer;
  white-space: nowrap;
}
.layout-tab.is-active {
  background: var(--si-blue-tint);
  border-color: var(--si-brand-line);
  color: var(--si-blue-ink);
  font-weight: 600;
}
.plot-body {
  flex: 1;
  overflow: auto;
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 13px;
  color: var(--si-ink-2);
}
.field-sub {
  font-size: 12px;
  color: var(--si-ink-3);
}
.select-input {
  height: 36px;
  padding: 0 10px;
  border-radius: var(--si-radius-sm);
  border: 1px solid var(--si-hair-strong);
  background: var(--si-field);
  color: var(--si-ink-1);
  font: var(--si-font-body);
}
.check-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--si-ink-2);
  cursor: pointer;
}
.full-btn {
  width: 100%;
}
.pdf-preview-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.pdf-frame {
  width: 100%;
  height: 280px;
  border: 1px solid var(--si-hair);
  border-radius: var(--si-radius-xs);
  background: var(--si-paper);
}
.plot-actions {
  display: flex;
  gap: 8px;
}
@media (max-width: 1120px) {
  .cad-body, .cad-body.has-plot {
    grid-template-columns: 1fr;
  }
}
</style>
