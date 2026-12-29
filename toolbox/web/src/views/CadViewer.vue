<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import ToolboxIcon from '../components/ToolboxIcon.vue'
import { formatBytes } from '../api/toolbox'
import { useToolboxState } from '../composables/useToolboxState'
import { saveBlob } from '../shims/save'
import { getFileBadgeStyle, getFileExtension } from '../utils/fileRouting'

interface CadLayerItem {
  name: string
  visible: boolean
  colorHex: string
}

interface CadLayoutItem {
  name: string
  isModel: boolean
}

const { capabilities, selectedFiles, state, goHome, setSelectedFiles } = useToolboxState()

const backLabel = computed(() => {
  if (state.returnOrigin === 'match') return '适用工具'
  if (state.returnOrigin === 'all') return '全部工具'
  return '首页'
})

const canvasHost = ref<HTMLElement>()
const viewerShell = ref<HTMLElement>()
const fileInputRef = ref<HTMLInputElement>()
const dragOver = ref(false)

const currentFile = shallowRef<File | null>(null)
const loading = ref(false)
const exporting = ref(false)
const errorMessage = ref('')
const warnings = ref<string[]>([])
const layers = ref<CadLayerItem[]>([])
const layouts = ref<CadLayoutItem[]>([])
const activeLayout = ref<string>('Model')
const unitLabel = ref<string>('图形单位')
const zoomPercent = ref<number>(100)
const layersOpen = ref(false)
const dimensionsVisible = ref(true)

// 矢量出图预览与本机 PDF
const plotPreviewUrl = ref<string>('')
const plotPdfBlob = shallowRef<Blob | null>(null)
const plotNotice = ref('')
const plotModalOpen = ref(false)

const plotOptions = reactive({
  scaleMode: 'fit' as 'fit' | 'fixed',
  scaleRatio: '1:100',
  colorMode: 'color' as 'color' | 'monochrome',
  scope: 'extents' as 'extents' | 'smart' | 'display',
  exportLayouts: true,
  textMode: 'vector' as 'vector' | 'text',
})

// MLightCAD 运行时引用（按需动态加载）
let viewerModule: typeof import('@mlightcad/cad-simple-viewer') | null = null
let docManager: import('@mlightcad/cad-simple-viewer').AcApDocManager | null = null
let converterRegistered = false

const cadLimits = computed(() => capabilities.value.limits.cad)

const outputPdfName = computed(() => {
  const base = (currentFile.value?.name || '图纸').replace(/\.(dwg|dxf)$/i, '')
  return `${base}.pdf`
})

function clearPlotPreview() {
  if (plotPreviewUrl.value) {
    URL.revokeObjectURL(plotPreviewUrl.value)
    plotPreviewUrl.value = ''
  }
  plotPdfBlob.value = null
  plotNotice.value = ''
  plotModalOpen.value = false
}

