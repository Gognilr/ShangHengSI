<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ArrowUpCircle, X } from '@lucide/vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import { platform, type DesktopUpdateCheckResult } from '@/platform'

/** 桌面端应用内更新提醒（左下角侧栏）：温和提示不弹原生系统窗，点击确认后无向导覆盖热升级并自动重启。 */
const props = defineProps<{ collapsed: boolean }>()

const info = ref<DesktopUpdateCheckResult | null>(null)
const updatesDisabled = ref(false)
const dismissedVersion = ref('')
const dialogOpen = ref(false)
const checking = ref(false)
const installing = ref(false)
const installError = ref('')

let stopAvailable: (() => void) | null = null
let stopRequested: (() => void) | null = null

const hasNewVersion = computed(() => {
  const s = info.value
  return Boolean(s && (s.status === 'available' || (s.status === 'unconfigured' && s.latestVersion)))
})
const canAutoInstall = computed(() => info.value?.status === 'available')
const showPill = computed(() =>
  platform.isDesktop
  && !updatesDisabled.value
  && hasNewVersion.value
  && info.value?.latestVersion !== dismissedVersion.value,
)
const versionLabel = computed(() => {
  const v = info.value?.latestVersion
  return v ? `V${v.replace(/^v/i, '')}` : ''
})
const currentLabel = computed(() => {
  const v = info.value?.currentVersion
  return v ? `V${v.replace(/^v/i, '')}` : ''
})
const packageSizeText = computed(() => {
  const size = info.value?.packageSize
  if (!size || size <= 0) return ''
  return `${(size / 1024 / 1024).toFixed(2)} MB`
})
const notesText = computed(() => {
  const raw = info.value?.notes?.trim()
  if (raw) return raw
  return info.value?.message || '包含功能与稳定性改进。'
})

function applyResult(res: DesktopUpdateCheckResult, openIfManual: boolean) {
  info.value = res
  if (res.status === 'available' || (res.status === 'unconfigured' && res.latestVersion)) {
    if (openIfManual) {
      dismissedVersion.value = ''
      installError.value = ''
      dialogOpen.value = true
    }
  } else if (openIfManual) {
    installError.value = ''
    dialogOpen.value = true
  }
}

async function checkUpdate(manual = false) {
  if (!platform.isDesktop || updatesDisabled.value || checking.value || installing.value) return
  checking.value = true
  if (manual) {
    installError.value = ''
    dialogOpen.value = true
  }
  try {
    const res = await platform.updater.check()
    applyResult(res, manual)
  } finally {
    checking.value = false
  }
}

function dismissPill() {
  if (info.value?.latestVersion) dismissedVersion.value = info.value.latestVersion
}

function openDialog() {
  installError.value = ''
  dialogOpen.value = true
  if (!info.value) void checkUpdate(true)
}

async function confirmInstall() {
  if (!canAutoInstall.value || installing.value) return
  installing.value = true
  installError.value = ''
  try {
    await platform.updater.installAndRestart()
  } catch (err) {
    installError.value = err instanceof Error ? err.message : String(err)
  } finally {
    installing.value = false
  }
}

defineExpose({
  openDialog: () => void checkUpdate(true),
  hasNewVersion,
  versionLabel,
})

onMounted(async () => {
  if (!platform.isDesktop) return
  const appInfo = await platform.app.getAppInfo()
  if (appInfo?.updatesDisabled) {
    updatesDisabled.value = true
    return
  }
  stopAvailable = platform.updater.onAvailable(res => applyResult(res, false))
  stopRequested = platform.updater.onCheckRequested(() => void checkUpdate(true))
  void checkUpdate(false)
})

onBeforeUnmount(() => {
  stopAvailable?.()
  stopRequested?.()
  stopAvailable = null
  stopRequested = null
})
</script>

