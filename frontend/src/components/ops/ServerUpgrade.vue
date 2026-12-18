<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ApiError } from '@/api/http'
import {
  opsApi,
  type ServerUpgradeJob,
  type StagedServerList,
  type StagedServerPackage,
} from '@/api/ops'
import SettingSection from '@/components/SettingSection.vue'
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import { formatDateTimeMinute } from '@/utils/time'

const emit = defineEmits<{ upgraded: [] }>()

const staged = ref<StagedServerList | null>(null)
const selectedName = ref('')
const password = ref('')
const loading = ref(false)
const busy = ref(false)
const confirmation = ref(false)
const error = ref('')
const receipt = ref('')
const activeJob = ref<ServerUpgradeJob | null>(null)
const reconnecting = ref(false)
let pollTimer: ReturnType<typeof setTimeout> | undefined
let alive = true

const items = computed(() => staged.value?.items ?? [])
const recentJobs = computed(() => staged.value?.recent_jobs ?? [])
const selected = computed<StagedServerPackage | null>(() =>
  items.value.find(item => item.filename === selectedName.value) ?? null,
)
const running = computed(() => activeJob.value?.state === 'running')
const canUpgrade = computed(() =>
  Boolean(staged.value?.available && selected.value?.upgradable && !busy.value && !running.value),
)
const message = (e: unknown) => (e instanceof ApiError || e instanceof Error ? e.message : String(e))

