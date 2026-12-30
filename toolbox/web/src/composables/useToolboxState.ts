import { computed, reactive, readonly, shallowRef } from 'vue'
import {
  FALLBACK_CAPABILITIES,
  fetchCapabilities,
  type EngineName,
  type OperationCode,
  type ToolboxCapabilities,
  type ToolboxOperationSpec,
} from '../api/toolbox'
import { getToolById } from '../catalog/toolCatalog'
import { classifySelectedFiles, getCompatibleFilesForTool } from '../utils/fileRouting'

export type ActiveRoute = 'home' | 'match' | 'work' | 'cad' | 'invoice'
export type ReturnOrigin = 'home' | 'all' | 'match'

const capabilities = shallowRef<ToolboxCapabilities>(FALLBACK_CAPABILITIES)
const capabilitiesLoaded = shallowRef(false)
const capabilitiesError = shallowRef('')

/** 唯一本次文件选择状态（首页、适用工具和工作区共享，显式清空或离开本机工具即彻底释放）。 */
const selectedFiles = shallowRef<File[]>([])

/**
 * 工作区注册的清理回调：存在在途/待取任务时，离开确认条点击“清除并返回”先向服务端请求清理，
 * 仅在服务端确认清理完成（返回 true）后才执行跳转；断网或 503 失败时留在原页供重试。
 */
const leaveCleanupHandler = shallowRef<(() => Promise<boolean>) | null>(null)
const leavingInProgress = shallowRef(false)
const hasUnfinishedJob = shallowRef(false)
const pendingLeaveAction = shallowRef<(() => void) | null>(null)
const pendingLeaveLabel = shallowRef('返回首页将清除本次任务')

const state = reactive({
  activeView: 'home' as ActiveRoute,
  activeCategory: 0,
  activeToolId: 'merge',
  returnOrigin: 'home' as ReturnOrigin,
  helpOpen: false,
  clearVersion: 0,
})

let capsInflight: Promise<ToolboxCapabilities> | null = null

