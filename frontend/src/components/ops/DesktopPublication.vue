<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ApiError } from '@/api/http'
import { opsApi, type StagedDesktopInstaller, type StagedDesktopList } from '@/api/ops'
import SettingSection from '@/components/SettingSection.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import { formatDateTimeMinute } from '@/utils/time'

const staged = ref<StagedDesktopList | null>(null)
const selectedName = ref('')
const notes = ref('')
const password = ref('')
const loading = ref(false)
const busy = ref(false)
const confirmation = ref(false)
const error = ref('')
const receipt = ref('')

const items = computed(() => staged.value?.items ?? [])
const selected = computed<StagedDesktopInstaller | null>(() =>
  items.value.find(item => item.filename === selectedName.value) ?? null,
)
const canPublish = computed(() => Boolean(staged.value?.available && selected.value?.publishable && !busy.value))
const message = (e: unknown) => e instanceof ApiError || e instanceof Error ? e.message : String(e)

function formatSize(bytes: number) {
  if (bytes >= 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(2)} MB`
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${bytes} B`
}

async function refresh() {
  loading.value = true
  error.value = ''
  try {
    const res = await opsApi.stagedDesktopReleases()
    staged.value = res
    if (!res.items.some(item => item.filename === selectedName.value)) {
      const preferred = res.items.find(item => item.publishable) ?? res.items[0]
      selectedName.value = preferred?.filename ?? ''
    }
  } catch (e) {
    error.value = message(e)
  } finally {
    loading.value = false
  }
}
onMounted(refresh)

function openConfirmation() {
  if (!canPublish.value) return
  error.value = ''
  password.value = ''
  confirmation.value = true
}

function closeConfirmation() {
  confirmation.value = false
  password.value = ''
}

async function publish() {
  const target = selected.value
  if (!target || !target.publishable || !password.value || busy.value) return
  busy.value = true
  error.value = ''
  receipt.value = ''
  try {
    const res = await opsApi.publishStagedDesktopRelease({
      filename: target.filename,
      sha256: target.sha256,
      notes: notes.value.trim(),
      password: password.value,
    })
    password.value = ''
    confirmation.value = false
    notes.value = ''
    receipt.value = `已自动签名并发布 Windows V${res.version}，旧暂存包已自动清理，登录页下载与客户端自动更新已同步`
    await refresh()
  } catch (e) {
    error.value = message(e)
  } finally {
    busy.value = false
    password.value = ''
  }
}
</script>