function formatSize(bytes: number) {
  if (bytes >= 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`
  if (bytes >= 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${bytes} B`
}

function stopPoll() {
  clearTimeout(pollTimer)
  pollTimer = undefined
}

function schedulePoll(jobId: string) {
  stopPoll()
  if (!alive) return
  pollTimer = setTimeout(() => void pollJob(jobId), 3000)
}

async function pollJob(jobId: string) {
  stopPoll()
  if (!alive) return
  try {
    const job = await opsApi.serverUpgradeJob(jobId)
    if (!alive) return
    reconnecting.value = false
    activeJob.value = job
    if (job.state === 'running') {
      schedulePoll(jobId)
    } else if (job.state === 'succeeded') {
      receipt.value = job.message || `服务器已升级至 V${job.to_version}`
      error.value = ''
      await refresh()
      emit('upgraded')
    } else {
      error.value = job.message || '服务器升级未成功完成，请检查服务器日志'
      await refresh()
    }
  } catch {
    if (!alive) return
    // 应用容器在升级切换期间会短暂重启，断线后继续轮询同一任务，不重复提交。
    reconnecting.value = true
    schedulePoll(jobId)
  }
}

async function refresh() {
  loading.value = true
  if (!running.value) error.value = ''
  try {
    const res = await opsApi.stagedServerReleases()
    if (!alive) return
    staged.value = res
    if (!res.items.some(item => item.filename === selectedName.value)) {
      const preferred = res.items.find(item => item.upgradable) ?? res.items[0]
      selectedName.value = preferred?.filename ?? ''
    }
    if (res.active_job && res.active_job.state === 'running') {
      activeJob.value = res.active_job
      schedulePoll(res.active_job.job_id)
    }
  } catch (e) {
    if (alive) error.value = message(e)
  } finally {
    if (alive) loading.value = false
  }
}

onMounted(refresh)
onBeforeUnmount(() => {
  alive = false
  stopPoll()
})

function openConfirmation() {
  if (!canUpgrade.value) return
  error.value = ''
  password.value = ''
  confirmation.value = true
}

function closeConfirmation() {
  confirmation.value = false
  password.value = ''
}

async function upgrade() {
  const target = selected.value
  if (!target || !target.upgradable || !password.value || busy.value || running.value) return
  busy.value = true
  error.value = ''
  receipt.value = ''
  try {
    const job = await opsApi.startServerUpgrade({
      filename: target.filename,
      sha256: target.sha256,
      password: password.value,
    })
    password.value = ''
    confirmation.value = false
    activeJob.value = job
    reconnecting.value = false
    schedulePoll(job.job_id)
  } catch (e) {
    error.value = message(e)
  } finally {
    busy.value = false
    password.value = ''
  }
}

const jobStateText: Record<ServerUpgradeJob['state'], string> = {
  running: '升级中',
  succeeded: '成功',
  failed: '失败',
  interrupted: '中断',
}
</script>

<template>
  <SettingSection
    title="升级服务器"
    description="将服务器发布包放入固定升级目录后，在此核对版本并输入管理员密码即可升级，升级前会自动执行数据库与原件备份。"
    stacked
  >
    <div class="controls">
      <span v-if="staged?.current_version" class="current-ver">当前线上版本：V{{ staged.current_version }}</span>
      <el-button size="small" :loading="loading" :disabled="busy || running" @click="refresh">刷新升级目录</el-button>
    </div>

    <SiNotice v-if="error && !confirmation" type="warning" :title="error" :closable="false" />
    <SiNotice v-if="receipt" type="success" :title="receipt" :closable="false" />
    <SiNotice
      v-if="running && activeJob"
      type="info"
      :title="`正在升级服务器：V${activeJob.from_version || staged?.current_version || '?'} → V${activeJob.to_version}`"
      :description="reconnecting ? '服务正在重启切换中，等待恢复连接并读取最终结果…' : activeJob.stage"
      :closable="false"
    />

    <p v-if="staged && !staged.staging_ready" class="hint">
      服务器尚未挂载升级目录（<code>deploy/server-staging</code>）。
    </p>
    <p v-else-if="staged && !staged.runner_ready" class="hint">
      宿主机尚未启动升级服务。请在服务器部署目录运行 <code>sudo bash ops-agent/install_server_upgrade.sh</code> 后刷新。
    </p>

    <template v-else-if="staged">
      <p v-if="!items.length" class="hint">
        服务器升级目录中暂无待升级发布包。请将 <code>aireview-版本号.tar.gz</code>（或增量包）放入 <code>deploy/server-staging/</code> 后点击刷新。
      </p>
      <div v-else class="pkg-list" role="radiogroup" aria-label="服务器升级目录中的发布包">
        <label
          v-for="item in items"
          :key="item.filename"
          class="pkg-card"
          :class="{ selected: item.filename === selectedName, disabled: !item.upgradable }"
        >
          <input
            v-model="selectedName"
            type="radio"
            name="staged-server-package"
            :value="item.filename"
            :disabled="busy || running"
          />
          <div class="pkg-body">
            <div class="pkg-head">
              <strong>{{ item.filename }}</strong>
              <SiBadge :tone="item.upgradable ? 'ok' : 'neutral'">
                {{ item.upgradable ? `可升级 · V${item.version}` : (item.reason || `V${item.version}`) }}
              </SiBadge>
              <SiBadge tone="neutral">{{ item.incremental ? '增量包' : '完整包' }}</SiBadge>
            </div>
            <div class="pkg-meta">
              <span>大小 {{ formatSize(item.size) }}</span>
              <span>放入时间 {{ formatDateTimeMinute(item.modified_at) }}</span>
            </div>
            <div class="pkg-sha">SHA-256：{{ item.sha256 }}</div>
          </div>
        </label>
      </div>

      <div v-if="selected" class="controls">
        <el-button type="primary" :loading="busy" :disabled="!canUpgrade" @click="openConfirmation">
          确认是此文件并升级 V{{ selected.version }}
        </el-button>
      </div>
    </template>

    <details v-if="recentJobs.length" class="history">
      <summary>最近服务器升级记录（{{ recentJobs.length }}）</summary>
      <ul class="history-list">
        <li v-for="j in recentJobs" :key="j.job_id">
          <span>V{{ j.from_version || '?' }} → V{{ j.to_version }}</span>
          <SiBadge :tone="j.state === 'succeeded' ? 'ok' : j.state === 'running' ? 'neutral' : 'warn'">
            {{ jobStateText[j.state] }}
          </SiBadge>
          <span class="hint">{{ formatDateTimeMinute(j.started_at) }}</span>
          <span v-if="j.message" class="hint">{{ j.message }}</span>
        </li>
      </ul>
    </details>
  </SettingSection>

  <el-dialog
    v-model="confirmation"
    title="确认升级服务器"
    width="min(460px, calc(100vw - 32px))"
    align-center
    append-to-body
    :close-on-click-modal="false"
    :close-on-press-escape="!busy"
    :show-close="!busy"
    @closed="closeConfirmation"
  >
    <form v-if="selected" @submit.prevent="upgrade">
      <p>确认使用以下发布包升级服务器（升级前自动备份，切换期间页面会短暂断线重连）：</p>
      <div class="confirm-box">
        <div>
          <strong>{{ selected.filename }}</strong>
          （V{{ staged?.current_version || '?' }} → V{{ selected.version }}，{{ formatSize(selected.size) }}）
        </div>
        <div class="pkg-sha">SHA-256：{{ selected.sha256 }}</div>
      </div>
      <p class="hint">请输入当前管理员密码确认升级：</p>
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
        <el-button type="primary" native-type="submit" :loading="busy" :disabled="!password">确认升级</el-button>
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
.history { margin-top: 8px; }
.history summary { cursor: pointer; color: var(--si-brand); font: var(--si-font-body); }
.history-list { list-style: none; padding: 0; margin: 8px 0 0; display: grid; gap: 6px; }
.history-list li { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font: var(--si-font-body); }
</style>
