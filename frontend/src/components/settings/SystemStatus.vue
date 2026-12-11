<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { adminDataApi, type SystemStatus } from '@/api/admin'
import { ApiError } from '@/api/http'
import SettingSection from '@/components/SettingSection.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import { formatDateTime } from '@/utils/time'

/** 字节数显示为 MB / GB，保留 1 位小数。 */
function formatBytes(n: number | null | undefined): string {
  if (n === null || n === undefined) return '—'
  const gb = n / 1024 ** 3
  if (gb >= 1) return `${gb.toFixed(1)} GB`
  return `${(n / 1024 ** 2).toFixed(1)} MB`
}

defineProps<{ storageOnly?: boolean }>()
const estimateReasons = { insufficient_history: '备份统计不足 7 天，暂无法估算', no_growth: '近 30 天没有新增数据', unavailable: '无法读取数据盘剩余空间' }
const status = ref<SystemStatus | null>(null)
const statusLoading = ref(false)
const statusError = ref('')

async function loadStatus() {
  statusLoading.value = true
  statusError.value = ''
  try {
    status.value = await adminDataApi.systemStatus()
  } catch (e) {
    statusError.value = `加载失败：${e instanceof ApiError ? e.message : '请刷新页面'}`
  } finally {
    statusLoading.value = false
  }
}

onMounted(loadStatus)
</script>

<template>
<SettingSection v-loading="statusLoading"  :title="storageOnly ? '业务数据与备份' : '系统状态'" :description="storageOnly ? '业务数据占用与最近备份的独立统计。' : '版本、任务队列与存储占用。'">
      <template #actions><el-button :loading="statusLoading" @click="loadStatus">{{ storageOnly ? '刷新数据统计' : '刷新系统状态' }}</el-button></template>
      <SiNotice v-if="statusError" type="error" :closable="false" :title="statusError" />
      <div v-if="status" class="system-stats">
        <div v-if="!storageOnly" class="stat"><div class="stat-label">版本号</div><div class="stat-value">{{ status.version }}</div></div>
        <div v-if="!storageOnly" class="stat"><div class="stat-label">排队任务数</div><div class="stat-value">{{ status.queued_jobs }}</div></div>
        <div class="stat"><div class="stat-label">会话数</div><div class="stat-value">{{ status.assistant_sessions }}</div></div>
        <div v-if="!storageOnly" class="stat"><div class="stat-label">数据盘剩余空间</div><div class="stat-value">{{ formatBytes(status.data_free_bytes) }}</div></div>
        <div class="stat"><div class="stat-label">原件占用</div><div class="stat-value">{{ formatBytes(status.files_bytes) }}</div></div>
        <div class="stat"><div class="stat-label">数据库占用</div><div class="stat-value">{{ formatBytes(status.db_bytes) }}</div></div>
        <div class="stat"><div class="stat-label">预计可用天数</div><div class="stat-value" :class="{ warning: status.estimated_days !== null && status.estimated_days < 30 }">{{ status.estimated_days ?? '—' }}</div></div>
        <div class="stat"><div class="stat-label">备份目录占用</div><div class="stat-value">{{ formatBytes(status.backup_dir_bytes) }}</div></div>
        <div class="stat"><div class="stat-label">最近一次备份大小</div><div class="stat-value">{{ formatBytes(status.latest_backup_bytes) }}</div></div>
        <div v-if="!storageOnly" class="stat"><div class="stat-label">备份盘剩余空间</div><div class="stat-value">{{ formatBytes(status.backup_free_bytes) }}</div></div>
      </div>
      <template v-if="status">
        <h3 v-if="!storageOnly">本地模型</h3><el-table v-if="!storageOnly" :data="status.local_models" size="small"><el-table-column prop="purpose" label="用途" min-width="120" /><el-table-column prop="version" label="版本" min-width="180" show-overflow-tooltip /><el-table-column label="校验" width="90"><template #default="{row}">{{ ['sha256_verified','package_verified','container_verified'].includes(row.verification) ? '通过' : '未通过' }}</template></el-table-column><el-table-column label="状态" width="90"><template #default="{row}"><span :class="{ warning: row.status === 'unavailable' }">{{ row.status === 'enabled' ? '已启用' : row.status === 'disabled' ? '未启用' : '不可用' }}</span></template></el-table-column></el-table>
        <p class="hint">存储用量统计时间：{{ formatDateTime(status.storage_measured_at) }}</p>
        <p v-if="status.backup_stats_at" class="hint">备份三项（{{ formatDateTime(status.backup_stats_at) }} 备份时统计）</p>
        <p v-if="status.estimate_reason" class="hint">{{ estimateReasons[status.estimate_reason] }}</p>
      </template>
    </SettingSection>
</template>

<style scoped>
.system-stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 12px; }
.stat-value { overflow-wrap: anywhere; }
.warning { color: var(--si-warn-ink); }
</style>
