import { reactive, readonly, shallowRef } from 'vue'
import {
  FALLBACK_CAPABILITIES,
  fetchCapabilities,
  type ToolboxCapabilities,
} from '../api/toolbox'
import type { ToolTarget } from '../utils/fileRouting'

export type ActiveRoute = 'home' | ToolTarget

const capabilities = shallowRef<ToolboxCapabilities>(FALLBACK_CAPABILITIES)
const capabilitiesLoaded = shallowRef(false)
const capabilitiesError = shallowRef('')
const stagedFiles = shallowRef<File[]>([])

const state = reactive({
  activeView: 'home' as ActiveRoute,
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

  function setStagedFiles(files: readonly File[]) {
    stagedFiles.value = [...files]
  }

  function consumeStagedFiles(): File[] {
    const out = stagedFiles.value
    stagedFiles.value = []
    return out
  }

  function clearAll() {
    stagedFiles.value = []
    state.clearVersion += 1
  }

  function navigate(target: ActiveRoute) {
    state.activeView = target
  }

  return {
    capabilities: readonly(capabilities),
    capabilitiesLoaded: readonly(capabilitiesLoaded),
    capabilitiesError: readonly(capabilitiesError),
    stagedFiles: readonly(stagedFiles),
    state: readonly(state),
    loadCapabilities,
    setStagedFiles,
    consumeStagedFiles,
    clearAll,
    navigate,
  }
}