async function ensureViewerInitialized() {
  if (!canvasHost.value) return
  if (!viewerModule) {
    viewerModule = await import('@mlightcad/cad-simple-viewer')
  }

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
    const existing = (
      viewerModule.AcApDocManager as unknown as {
        _instance?: import('@mlightcad/cad-simple-viewer').AcApDocManager
      }
    )._instance
    if (existing) {
      docManager = existing
    } else {
      docManager =
        viewerModule.AcApDocManager.createInstance({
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
}

function readDrawingMetadata() {
  if (!docManager) return
  const doc = docManager.curDocument
  const db = doc?.database
  if (!db) return

  const nextLayers: CadLayerItem[] = []
  try {
    const iter = db.tables.layerTable.newIterator()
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
    /* ignore */
  }
  layers.value = nextLayers

  const nextLayouts: CadLayoutItem[] = [{ name: 'Model', isModel: true }]
  try {
    const layoutDict = (
      db as unknown as {
        dictionaries?: { layouts?: { newIterator(): Iterable<{ layoutName?: string }> } }
      }
    ).dictionaries?.layouts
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

  const insunitsMap: Record<number, string> = {
    1: '英寸 (in)',
    2: '英尺 (ft)',
    4: '毫米 (mm)',
    5: '厘米 (cm)',
    6: '米 (m)',
  }
  const insunits = (db as unknown as { insunits?: number }).insunits ?? 0
  unitLabel.value = insunitsMap[insunits] ?? '图形单位'

  const nextWarnings: string[] = []
  try {
    let xrefCount = 0
    for (const blk of db.tables.blockTable.newIterator()) {
      if ((blk as unknown as { isFromExternalReference?: boolean }).isFromExternalReference) xrefCount += 1
    }
    if (xrefCount > 0) {
      nextWarnings.push(`检测到 ${xrefCount} 个外部参照（Xref），离线模式下不会向外拉取外部文件，相关内容可能缺失。`)
    }
  } catch {
    /* ignore */
  }

  try {
    const missingFonts = (
      docManager as unknown as { curView?: { missedData?: { fonts?: Record<string, number> } } }
    ).curView?.missedData?.fonts
    if (missingFonts && Object.keys(missingFonts).length > 0) {
      nextWarnings.push(`以下图纸字体本地字库未包含，已使用本机中文字体替代显示：${Object.keys(missingFonts).join('、')}`)
    }
  } catch {
    /* ignore */
  }
  warnings.value = nextWarnings
}

async function openCadFile(file: File | undefined) {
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
  zoomPercent.value = 100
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

function triggerPick() {
  fileInputRef.value?.click()
}

function onFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const f = input.files?.[0]
  input.value = ''
  if (f) void openCadFile(f)
}

function onDrop(event: DragEvent) {
  dragOver.value = false
  const f = event.dataTransfer?.files?.[0]
  if (f) void openCadFile(f)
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

function toggleDimensionsOrLayers() {
  const dimLayers = layers.value.filter(l => /dim|标注|尺寸/i.test(l.name))
  if (dimLayers.length) {
    dimensionsVisible.value = !dimensionsVisible.value
    for (const l of dimLayers) {
      if (l.visible !== dimensionsVisible.value) toggleLayer(l)
    }
  } else {
    layersOpen.value = !layersOpen.value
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
    if (typeof dm.setActiveLayout === 'function') dm.setActiveLayout(layoutName)
    else if (dm.curView) dm.curView.activeLayoutName = layoutName
    dm.curView?.zoomToFitDrawing?.()
    zoomPercent.value = 100
  } catch {
    /* ignore */
  }
}

function zoomFit() {
  try {
    ;(docManager?.curView as unknown as { zoomToFitDrawing?: () => void })?.zoomToFitDrawing?.()
    zoomPercent.value = 100
  } catch {
    /* ignore */
  }
}

function zoomStep(factor: number) {
  try {
    const view = docManager?.curView as unknown as { zoomBy?: (f: number) => void }
    view?.zoomBy?.(factor)
    zoomPercent.value = Math.max(25, Math.min(400, Math.round(zoomPercent.value * factor)))
  } catch {
    /* ignore */
  }
}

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
    plotNotice.value =
      plotOptions.scaleMode === 'fixed'
        ? `已生成矢量 PDF（指定比例 ${plotOptions.scaleRatio} 需以实机 100 mm 纸样校尺为准）。`
        : '已按本机矢量引擎生成适合纸张的 PDF，可先核对标题栏与中文标注再打印或保存。'
    plotModalOpen.value = true
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : '本机生成矢量 PDF 失败，请重试。'
  } finally {
    exporting.value = false
  }
}

async function downloadPlotPdf() {
  if (!plotPdfBlob.value) return
  await saveBlob(plotPdfBlob.value, outputPdfName.value)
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
  currentFile.value = null
  layers.value = []
  layouts.value = []
  warnings.value = []
  errorMessage.value = ''
  layersOpen.value = false
  try {
    ;(docManager as unknown as { curDocument?: { database?: { clear?: () => void } } })?.curDocument?.database?.clear?.()
  } catch {
    /* ignore */
  }
}

function handleBack() {
  clearDrawing()
  setSelectedFiles([])
  goHome(true)
}

watch(() => state.clearVersion, () => clearDrawing())

onMounted(() => {
  const firstCad = selectedFiles.value.find(f => /\.(dwg|dxf)$/i.test(f.name))
  if (firstCad) void openCadFile(firstCad)
})

onBeforeUnmount(() => {
  clearDrawing()
  setSelectedFiles([])
})
</script>

<template>
  <div ref="viewerShell">
    <input
      ref="fileInputRef"
      type="file"
      accept=".dwg,.dxf"
      class="si-hidden-input"
      aria-label="选择 DWG 或 DXF 图纸"
      @change="onFileChange"
    />

    <!-- 顶栏（D5 1:1） -->
    <div class="si-bar si-head">
      <div class="si-line">
        <button type="button" class="si-return" @click="handleBack">
          <ToolboxIcon name="arrow-left" />{{ backLabel }}
        </button>
        <h1>CAD 看图</h1>
      </div>
      <span class="si-tag si-teal">
        <ToolboxIcon name="monitor" />仅在本机
      </span>
    </div>

    <!-- 空状态：选择图纸 -->
    <div
      v-if="!currentFile"
      class="si-box si-result"
      :class="{ 'is-dragover': dragOver }"
      @dragover.prevent="dragOver = true"
      @dragleave.prevent="dragOver = false"
      @drop.prevent="onDrop"
    >
      <svg class="si-art" style="width:120px;margin:0 auto 12px" viewBox="0 0 155 110" aria-hidden="true">
        <use href="#si-plan" />
      </svg>
      <h2>打开 DWG、DXF 图纸</h2>
      <div class="si-desc">
        每次打开 1 张图纸（上限 {{ formatBytes(cadLimits.max_file_bytes) }}），使用本机离线字库与矢量出图引擎。
      </div>
      <div v-if="errorMessage" class="si-error">{{ errorMessage }}</div>
      <div class="si-line" style="margin-top:20px">
        <button type="button" class="si-action" @click="triggerPick">选择图纸</button>
      </div>
      <div class="si-mini" style="margin-top:12px">文件不上传，离开后清空本次选择</div>
    </div>

    <!-- D5 主工作区：左图纸舞台 + 右出图设置 -->
    <div v-else class="si-split">
      <div class="si-box">
        <div class="si-line">
          <span class="si-type" :style="{ '--c': getFileBadgeStyle(currentFile.name).color }">
            {{ getFileBadgeStyle(currentFile.name).label }}
          </span>
          <div class="si-text">
            <b :title="currentFile.name">{{ currentFile.name }}</b>
            <small>{{ formatBytes(currentFile.size) }} · 单位：{{ unitLabel }}</small>
          </div>
          <button type="button" class="si-return" @click="triggerPick">
            <ToolboxIcon name="swap" />更换文件
          </button>
        </div>

        <div v-if="errorMessage" class="si-warn-box" style="margin-top:10px">{{ errorMessage }}</div>
        <div v-for="(w, idx) in warnings" :key="idx" class="si-warn-box" style="margin-top:8px">{{ w }}</div>

        <div class="si-stage cad-stage">
          <div ref="canvasHost" class="cad-canvas-host" />
          <div v-if="loading" class="cad-mask">正在本机解析图纸与离线字库…</div>
        </div>

        <!-- 底部栏：尺寸标注 / 图层 + 缩放控制（D5 1:1） -->
        <div class="si-bar" style="margin-top:10px">
          <div class="si-line">
            <button
              type="button"
              class="si-return"
              :aria-pressed="dimensionsVisible"
              @click="toggleDimensionsOrLayers"
            >
              <ToolboxIcon name="check" />尺寸标注
            </button>
            <button
              v-if="layers.length"
              type="button"
              class="si-outline"
              style="min-height:30px;padding:4px 10px;font-size:12px"
              @click="layersOpen = !layersOpen"
            >
              图层（{{ layers.length }}）
            </button>
          </div>

          <div class="si-line">
            <button type="button" class="si-sm" aria-label="缩小" @click="zoomStep(0.8)">
              <ToolboxIcon name="minus" />
            </button>
            <span>{{ zoomPercent }}%</span>
            <button type="button" class="si-sm" aria-label="放大" @click="zoomStep(1.25)">
              <ToolboxIcon name="plus" />
            </button>
            <button type="button" class="si-sm" aria-label="全图" @click="zoomFit">
              <ToolboxIcon name="fit" />
            </button>
          </div>
        </div>

        <!-- 模型与布局切换 -->
        <div v-if="layouts.length > 1" class="si-line" style="margin-top:10px">
          <button
            v-for="item in layouts"
            :key="item.name"
            type="button"
            class="si-switch"
            style="flex:none"
            :aria-pressed="activeLayout === item.name"
            @click="switchLayout(item.name)"
          >
            {{ item.isModel ? '模型 (Model)' : item.name }}
          </button>
        </div>

        <!-- 图层开关折叠面板 -->
        <div v-if="layersOpen && layers.length" class="layer-drawer">
          <button
            v-for="layer in layers"
            :key="layer.name"
            type="button"
            class="si-chip"
            :class="{ 'si-dim': !layer.visible }"
            @click="toggleLayer(layer)"
          >
            <span class="swatch" :style="{ backgroundColor: layer.colorHex }" />
            <span>{{ layer.name }}</span>
          </button>
        </div>
      </div>

      <!-- 右侧：出图设置（D5 1:1） -->
      <aside class="si-box si-side">
        <div class="si-bar">
          <h2>出图设置</h2>
        </div>

        <div>
          <span class="si-label">出图比例</span>
          <div class="si-line si-tiny">
            <button type="button" class="si-switch" :aria-pressed="plotOptions.scaleMode === 'fit'" @click="plotOptions.scaleMode = 'fit'">适合纸张</button>
            <button type="button" class="si-switch" :aria-pressed="plotOptions.scaleMode === 'fixed'" @click="plotOptions.scaleMode = 'fixed'">指定比例</button>
          </div>
        </div>

        <div>
          <span class="si-label">线条颜色</span>
          <div class="si-line si-tiny">
            <button type="button" class="si-switch" :aria-pressed="plotOptions.colorMode === 'color'" @click="plotOptions.colorMode = 'color'">彩色</button>
            <button type="button" class="si-switch" :aria-pressed="plotOptions.colorMode === 'monochrome'" @click="plotOptions.colorMode = 'monochrome'">黑白</button>
          </div>
        </div>

        <div class="si-explain">
          {{ plotOptions.scaleMode === 'fixed' ? `指定比例 ${plotOptions.scaleRatio} 需经实机 100 mm 纸样校尺确认。` : '适合纸张自动居中缩放，指定比例需校尺确认。' }}
        </div>

        <!-- 高级出图设置收纳在“更多设置” -->
        <details class="si-more">
          <summary>更多设置</summary>
          <div class="si-more-body">
            <div v-if="plotOptions.scaleMode === 'fixed'">
              <span class="si-mini">参考比例</span>
              <select v-model="plotOptions.scaleRatio" class="si-select" style="margin-top:4px">
                <option value="1:1">1:1</option>
                <option value="1:50">1:50</option>
                <option value="1:100">1:100</option>
                <option value="1:200">1:200</option>
              </select>
            </div>
            <div>
              <span class="si-mini">出图范围</span>
              <select v-model="plotOptions.scope" class="si-select" style="margin-top:4px">
                <option value="extents">全图范围 (Extents)</option>
                <option value="smart">智能主体范围 (Smart)</option>
                <option value="display">当前视图范围 (Display)</option>
              </select>
            </div>
            <div>
              <span class="si-mini">文字输出</span>
              <select v-model="plotOptions.textMode" class="si-select" style="margin-top:4px">
                <option value="vector">矢量轮廓（防缺字，推荐中文图纸）</option>
                <option value="text">PDF 文字（可选中检索）</option>
              </select>
            </div>
            <label class="si-check">
              <input v-model="plotOptions.exportLayouts" type="checkbox" />
              <span>同时导出图纸空间布局页</span>
            </label>
          </div>
        </details>

        <section>
          <div class="si-bar">
            <b>输出文件</b>
            <span class="si-mini">PDF</span>
          </div>
          <div style="overflow-wrap:anywhere;margin:5px 0 15px" class="si-mini">{{ outputPdfName }}</div>
          <button
            type="button"
            class="si-action"
            :disabled="exporting || loading"
            @click="generateVectorPdf"
          >
            <ToolboxIcon name="print" />{{ exporting ? '正在生成矢量 PDF…' : '预览出图' }}
          </button>
          <div class="si-note">
            <ToolboxIcon name="monitor" />文件不上传，离开后清空本次选择。
          </div>
        </section>
      </aside>
    </div>

    <!-- 矢量出图 PDF 预览与打印弹窗 -->
    <div v-if="plotModalOpen && plotPreviewUrl" class="plot-backdrop" @click.self="plotModalOpen = false">
      <div class="si-box plot-dialog">
        <div class="si-bar" style="margin-bottom:10px">
          <h2>矢量出图预览 · {{ outputPdfName }}</h2>
          <button type="button" class="si-sm" aria-label="关闭预览" @click="plotModalOpen = false">
            <ToolboxIcon name="close" />
          </button>
        </div>
        <div v-if="plotNotice" class="si-explain" style="margin-bottom:10px">{{ plotNotice }}</div>
        <iframe :src="plotPreviewUrl" title="CAD 矢量出图预览" class="plot-frame" />
        <div class="si-line" style="justify-content:flex-end;margin-top:12px">
          <button type="button" class="si-outline" @click="downloadPlotPdf">
            <ToolboxIcon name="download" />下载 PDF
          </button>
          <button type="button" class="si-action" @click="printPlotPdf">
            <ToolboxIcon name="print" />打印
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.cad-stage {
  padding: 12px;
  min-height: 350px;
}
.cad-canvas-host {
  width: 100%;
  height: 360px;
  background: #13283d;
  border-radius: 5px;
  overflow: hidden;
  position: relative;
}
.cad-mask {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  background: rgba(19, 40, 61, 0.72);
  color: #ffffff;
  font-weight: 500;
}
.layer-drawer {
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  max-height: 160px;
  overflow: auto;
}
.swatch {
  width: 10px;
  height: 10px;
  border-radius: 2px;
  flex: none;
  border: 1px solid var(--line);
}
.plot-backdrop {
  position: fixed;
  inset: 0;
  background: rgba(20, 36, 57, 0.45);
  display: grid;
  place-items: center;
  z-index: 40;
  padding: 20px;
}
.plot-dialog {
  width: min(860px, 100%);
  max-height: 90vh;
  display: flex;
  flex-direction: column;
}
.plot-frame {
  width: 100%;
  height: 60vh;
  border: 1px solid var(--line);
  border-radius: 8px;
}
</style>