<template>
  <template v-if="platform.isDesktop && !updatesDisabled">
    <div v-if="showPill && !props.collapsed" class="update-pill" role="status">
      <button type="button" class="pill-main" @click="openDialog">
        <ArrowUpCircle :size="16" :stroke-width="1.9" aria-hidden="true" />
        <span class="pill-text">发现新版本 {{ versionLabel }}</span>
        <span class="pill-action">更新</span>
      </button>
      <button type="button" class="pill-close" aria-label="暂不提示此版本" @click="dismissPill">
        <X :size="14" :stroke-width="1.8" aria-hidden="true" />
      </button>
    </div>
    <el-tooltip v-else-if="showPill && props.collapsed" :content="`发现新版本 ${versionLabel}，点击更新`" placement="right">
      <button type="button" class="pill-compact" :aria-label="`发现新版本 ${versionLabel}，点击更新`" @click="openDialog">
        <ArrowUpCircle :size="18" :stroke-width="1.9" aria-hidden="true" />
        <i class="pill-dot" aria-hidden="true" />
      </button>
    </el-tooltip>

    <el-dialog
      v-model="dialogOpen"
      width="440px"
      append-to-body
      :close-on-click-modal="!installing"
      :close-on-press-escape="!installing"
      :show-close="!installing"
      :title="hasNewVersion ? `发现新版本 ${versionLabel}` : '检查客户端更新'"
    >
      <div v-if="checking && !hasNewVersion" class="update-loading">正在检查公司服务器上的客户端版本…</div>
      <div v-else-if="hasNewVersion" class="update-body">
        <div class="ver-row">
          <SiBadge v-if="currentLabel" tone="neutral">当前 {{ currentLabel }}</SiBadge>
          <span v-if="currentLabel" class="arrow" aria-hidden="true">→</span>
          <SiBadge tone="brand">新版 {{ versionLabel }}</SiBadge>
          <span v-if="packageSizeText" class="size">{{ packageSizeText }}</span>
        </div>
        <p class="notes">{{ notesText }}</p>
        <p v-if="canAutoInstall" class="hint">
          确认后将自动下载、校验签名并直接覆盖升级（保留本机配置与发票夹绑定），完成后自动重启新版客户端。
        </p>
        <SiNotice v-else type="info" title="当前版本暂未通过应用内自动更新签名" :description="info?.message" :closable="false" />
        <SiNotice v-if="installError" type="warning" :title="installError" :closable="false" />
      </div>
      <div v-else class="update-body">
        <SiNotice
          :type="info?.status === 'error' || info?.status === 'incompatible' ? 'warning' : 'success'"
          :title="info?.status === 'up_to_date' ? '当前已是最新版本' : '检查结果'"
          :description="info?.message || '暂未发现可用更新。'"
          :closable="false"
        />
      </div>
      <template #footer>
        <el-button :disabled="installing" @click="dialogOpen = false">
          {{ hasNewVersion ? '稍后再说' : '关闭' }}
        </el-button>
        <el-button
          v-if="canAutoInstall"
          type="primary"
          :loading="installing"
          @click="confirmInstall"
        >
          {{ installing ? '正在下载并校验…' : '立即更新并重启' }}
        </el-button>
      </template>
    </el-dialog>
  </template>
</template>

<style scoped>
.update-pill {
  flex: none;
  display: flex;
  align-items: center;
  gap: 2px;
  margin-top: 8px;
  padding: 2px 4px 2px 2px;
  border: 1px solid var(--si-brand-line);
  border-radius: var(--si-radius-control);
  background: var(--si-blue-tint);
  color: var(--si-blue-ink);
}
.pill-main {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border: 0;
  border-radius: var(--si-radius-sm);
  background: transparent;
  color: inherit;
  font: var(--si-font-meta);
  font-weight: 600;
  text-align: left;
  cursor: pointer;
}
.pill-main:hover { background: color-mix(in srgb, var(--si-brand-line) 24%, transparent); }
.pill-main svg { flex: none; color: var(--si-brand); }
.pill-text { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pill-action { flex: none; padding: 1px 7px; border-radius: var(--si-radius-badge); background: var(--si-brand); color: var(--si-white); font: var(--si-font-badge); font-weight: 600; }
.pill-close { flex: none; display: grid; place-items: center; width: 24px; height: 24px; padding: 0; border: 0; border-radius: var(--si-radius-sm); background: transparent; color: var(--si-ink-3); cursor: pointer; }
.pill-close:hover { background: color-mix(in srgb, var(--si-brand-line) 30%, transparent); color: var(--si-ink-1); }

.pill-compact {
  position: relative;
  flex: none;
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  margin: 8px auto 0;
  padding: 0;
  border: 1px solid var(--si-brand-line);
  border-radius: var(--si-radius-control);
  background: var(--si-blue-tint);
  color: var(--si-brand);
  cursor: pointer;
}
.pill-compact:hover { background: color-mix(in srgb, var(--si-blue-tint) 70%, var(--si-brand-line)); }
.pill-dot { position: absolute; top: 4px; right: 4px; width: 7px; height: 7px; border-radius: 50%; background: var(--si-brand); border: 1.5px solid var(--si-bg-side); }

.update-loading { padding: 12px 0; color: var(--si-ink-2); font: var(--si-font-body); }
.update-body { display: grid; gap: 12px; }
.ver-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.arrow { color: var(--si-ink-3); font: var(--si-font-meta); }
.size { margin-left: auto; color: var(--si-ink-3); font: var(--si-font-meta); font-variant-numeric: tabular-nums; }
.notes { margin: 0; padding: 10px 12px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); background: var(--si-surface-2); color: var(--si-ink-1); font: var(--si-font-body); white-space: pre-line; line-height: 1.6; }
.hint { margin: 0; color: var(--si-ink-3); font: var(--si-font-meta); line-height: 1.55; }
</style>