<template>
  <SettingSection
    title="发布 Windows 更新"
    description="将打包好的新版安装包放入服务器升级目录后，在此核对文件并输入管理员密码，服务端自动完成签名与发布。"
    stacked
  >
    <div class="controls">
      <span v-if="staged?.current_version" class="current-ver">当前线上版本：V{{ staged.current_version }}</span>
      <span v-else-if="staged" class="hint">尚未发布 Windows 客户端</span>
      <el-button size="small" :loading="loading" :disabled="busy" @click="refresh">刷新升级目录</el-button>
    </div>

    <SiNotice v-if="error && !confirmation" type="warning" :title="error" :closable="false" />
    <SiNotice v-if="receipt" type="success" :title="receipt" :closable="false" />

    <p v-if="staged && !staged.staging_ready" class="hint">服务器尚未挂载 Windows 升级目录（deploy/desktop-staging）。</p>
    <p v-else-if="staged && !staged.signing_ready" class="hint">服务器尚未配置自动签名私钥（deploy/secrets/desktop-update.key）或与发布公钥不匹配。</p>

    <template v-else-if="staged">
      <p v-if="!items.length" class="hint">
        服务器升级目录中暂无待发布安装包。请将 <code>ShanghengSI-版本号-x64-setup.exe</code> 放入 <code>deploy/desktop-staging/</code> 后点击刷新。
      </p>
      <div v-else class="pkg-list" role="radiogroup" aria-label="服务器升级目录中的安装包">
        <label
          v-for="item in items"
          :key="item.filename"
          class="pkg-card"
          :class="{ selected: item.filename === selectedName, disabled: !item.publishable }"
        >
          <input
            v-model="selectedName"
            type="radio"
            name="staged-desktop-installer"
            :value="item.filename"
            :disabled="busy"
          />
          <div class="pkg-body">
            <div class="pkg-head">
              <strong>{{ item.filename }}</strong>
              <SiBadge :tone="item.publishable ? 'ok' : 'neutral'">
                {{ item.publishable ? `可发布 · V${item.version}` : (item.reason || `V${item.version}`) }}
              </SiBadge>
            </div>
            <div class="pkg-meta">
              <span>大小 {{ formatSize(item.size) }}</span>
              <span>放入时间 {{ formatDateTimeMinute(item.modified_at) }}</span>
            </div>
            <div class="pkg-sha">SHA-256：{{ item.sha256 }}</div>
          </div>
        </label>
      </div>

      <template v-if="selected">
        <label class="field">
          更新说明（可选）
          <el-input v-model="notes" type="textarea" maxlength="1000" :rows="3" placeholder="向员工弹窗展示的更新内容说明" :disabled="busy || !selected.publishable" />
        </label>
        <div class="controls">
          <el-button type="primary" :loading="busy" :disabled="!canPublish" @click="openConfirmation">
            确认是此文件并发布 V{{ selected.version }}
          </el-button>
        </div>
      </template>
    </template>
  </SettingSection>

  <el-dialog
    v-model="confirmation"
    title="确认发布 Windows 更新"
    width="min(460px, calc(100vw - 32px))"
    align-center
    append-to-body
    :close-on-click-modal="false"
    :close-on-press-escape="!busy"
    :show-close="!busy"
    @closed="closeConfirmation"
  >
    <form v-if="selected" @submit.prevent="publish">
      <p>确认由服务端自动签名并发布以下安装包：</p>
      <div class="confirm-box">
        <div><strong>{{ selected.filename }}</strong>（V{{ selected.version }}，{{ formatSize(selected.size) }}）</div>
        <div class="pkg-sha">SHA-256：{{ selected.sha256 }}</div>
      </div>
      <p class="hint">请输入当前管理员密码确认发布：</p>
      <el-input
        v-model="password"
        type="password"
        show-password
        aria-label="当前管理员密码"
        autocomplete="current-password"
        :disabled="busy"
      />
      <SiNotice v-if="error" class="field" type="warning" :title="error" :closable="false" />
      <div class="controls dialog-actions">
        <el-button :disabled="busy" @click="closeConfirmation">取消</el-button>
        <el-button type="primary" native-type="submit" :loading="busy" :disabled="!password">确认发布</el-button>
      </div>
    </form>
  </el-dialog>
</template>

<style scoped>
.controls { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.current-ver { font: var(--si-font-body); font-weight: 600; color: var(--si-ink-1); }
.dialog-actions { justify-content: flex-end; margin-top: 20px; }
.field { display: grid; gap: 4px; margin: 12px 0; max-width: 560px; }
.hint { color: var(--si-ink-3); font: var(--si-font-body); overflow-wrap: anywhere; }
.pkg-list { display: grid; gap: 8px; max-width: 680px; margin: 8px 0; }
.pkg-card {
  display: flex; align-items: flex-start; gap: 10px;
  padding: 10px 12px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-md);
  background: var(--si-surface-1); cursor: pointer;
}
.pkg-card input { accent-color: var(--si-brand); margin-top: 3px; }
.pkg-card.selected { border-color: var(--si-brand); background: var(--si-card-2); }
.pkg-card.disabled { opacity: 0.72; }
.pkg-body { display: grid; gap: 4px; flex: 1; min-width: 0; }
.pkg-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.pkg-meta { display: flex; flex-wrap: wrap; gap: 12px; font-size: 12px; color: var(--si-ink-3); }
.pkg-sha { font-family: var(--si-font-mono); font-size: 11px; color: var(--si-ink-3); word-break: break-all; }
.confirm-box {
  display: grid; gap: 4px; margin: 10px 0 12px; padding: 10px 12px;
  border: 1px solid var(--si-hair); border-radius: var(--si-radius-md);
  background: var(--si-card-2);
}
</style>
