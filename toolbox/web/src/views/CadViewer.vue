<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import ToolboxIcon from '../components/ToolboxIcon.vue'
import { formatBytes } from '../api/toolbox'
import { useToolboxState } from '../composables/useToolboxState'
import { saveBlob } from '../shims/save'
import { clipModelWindow, computeFixedScalePlotConfig, getInsunitsMmPerUnit, selectPlotWindow, type CadBox2d } from '../utils/cadPlot'
import { getFileBadgeStyle, getFileExtension } from '../utils/fileRouting'

interface CadLayerItem {
  name: string
  visible: boolean
  colorHex: string
}

interface CadLayoutItem {
  name: string
  isModel: boolean
  blockId: string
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
const dimLayers = computed(() => layers.value.filter(l => /dim|标注|尺寸/i.test(l.name)))
const dimensionsVisible = computed(() => dimLayers.value.some(l => l.visible))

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
let baseCameraZoom = 1
let boundViewChangedLayout: { events?: { viewChanged?: { removeEventListener?: (cb: () => void) => void } } } | null = null
let viewChangedListener: (() => void) | null = null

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
    const baseOrigin = new URL(import.meta.env.BASE_URL, window.location.href).href
    const dwgWorkerUrl = `${baseOrigin}cad-assets/workers/libredwg-parser-worker.js`
    const converter = new AcDbLibreDwgConverter({
      useWorker: true,
      parserWorkerUrl: dwgWorkerUrl,
    })
    AcDbDatabaseConverterManager.instance.register(AcDbFileType.DWG, converter)
    converterRegistered = true
  }

  const baseOrigin = new URL(import.meta.env.BASE_URL, window.location.href).href
  const cadAssetsBase = `${baseOrigin}cad-assets/`

  // 严格关闭 MLightCAD 默认插件命令行/悬浮工具条/ViewCube，且 persist:false 绝不写入 localStorage
  try {
    viewerModule.AcApSettingManager.instance.apply(
      {
        isDebug: false,
        isShowCommandLine: false,
        isShowToolbar: false,
        isShowRibbon: false,
        isShowCoordinate: false,
        isShowEntityInfo: false,
        isShowLanguageSelector: false,
        isShowShortCutToolbar: false,
        isShowViewCubeCompass: false,
        isShowStats: false,
      },
      { persist: false },
    )
  } catch {
    /* ignore */
  }

  if (!docManager) {
    const existing = viewerModule.AcApDocManager.tryGetInstance?.()
    if (existing) {
      try {
        await existing.destroy()
      } catch {
        /* ignore */
      }
    }
    docManager =
      viewerModule.AcApDocManager.createInstance({
        container: canvasHost.value,
        autoResize: true,
        baseUrl: cadAssetsBase,
        useMainThreadDraw: false,
        preloadDefaultFonts: false,
        builtinOpenFileDialog: false,
        openFileProgressShowBrand: false,
        simpleUi: false,
        notificationCenter: false,
        busyIndicatorHost: viewerShell.value ?? canvasHost.value,
        webworkerFileUrls: {
          mtextRender: `${cadAssetsBase}workers/mtext-renderer-worker.js`,
          dwgParser: `${cadAssetsBase}workers/libredwg-parser-worker.js`,
        },
      }) ?? null
  }
}

function unbindViewChanged() {
  if (boundViewChangedLayout && viewChangedListener) {
    try {
      boundViewChangedLayout.events?.viewChanged?.removeEventListener?.(viewChangedListener)
    } catch {
      /* ignore */
    }
  }
  boundViewChangedLayout = null
  viewChangedListener = null
}

function syncZoomPercentFromCamera() {
  const cam = docManager?.curView?.internalCamera
  if (!cam || !Number.isFinite(cam.zoom) || cam.zoom <= 0 || baseCameraZoom <= 0) return
  zoomPercent.value = Math.max(10, Math.min(2000, Math.round((cam.zoom / baseCameraZoom) * 100)))
}