export function useToolboxState() {
  async function loadCapabilities(force = false): Promise<ToolboxCapabilities> {
    if (capabilitiesLoaded.value && !force) return capabilities.value
    if (capsInflight && !force) return capsInflight
    capsInflight = fetchCapabilities()
      .then(data => {
        capabilities.value = data
        capabilitiesLoaded.value = true
        capabilitiesError.value = ''
        return data
      })
      .catch(err => {
        capabilitiesError.value = err instanceof Error ? err.message : '无法读取工具箱能力配置'
        return capabilities.value
      })
      .finally(() => {
        capsInflight = null
      })
    return capsInflight
  }

  const operationMap = computed(() => {
    const map = new Map<OperationCode, ToolboxOperationSpec>()
    for (const op of capabilities.value.operations) {
      map.set(op.code, op)
    }
    return map
  })

  function isToolInstalled(toolId: string): boolean {
    const tool = getToolById(toolId)
    if (!tool) return false
    // 能力尚未加载或加载失败时，按兜底展示全部已交付工具并在服务端不可用时禁用操作按钮
    if (!capabilitiesLoaded.value || capabilities.value.operations.length === 0) return true
    if (tool.altCodes?.length) {
      return tool.altCodes.some(c => operationMap.value.has(c))
    }
    return operationMap.value.has(tool.code)
  }

  function getToolAvailability(
    toolId: string,
    files?: readonly File[],
  ): { available: boolean; reason: string | null; partialReason?: string | null } {
    const tool = getToolById(toolId)
    if (!tool) return { available: false, reason: '未知工具。' }
    if (capabilities.value.service.cleanup_degraded) {
      return { available: false, reason: '临时空间清理异常，内网处理已暂停接单，请稍后再试。' }
    }

    const checkEngine = (eng: EngineName): { available: boolean; reason: string | null; partialReason?: string | null } => {
      if (eng === 'mixed') {
        const pdfSt = capabilities.value.engines.pdf
        if (!pdfSt.available) return { available: false, reason: pdfSt.reason || 'PDF 处理服务暂不可用。' }
        const officeSt = capabilities.value.engines.office
        const needsOffice = (files || []).some(f => /\.(doc|docx|xls|xlsx|ppt|pptx)$/i.test(f.name))
        if (needsOffice && !officeSt.available) {
          return {
            available: false,
            reason: officeSt.reason || 'Office 转换服务暂不可用，请移除 Office 文档或稍后重试。',
          }
        }
        if (!officeSt.available) {
          return {
            available: true,
            reason: null,
            partialReason: officeSt.reason || 'Office 转换服务暂不可用，当前仅支持 PDF 与图片混合合并。',
          }
        }
        return { available: true, reason: null }
      }
      const st = capabilities.value.engines[eng]
      return { available: !!st?.available, reason: st?.reason ?? null }
    }

    if (capabilitiesLoaded.value && capabilities.value.operations.length > 0) {
      const spec = operationMap.value.get(tool.code)
      if (spec) {
        if (spec.availability === 'uninstalled' || spec.availability === 'unavailable') {
          return { available: false, reason: spec.reason || '该服务暂不可用，请稍后重试。' }
        }
        if (spec.availability === 'conditional') {
          const allowedExts = new Set(
            (spec.available_extensions ?? []).map(ext => ext.toLowerCase()),
          )
          const selected = files ?? []
          if (selected.length > 0 && allowedExts.size > 0) {
            const blocked = selected.find(f => {
              const idx = f.name.lastIndexOf('.')
              const ext = idx >= 0 ? f.name.slice(idx).toLowerCase() : ''
              return !allowedExts.has(ext)
            })
            if (blocked) {
              return {
                available: false,
                reason:
                  spec.partial_reason ||
                  spec.reason ||
                  capabilities.value.engines.office.reason ||
                  '当前所选文件依赖暂不可用的处理引擎，请移除相关文件或稍后重试。',
              }
            }
          }
          return {
            available: true,
            reason: null,
            partialReason: spec.partial_reason || spec.reason || null,
          }
        }
        if (!spec.available) {
          return { available: false, reason: spec.reason || '该服务暂不可用，请稍后重试。' }
        }
      }
    }
    return checkEngine(tool.engine)
  }

  function setSelectedFiles(files: readonly File[]) {
    selectedFiles.value = [...files]
  }

  function appendSelectedFiles(files: readonly File[]) {
    if (!files.length) return
    selectedFiles.value = [...selectedFiles.value, ...files]
  }

  function removeSelectedFileAt(index: number) {
    const next = [...selectedFiles.value]
    next.splice(index, 1)
    selectedFiles.value = next
    if (next.length === 0 && state.activeView === 'match') {
      state.activeView = 'home'
    }
  }

  function clearSelectedFiles() {
    runWithLeaveGuard(() => {
      selectedFiles.value = []
      state.clearVersion += 1
    }, '清空文件将清除本次任务')
  }

  function setUnfinishedJob(active: boolean, cleanupFn?: (() => Promise<boolean>) | null) {
    hasUnfinishedJob.value = active
    if (!active) {
      pendingLeaveAction.value = null
      leaveCleanupHandler.value = null
    } else if (cleanupFn !== undefined) {
      leaveCleanupHandler.value = cleanupFn
    }
  }

  function runWithLeaveGuard(action: () => void, label = '返回首页将清除本次任务') {
    if (state.activeView === 'work' && hasUnfinishedJob.value) {
      pendingLeaveAction.value = action
      pendingLeaveLabel.value = label
      return
    }
    pendingLeaveAction.value = null
    action()
  }

  async function confirmLeave(): Promise<boolean> {
    if (leavingInProgress.value) return false
    const fn = pendingLeaveAction.value
    const cleanup = leaveCleanupHandler.value
    if (cleanup) {
      leavingInProgress.value = true
      try {
        const ok = await cleanup()
        if (!ok) {
          // 服务端未确认清理（断网或 503），关闭确认条但留在当前工作区供用户重试清理
          pendingLeaveAction.value = null
          return false
        }
      } finally {
        leavingInProgress.value = false
      }
    }
    pendingLeaveAction.value = null
    hasUnfinishedJob.value = false
    leaveCleanupHandler.value = null
    if (fn) fn()
    return true
  }

  function cancelLeave() {
    pendingLeaveAction.value = null
  }

  /** 文件优先入口：在首页或适用工具页选定文件后，只在本机分类路由，绝不上传。 */
  function openFilesForMatching(files: readonly File[]) {
    if (!files.length) return
    const run = () => {
      selectedFiles.value = [...files]
      const res = classifySelectedFiles(files)
      if (res.kind === 'cad_single') {
        state.returnOrigin = 'home'
        state.activeView = 'cad'
      } else if (res.kind === 'invoice_only') {
        state.returnOrigin = 'home'
        state.activeView = 'invoice'
      } else {
        state.returnOrigin = 'home'
        state.activeView = 'match'
      }
    }
    runWithLeaveGuard(run, '切换文件将清除本次任务')
  }

  /** 打开某个文档工具工作区（保留兼容的已选文件，绝不自动清空或篡改任务）。 */
  function openDocumentTool(toolId: string, origin?: ReturnOrigin, explicitFiles?: readonly File[]) {
    const run = () => {
      state.activeToolId = toolId
      if (origin) state.returnOrigin = origin
      if (explicitFiles) {
        selectedFiles.value = [...explicitFiles]
      } else if (selectedFiles.value.length > 0) {
        // 保留已选文件在全局状态中，工作区自行筛选兼容文件并提示不兼容项
        const { compatible } = getCompatibleFilesForTool(toolId, selectedFiles.value)
        if (compatible.length === 0 && origin !== 'match') {
          // 从首页工具优先进入但原选择完全不兼容时，仍保留选件供用户决策或更换
        }
      }
      state.activeView = 'work'
    }
    runWithLeaveGuard(run, '切换工具将清除本次任务')
  }

  function openCad(files?: readonly File[], origin: ReturnOrigin = 'all') {
    const run = () => {
      if (files) selectedFiles.value = [...files]
      state.returnOrigin = origin
      state.activeView = 'cad'
    }
    runWithLeaveGuard(run, '切换至 CAD 看图将清除本次任务')
  }

  function openInvoice(files?: readonly File[], origin: ReturnOrigin = 'all') {
    const run = () => {
      if (files) selectedFiles.value = [...files]
      state.returnOrigin = origin
      state.activeView = 'invoice'
    }
    runWithLeaveGuard(run, '切换至发票打印将清除本次任务')
  }

  function goHome(clearLocalSensitive = false) {
    const run = () => {
      if (clearLocalSensitive || state.activeView === 'cad' || state.activeView === 'invoice') {
        // 从 CAD 或发票退出时彻底释放本机文件，绝不带入服务器操作
        selectedFiles.value = []
      }
      state.activeView = 'home'
    }
    runWithLeaveGuard(run, '返回首页将清除本次任务')
  }

  function goBackFromWork() {
    if (state.returnOrigin === 'match' && selectedFiles.value.length > 0) {
      runWithLeaveGuard(() => {
        state.activeView = 'match'
      }, '返回适用工具将清除本次任务')
      return
    }
    goHome()
  }

  function setCategory(index: number) {
    state.activeCategory = index
  }

  function toggleHelp(next?: boolean) {
    state.helpOpen = typeof next === 'boolean' ? next : !state.helpOpen
  }

  return {
    capabilities: readonly(capabilities),
    capabilitiesLoaded: readonly(capabilitiesLoaded),
    capabilitiesError: readonly(capabilitiesError),
    selectedFiles: readonly(selectedFiles),
    hasUnfinishedJob: readonly(hasUnfinishedJob),
    leavingInProgress: readonly(leavingInProgress),
    pendingLeaveAction: readonly(pendingLeaveAction),
    pendingLeaveLabel: readonly(pendingLeaveLabel),
    state: readonly(state),
    operationMap,
    loadCapabilities,
    isToolInstalled,
    getToolAvailability,
    setSelectedFiles,
    appendSelectedFiles,
    removeSelectedFileAt,
    clearSelectedFiles,
    setUnfinishedJob,
    runWithLeaveGuard,
    confirmLeave,
    cancelLeave,
    openFilesForMatching,
    openDocumentTool,
    openCad,
    openInvoice,
    goHome,
    goBackFromWork,
    setCategory,
    toggleHelp,
  }
}
