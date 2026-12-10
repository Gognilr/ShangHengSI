<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ApiError } from '@/api/http'
import { opsApi } from '@/api/ops'
import SettingSection from '@/components/SettingSection.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import { platform } from '@/platform'

const channel = ref<{ available: boolean; version: string | null } | null>(null)
const installer = ref<Awaited<ReturnType<typeof platform.updater.pickRelease>>>(null)
const version = ref('')
const notes = ref('')
const password = ref('')
const busy = ref(false)
const confirmation = ref(false)
const error = ref('')
const receipt = ref('')
const validVersion = computed(() => /^(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})$/.test(version.value.trim()))
const message = (e: unknown) => e instanceof ApiError || e instanceof Error ? e.message : String(e)

async function refresh() {
  try { channel.value = await opsApi.desktopRelease() }
  catch (e) { error.value = message(e) }
}
onMounted(refresh)

async function choose() {
  error.value = ''; receipt.value = ''; installer.value = null
  busy.value = true
  try {
    installer.value = await platform.updater.pickRelease()
    version.value = installer.value?.version ?? ''
  } catch (e) { error.value = message(e) }
  finally { busy.value = false }
}

function closeConfirmation() {
  confirmation.value = false
  password.value = ''
}

async function publish() {
  if (!installer.value || !validVersion.value || !password.value || busy.value) return
  const target = version.value.trim()
  busy.value = true
  error.value = ''
  const releaseGuard = platform.lifecycle.acquireBusyGuard('upload')
  try {
    const request = opsApi.authorizeDesktopRelease({
      version: target, size: installer.value.size, sha256: installer.value.sha256,
      notes: notes.value.trim(), password: password.value,
    })
    password.value = ''
    const { ticket } = await request
    confirmation.value = false
    await platform.updater.publishRelease(ticket)
    receipt.value = `已发布 Windows V${target}，登录页下载已更新`
    installer.value = null
    notes.value = ''
    await refresh()
  } catch (e) {
    error.value = message(e)
    if (!confirmation.value) {
      installer.value = null
      await refresh()
    }
  } finally { releaseGuard(); busy.value = false; password.value = '' }
}
</script>

<template>
  <SettingSection title="发布 Windows 更新" description="发布后，客户端会自动检查新版，登录页下载同步更新。" stacked>
    <p v-if="channel?.version">当前版本 V{{ channel.version }}</p>
    <SiNotice v-if="error && !confirmation" type="warning" :title="error" :closable="false" />
    <SiNotice v-if="receipt" type="success" :title="receipt" :closable="false" />
    <p v-if="!platform.isDesktop" class="hint">请在管理员的 Windows 客户端完成签名与发布。</p>
    <p v-else-if="channel && !channel.available" class="hint">服务器尚未配置 Windows 发布公钥或发布目录。</p>
    <template v-else-if="channel?.available">
      <div class="controls">
        <el-button :disabled="busy" @click="choose">选择新版安装包</el-button>
        <el-button link type="primary" :disabled="busy" @click="platform.app.openServerSettings()">本机导入签名密钥</el-button>
      </div>
      <template v-if="installer">
        <p class="hint">{{ installer.filename }}</p>
        <p>安装包版本 V{{ version }}</p>
        <label class="field">更新说明<el-input v-model="notes" type="textarea" maxlength="1000" :rows="3" /></label>
        <el-button type="primary" :loading="busy" :disabled="!validVersion" @click="confirmation = true">发布新版</el-button>
      </template>
    </template>
  </SettingSection>
  <el-dialog v-model="confirmation" title="确认发布 Windows 更新" width="min(440px, calc(100vw - 32px))" align-center append-to-body
             :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy" @closed="closeConfirmation">
    <form @submit.prevent="publish">
      <p>复输当前账号密码，确认发布 Windows V{{ version.trim() }}。</p>
      <el-input v-model="password" type="password" aria-label="当前管理员密码" autocomplete="current-password" :disabled="busy" />
      <SiNotice v-if="error" class="field" type="warning" :title="error" :closable="false" />
      <div class="controls dialog-actions">
        <el-button :disabled="busy" @click="closeConfirmation">取消</el-button>
        <el-button type="primary" native-type="submit" :loading="busy" :disabled="!password">确认发布</el-button>
      </div>
    </form>
  </el-dialog>
</template>

<style scoped>
.controls { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.dialog-actions { justify-content: flex-end; margin-top: 20px; }
.field { display: grid; gap: 4px; margin: 12px 0; max-width: 520px; }
.hint { color: var(--si-ink-3); font: var(--si-font-body); overflow-wrap: anywhere; }
</style>