function bindViewChanged() {
  unbindViewChanged()
  const lv = docManager?.curView?.activeLayoutView as
    | { events?: { viewChanged?: { addEventListener?: (cb: () => void) => void; removeEventListener?: (cb: () => void) => void } } }
    | undefined
  if (!lv?.events?.viewChanged?.addEventListener) return
  const cb = () => syncZoomPercentFromCamera()
  lv.events.viewChanged.addEventListener(cb)
  boundViewChangedLayout = lv
  viewChangedListener = cb
}

function captureBaseZoom() {
  const cam = docManager?.curView?.internalCamera
  if (cam && Number.isFinite(cam.zoom) && cam.zoom > 0) {
    baseCameraZoom = cam.zoom
    zoomPercent.value = 100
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

  const model = db.tables.blockTable.modelSpace.objectId
  const entries = Array.from(db.objects.layout.newIterator()).sort((a, b) => a.tabOrder - b.tabOrder)
  const nextLayouts: CadLayoutItem[] = []
  for (const layout of entries) {
    const blockId = layout.blockTableRecordId
    if (!blockId || nextLayouts.some(item => item.blockId === blockId)) continue
    const isModel = blockId === model
    if (!isModel && !db.tables.blockTable.getIdAt(blockId)) continue
    nextLayouts.push({ name: layout.layoutName, blockId, isModel })
  }
  if (!nextLayouts.some(item => item.isModel)) {
    nextLayouts.unshift({ name: 'Model', blockId: model, isModel: true })
  }
  layouts.value = nextLayouts
  activeLayout.value = nextLayouts.find(item => item.blockId === db.currentSpaceId)?.name ?? 'Model'

  const insunits = (db as unknown as { insunits?: number }).insunits ?? 0
  unitLabel.value = getInsunitsMmPerUnit(insunits).label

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
  modelWindow = {}
  baseZoomByLayout.clear()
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
    try {
      await docManager.curView.waitUntilIdle?.(15000)
    } catch {
      /* ignore */
    }
    readDrawingMetadata()
    applyGridBackground()
    bindViewChanged()
    // 等待首帧自动适配完成后记录 100% 基准相机缩放值
    requestAnimationFrame(() => {
      captureBaseZoom()
    })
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

function applyGridBackground() {
  if (!docManager || !canvasHost.value) return
  const view = docManager.curView
  const color = getComputedStyle(canvasHost.value).getPropertyValue('--cad-background').trim()
  view.backgroundColor = Number.parseInt(color.slice(1), 16)
  // WebGL 清屏透明，网格留在真实图形下层，不进入 CAD 数据库或出图。
  view.renderer.clearAlpha = 0
  view.isDirty = true
}

function toggleLayer(item: CadLayerItem) {
  if (!docManager) return
  const rec = docManager.curDocument.database.tables.layerTable.getAt(item.name)
  if (!rec) return
  if (!item.visible && rec.isFrozen) rec.isFrozen = false
  rec.isOff = item.visible
  docManager.curView.updateLayer(rec, { isOff: rec.isOff, standardFlags: rec.standardFlags })
  item.visible = !rec.isOff && !rec.isFrozen
}

function toggleDimensionsOrLayers() {
  if (!dimLayers.value.length) {
    layersOpen.value = !layersOpen.value
    return
  }
  const visible = !dimensionsVisible.value
  for (const layer of dimLayers.value) {
    if (layer.visible !== visible) toggleLayer(layer)
  }
}

// 模型和布局各有相机。布局的纸张坐标不可代替模型视口。
let modelWindow: Partial<Record<typeof plotOptions.scope, CadBox2d>> = {}
const baseZoomByLayout = new Map<string, number>()

function* modelEntityBounds(db: import('@mlightcad/data-model').AcDbDatabase) {
  for (const entity of db.tables.blockTable.modelSpace.newIterator()) {
    const layer = db.tables.layerTable.getAt(entity.layer)
    if (layer?.isOff || layer?.isFrozen || layer?.isPlottable === false || entity.visibility === false) continue
    yield entity.geometricExtents
  }
}

async function switchLayout(item: CadLayoutItem) {
  if (!docManager || !viewerModule || loading.value || exporting.value || item.name === activeLayout.value) return
  const db = docManager.curDocument.database
  const view = docManager.curView
  loading.value = true
  try {
    baseZoomByLayout.set(activeLayout.value, baseCameraZoom)
    if (db.currentSpaceId === db.tables.blockTable.modelSpace.objectId) {
      modelWindow = {}
      for (const scope of ['display', 'extents', 'smart'] as const) {
        modelWindow[scope] = await selectPlotWindow(view, scope, modelEntityBounds(db)).catch(() => undefined)
      }
    }
    if (!viewerModule.acapActivateLayoutByBtrId(db, item.blockId) ||
        db.currentSpaceId !== item.blockId || view.activeLayoutBtrId !== item.blockId) {
      throw new Error('图纸布局切换未完成，请检查布局。')
    }
    activeLayout.value = item.name
    clearPlotPreview()
    applyGridBackground()
    await view.waitUntilIdle(15000)
    bindViewChanged()
    baseCameraZoom = baseZoomByLayout.get(item.name) ?? view.internalCamera.zoom
    syncZoomPercentFromCamera()
    errorMessage.value = ''
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : '无法切换该布局。'
  } finally {
    loading.value = false
  }
}

function zoomFit() {
  try {
    const view = docManager?.curView
    if (!view) return
    view.zoomToFitDrawing(undefined, undefined, () => {
      captureBaseZoom()
    })
    requestAnimationFrame(() => {
      view.isDirty = true
      captureBaseZoom()
    })
  } catch {
    /* ignore */
  }
}

function zoomStep(factor: number) {
  try {
    const view = docManager?.curView
    const cam = view?.internalCamera
    if (!view || !cam || !Number.isFinite(cam.zoom) || cam.zoom <= 0) return
    if (baseCameraZoom <= 0) baseCameraZoom = cam.zoom
    const minZoom = baseCameraZoom * 0.2
    const maxZoom = baseCameraZoom * 10
    const nextZoom = Math.max(minZoom, Math.min(maxZoom, cam.zoom * factor))
    cam.zoom = nextZoom
    cam.updateProjectionMatrix()
    view.isDirty = true
    syncZoomPercentFromCamera()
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
    const db = docManager.curDocument.database
    let bytes: Uint8Array
    const extraNotices: string[] = []

    const view = docManager.curView
    const inModel = db.currentSpaceId === db.tables.blockTable.modelSpace.objectId
    const scope = plotOptions.scope
    const exportModel = inModel || plotOptions.exportLayouts
    const { acexPdfBuildRendererOptions } = await import('@mlightcad/cad-pdf-core')
    const { exportDatabaseToPdf } = await import('@mlightcad/pdf-renderer')
    const rendererOpts = acexPdfBuildRendererOptions(db, {
      title: currentFile.value?.name || 'CAD 出图',
      modelSpaceFit: scope,
      exportLayouts: plotOptions.exportLayouts,
      colorMode: plotOptions.colorMode,
      textMode: plotOptions.textMode,
      drawNoPlotLayers: false,
    })
    const fixed = plotOptions.scaleMode === 'fixed' && exportModel
    if (exportModel && (fixed || scope === 'display')) {
      const bounds = inModel ? await selectPlotWindow(view, scope, modelEntityBounds(db)) : modelWindow[scope]
      if (!bounds) throw new Error('请先切换到模型确认对应的出图范围。')
      if (fixed) {
        const config = computeFixedScalePlotConfig(bounds, db.insunits, plotOptions.scaleRatio)
        extraNotices.push(...config.warnings)
        rendererOpts.fitBox = config.fitBox
        rendererOpts.paper = config.paper
        rendererOpts.marginMm = 0
        bytes = await exportDatabaseToPdf(db, rendererOpts)
        if (scope !== 'extents') {
          // Model 为首个页签。原图缺失模型记录时，引擎也会将模型补在第一页。
          bytes = await clipModelWindow(bytes, config, 0)
        }
      } else {
        rendererOpts.fitBox = bounds
        bytes = await exportDatabaseToPdf(db, rendererOpts)
      }
    } else {
      bytes = await exportDatabaseToPdf(db, rendererOpts)
    }
    if (!inModel || (plotOptions.exportLayouts && layouts.value.length > 1)) {
      extraNotices.push('布局页沿用图纸自带的纸张和视口比例。')
    }

    const copy = new Uint8Array(bytes.byteLength)
    copy.set(bytes)
    const blob = new Blob([copy.buffer], { type: 'application/pdf' })
    plotPdfBlob.value = blob
    plotPreviewUrl.value = URL.createObjectURL(blob)
    const notice = fixed
      ? `模型已按指定比例 ${plotOptions.scaleRatio} 生成 A4 矢量 PDF（实物打印请选“实际大小 / 100%”并经 100 mm 纸样校尺确认）。`
      : '已生成矢量 PDF，请核对标题栏与中文标注。'
    plotNotice.value = [notice, ...extraNotices].join(' ')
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

function clearDrawing(destroyInstance = false) {
  unbindViewChanged()
  clearPlotPreview()
  currentFile.value = null
  layers.value = []
  layouts.value = []
  warnings.value = []
  errorMessage.value = ''
  layersOpen.value = false
  baseCameraZoom = 1
  if (destroyInstance && docManager) {
    const dm = docManager
    docManager = null
    void dm.destroy().catch(() => null)
    return
  }
  try {
    ;(docManager as unknown as { curDocument?: { database?: { clear?: () => void } } })?.curDocument?.database?.clear?.()
  } catch {
    /* ignore */
  }
}

function handleBack() {
  clearDrawing(true)
  setSelectedFiles([])
  goHome(true)
}

watch(() => state.clearVersion, () => clearDrawing(false))

onMounted(() => {
  const firstCad = selectedFiles.value.find(f => /\.(dwg|dxf)$/i.test(f.name))
  if (firstCad) void openCadFile(firstCad)
})

onBeforeUnmount(() => {
  clearDrawing(true)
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
          <div class="cad-board">
            <svg viewBox="0 0 384 262" aria-hidden="true">
              <defs>
                <pattern id="si-checker" width="16" height="16" patternUnits="userSpaceOnUse">
                  <path d="M0 16V0H16" stroke="var(--cad-grid)" fill="none" />
                </pattern>
              </defs>
              <rect width="384" height="262" fill="url(#si-checker)" />
            </svg>
            <div ref="canvasHost" class="cad-canvas-host" />
          </div>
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
              <ToolboxIcon v-if="dimensionsVisible" name="check" />尺寸标注
            </button>
            <button
              v-if="layers.length > 1"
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
            @click="switchLayout(item)"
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
            :aria-pressed="layer.visible"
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
          <select
            v-if="plotOptions.scaleMode === 'fixed'"
            v-model="plotOptions.scaleRatio"
            class="si-select"
            aria-label="指定出图比例"
            style="margin-top:8px"
          >
            <option value="1:1">1:1</option>
            <option value="1:50">1:50</option>
            <option value="1:100">1:100</option>
            <option value="1:200">1:200</option>
          </select>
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
.cad-board {
  width: min(100%, 520px);
  aspect-ratio: 384 / 262;
  background: var(--cad-background);
  border-radius: 5px;
  overflow: hidden;
  position: relative;
}
.cad-board > svg, .cad-canvas-host {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
}
/* 确保第三方 CAD 控件默认叠加 chrome（命令行、工具条、指南针、通知铃铛）绝不漏出，仅保留矢量画布 */
.cad-canvas-host :deep(.ml-ucs-icon),
.cad-canvas-host :deep([class*="ac-ui"]),
.cad-canvas-host :deep([class*="command"]),
.cad-canvas-host :deep([class*="toolbar"]),
.cad-canvas-host :deep([class*="viewcube"]),
.cad-canvas-host :deep([class*="compass"]),
.cad-canvas-host :deep([class*="notification"]) {
  display: none !important;
}
.cad-mask {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  background: color-mix(in srgb, var(--cad-background) 72%, transparent);
  color: var(--paper);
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
