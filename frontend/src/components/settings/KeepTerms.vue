<script setup lang="ts">
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import { onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { adminApi, type KeepTerm } from '@/api/admin'
import { ApiError } from '@/api/http'
import { formatDateTime } from '@/utils/time'
import EmptyState from '@/components/EmptyState.vue'

const items = ref<KeepTerm[]>([]), total = ref(0), page = ref(1), q = ref(''), busy = ref(false), error = ref('')
let version = 0

async function load() {
  const current = ++version; busy.value = true; error.value = ''
  try {
    // 每页 20 条，与接口分页一致（V31Q-88）
    const result = await adminApi.keepTerms({ q: q.value.trim(), page: page.value })
    if (current !== version) return
    total.value = result.total; items.value = result.items
    if (!items.value.length && total.value && page.value > 1) { page.value = Math.ceil(total.value / 20); await load() }
  } catch (e) { if (current === version) error.value = e instanceof ApiError ? e.message : '术语加载失败，请重试' }
  finally { if (current === version) busy.value = false }
}
function search() { page.value = 1; void load() }

async function approve(row: KeepTerm) {
  if (busy.value) return
  try {
    await ElMessageBox.confirm(
      `认可后该词将在“${row.scope}”范围内对新任务生效；启用的敏感词与强规则始终优先。`,
      '认可共享保留词',
      { type: 'info', confirmButtonText: '认可', cancelButtonText: '取消' },
    )
  } catch { return }
  busy.value = true; error.value = ''
  try {
    await adminApi.approveKeepTerm(row.term_hash)
    ElMessage.success('已认可')
    await load()
  } catch (e) { error.value = e instanceof ApiError ? e.message : '认可失败，请重试' }
  finally { busy.value = false }
}

async function revoke(row: KeepTerm) {
  if (busy.value) return
  try {
    await ElMessageBox.confirm(
      '撤销后，其他用户的新任务将立即恢复默认遮盖，已存在的个人保留不受影响。',
      '撤销共享认可',
      { type: 'warning', confirmButtonText: '撤销认可', cancelButtonText: '取消' },
    )
  } catch { return }
  busy.value = true; error.value = ''
  try {
    await adminApi.revokeKeepTerm(row.term_hash)
    ElMessage.success('已撤销认可')
    await load()
  } catch (e) { error.value = e instanceof ApiError ? e.message : '撤销失败，请重试' }
  finally { busy.value = false }
}

async function remove(row: KeepTerm) {
  try {
    await ElMessageBox.confirm(
      '删除后将清除该共享候选及所有保留记忆，新任务立即恢复默认遮盖，无法恢复。',
      '删除共享保留词',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch { return }
  busy.value = true; error.value = ''
  try {
    await adminApi.removeKeepTerm(row.term_hash)
    ElMessage.success('已删除')
    await load()
  } catch (e) { error.value = e instanceof ApiError ? e.message : '删除失败，请重试' }
  finally { busy.value = false }
}
onMounted(load)
</script>
<template>
  <div>
    <p class="keep-note">仅展示 2 位及以上不同用户保留的待审批共享候选与已认可词；单人保留仅本人有效，不跨用户共享，审批页不展示其他用户的原文内容。敏感词与强规则始终优先。</p>
    <div class="filters">
      <el-input v-model="q" clearable maxlength="100" placeholder="搜索共享保留词" aria-label="搜索共享保留词" @keyup.enter="search" @clear="search" />
      <el-button @click="search">搜索</el-button>
    </div>
    <SiNotice v-if="error" :title="error" type="error" :closable="false" />
    <el-table v-loading="busy" :data="items" size="small" max-height="480">
      <template #empty>
        <EmptyState compact title="没有待审批或已认可的共享保留词" description="2 位及以上不同用户在确认页保留同一非敏感术语后，会在此生成待审批候选。" />
      </template>
      <el-table-column prop="term" label="文字" min-width="160" show-overflow-tooltip />
      <el-table-column prop="users" label="保留人数" width="88" />
      <el-table-column prop="scope" label="适用范围" min-width="180" show-overflow-tooltip />
      <el-table-column label="状态" width="96">
        <template #default="{ row }">
          <SiBadge :tone="row.status === '已认可' ? 'brand' : 'warn'">{{ row.status }}</SiBadge>
        </template>
      </el-table-column>
      <el-table-column prop="hit_count" label="命中次数" width="88" />
      <el-table-column label="最近命中时间" width="160">
        <template #default="{ row }">{{ row.last_hit_at ? formatDateTime(row.last_hit_at) : '—' }}</template>
      </el-table-column>
      <el-table-column label="操作" width="160">
        <template #default="{ row }">
          <el-button v-if="row.status !== '已认可'" link type="primary" :disabled="busy" @click="approve(row)">认可</el-button>
          <el-button v-else link type="primary" :disabled="busy" @click="revoke(row)">撤销认可</el-button>
          <el-button link type="danger" :disabled="busy" @click="remove(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>
    <el-pagination v-model:current-page="page" :page-size="20" :total="total" layout="total, prev, pager, next" hide-on-single-page @current-change="load" />
  </div>
</template>
<style scoped>
.keep-note { margin: 0 0 12px; color: var(--si-ink-3); font: var(--si-font-caption); }
.filters { display: flex; gap: 8px; margin-bottom: 16px; }
.filters :deep(.el-input) { width: 240px; }
.el-pagination { margin-top: 12px; justify-content: flex-end; }
</style>
