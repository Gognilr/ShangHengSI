<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Image as ImageIcon, RefreshCw, Search } from '@lucide/vue'
import {
  feedbackApi,
  FEEDBACK_CATEGORY_LABELS,
  FEEDBACK_STATUS_LABELS,
  openFeedbackCount,
  type AdminFeedbackItem,
  type FeedbackCategory,
  type FeedbackCounts,
  type FeedbackStatus,
} from '@/api/feedback'
import { ApiError } from '@/api/http'
import EmptyState from '@/components/EmptyState.vue'
import SettingSection from '@/components/SettingSection.vue'
import SiBadge, { type BadgeTone } from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import { formatDateTime, formatDateTimeMinute } from '@/utils/time'

const loading = ref(false)
const error = ref('')
const items = ref<AdminFeedbackItem[]>([])
const counts = ref<FeedbackCounts>({ open: 0, in_progress: 0, resolved: 0, wontfix: 0, total: 0 })
const total = ref(0)
const page = ref(1)
const pageSize = 20

const filters = reactive<{
  category: FeedbackCategory | ''
  status: FeedbackStatus | ''
  q: string
  dateRange: [string, string] | null
}>({
  category: '',
  status: '',
  q: '',
  dateRange: null,
})

const drawerOpen = ref(false)
const selected = ref<AdminFeedbackItem | null>(null)
const saving = ref(false)
const saveError = ref('')
const editForm = reactive<{
  status: FeedbackStatus
  admin_reply: string
  admin_note: string
}>({
  status: 'open',
  admin_reply: '',
  admin_note: '',
})

const statusCapsules = computed(() => [
  { key: '' as const, label: '全部', count: counts.value.total },
  { key: 'open' as const, label: '待处理', count: counts.value.open },
  { key: 'in_progress' as const, label: '处理中', count: counts.value.in_progress },
  { key: 'resolved' as const, label: '已解决', count: counts.value.resolved },
  { key: 'wontfix' as const, label: '不予采纳', count: counts.value.wontfix },
])

function statusTone(status: FeedbackStatus): BadgeTone {
  if (status === 'resolved') return 'ok'
  if (status === 'in_progress') return 'brand'
  if (status === 'wontfix') return 'neutral'
  return 'warn'
}

function orgLabel(row: AdminFeedbackItem): string {
  const parts = [row.company_name, row.department_name].filter(Boolean)
  return parts.length ? parts.join(' / ') : '未分配部门'
}

function sourceLabel(row: AdminFeedbackItem): string {
  const ctx = row.context_json
  if (!ctx?.client_kind) return '未附带'
  if (ctx.client_kind === 'windows') {
    return ctx.client_version ? `Windows v${ctx.client_version}` : 'Windows 客户端'
  }
  return 'Web'
}

async function load(resetPage = false) {
  if (resetPage) page.value = 1
  loading.value = true
  error.value = ''
  try {
    const res = await feedbackApi.listAdmin({
      category: filters.category,
      status: filters.status,
      q: filters.q,
      from: filters.dateRange?.[0] || undefined,
      to: filters.dateRange?.[1] || undefined,
      page: page.value,
      page_size: pageSize,
    })
    items.value = res.items
    counts.value = res.counts
    openFeedbackCount.value = res.counts.open
    total.value = res.total
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : '加载用户反馈列表失败。'
  } finally {
    loading.value = false
  }
}

function selectStatus(next: FeedbackStatus | '') {
  filters.status = next
  void load(true)
}

function resetFilters() {
  filters.category = ''
  filters.status = ''
  filters.q = ''
  filters.dateRange = null
  void load(true)
}

function openDetail(row: AdminFeedbackItem) {
  selected.value = row
  editForm.status = row.status
  editForm.admin_reply = row.admin_reply ?? ''
  editForm.admin_note = row.admin_note ?? ''
  saveError.value = ''
  drawerOpen.value = true
}

async function saveDetail() {
  if (!selected.value || saving.value) return
  saving.value = true
  saveError.value = ''
  try {
    const updated = await feedbackApi.updateAdmin(selected.value.id, {
      status: editForm.status,
      admin_reply: editForm.admin_reply.trim() || null,
      admin_note: editForm.admin_note.trim() || null,
    })
    selected.value = updated
    ElMessage.success('反馈处理状态已保存')
    await load(false)
  } catch (e) {
    saveError.value = e instanceof ApiError ? e.message : '保存失败，请稍后重试。'
  } finally {
    saving.value = false
  }
}

onMounted(() => {
  void load(false)
})
</script>

<template>
  <SettingSection
    title="用户反馈"
    description="集中查看和处理员工提交的 BUG 反馈与功能需求；附图默认保留 180 天，到期自动清理。"
    stacked
  >
    <template #actions>
      <el-button :loading="loading" @click="load(false)">
        <RefreshCw :size="15" :stroke-width="1.75" class="btn-ico" />
        刷新
      </el-button>
    </template>

    <div class="capsules" role="tablist" aria-label="按状态筛选">
      <button
        v-for="cap in statusCapsules"
        :key="cap.key || 'all'"
        type="button"
        role="tab"
        class="capsule"
        :class="{ active: filters.status === cap.key }"
        :aria-selected="filters.status === cap.key"
        @click="selectStatus(cap.key)"
      >
        <span>{{ cap.label }}</span>
        <span class="cap-num num">{{ cap.count }}</span>
      </button>
    </div>

    <div class="filter-bar">
      <el-select v-model="filters.category" placeholder="反馈类型" clearable class="f-cat" @change="load(true)">
        <el-option label="BUG 反馈" value="bug" />
        <el-option label="功能需求" value="feature" />
      </el-select>
      <el-date-picker
        v-model="filters.dateRange"
        type="daterange"
        value-format="YYYY-MM-DD"
        range-separator="至"
        start-placeholder="开始日期"
        end-placeholder="结束日期"
        clearable
        class="f-date"
        @change="load(true)"
      />
      <el-input
        v-model="filters.q"
        placeholder="搜索标题或详细说明"
        clearable
        class="f-q"
        @keyup.enter="load(true)"
        @clear="load(true)"
      >
        <template #prefix><Search :size="15" :stroke-width="1.75" /></template>
      </el-input>
      <el-button type="primary" @click="load(true)">查询</el-button>
      <el-button text @click="resetFilters">重置</el-button>
    </div>

    <SiNotice v-if="error" type="warning" :title="error" :closable="false" class="mt-12" />

    <div v-else-if="loading && !items.length" class="loading-box">正在加载反馈记录…</div>
    <EmptyState
      v-else-if="!items.length"
      title="暂无符合条件的反馈"
      description="员工可通过侧栏底部的「反馈」入口提交问题或功能建议。"
    />
    <template v-else>
      <div class="table-wrap">
        <table class="fb-table">
          <thead>
            <tr>
              <th class="col-type">类型</th>
              <th>标题</th>
              <th class="col-user">提交人</th>
              <th class="col-src">来源端</th>
              <th class="col-status">状态</th>
              <th class="col-time">提交时间</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in items" :key="row.id" class="fb-row" @click="openDetail(row)">
              <td class="col-type">
                <SiBadge :tone="row.category === 'bug' ? 'danger' : 'ai'">
                  {{ FEEDBACK_CATEGORY_LABELS[row.category] }}
                </SiBadge>
              </td>
              <td class="col-title">
                <span class="title-text">{{ row.title }}</span>
                <span v-if="row.images.length" class="img-tag num">
                  <ImageIcon :size="13" :stroke-width="1.75" aria-hidden="true" />
                  {{ row.images.length }}
                </span>
              </td>
              <td class="col-user">
                <div class="user-main">{{ row.display_name }}</div>
                <div class="user-sub">{{ orgLabel(row) }}</div>
              </td>
              <td class="col-src">
                <SiBadge :tone="row.context_json?.client_kind === 'windows' ? 'brand' : 'neutral'">
                  {{ sourceLabel(row) }}
                </SiBadge>
              </td>
              <td class="col-status">
                <SiBadge :tone="statusTone(row.status)" dot>
                  {{ FEEDBACK_STATUS_LABELS[row.status] }}
                </SiBadge>
              </td>
              <td class="col-time num">{{ formatDateTimeMinute(row.created_at) }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="total > pageSize" class="pager">
        <el-pagination
          v-model:current-page="page"
          :page-size="pageSize"
          :total="total"
          layout="total, prev, pager, next"
          @current-change="load(false)"
        />
      </div>
    </template>
  </SettingSection>

  <el-drawer
    v-model="drawerOpen"
    :title="selected?.title || '反馈详情'"
    size="min(520px, 100vw)"
    destroy-on-close
  >
    <div v-if="selected" class="drawer-body">
      <div class="drawer-badges">
        <SiBadge :tone="selected.category === 'bug' ? 'danger' : 'ai'">
          {{ FEEDBACK_CATEGORY_LABELS[selected.category] }}
        </SiBadge>
        <SiBadge :tone="statusTone(selected.status)" dot>
          {{ FEEDBACK_STATUS_LABELS[selected.status] }}
        </SiBadge>
        <span class="meta-text num">{{ formatDateTime(selected.created_at) }}</span>
      </div>

      <section class="detail-block">
        <h3>提交信息</h3>
        <dl class="kv">
          <dt>提交人</dt>
          <dd>{{ selected.display_name }}（{{ selected.username }}）</dd>
          <dt>公司 / 部门</dt>
          <dd>{{ orgLabel(selected) }}</dd>
          <dt>来源端</dt>
          <dd>{{ sourceLabel(selected) }}</dd>
          <template v-if="selected.context_json?.route">
            <dt>页面路径</dt>
            <dd class="mono">{{ selected.context_json.route }}</dd>
          </template>
          <template v-if="selected.context_json?.user_agent">
            <dt>浏览器标识</dt>
            <dd class="ua-text">{{ selected.context_json.user_agent }}</dd>
          </template>
        </dl>
      </section>

      <section class="detail-block">
        <h3>详细说明</h3>
        <p class="desc-text">{{ selected.description }}</p>
      </section>

      <section v-if="selected.images.length" class="detail-block">
        <h3>截图（{{ selected.images.length }} 张）</h3>
        <div class="img-grid">
          <el-image
            v-for="(img, idx) in selected.images"
            :key="img.id"
            :src="img.url"
            :preview-src-list="selected.images.map(i => i.url)"
            :initial-index="idx"
            fit="cover"
            preview-teleported
            class="fb-image"
            alt="反馈截图"
          />
        </div>
      </section>

      <section class="detail-block form-block">
        <h3>处理与回复</h3>
        <label class="field">
          <span>状态</span>
          <el-select v-model="editForm.status" :disabled="saving">
            <el-option label="待处理" value="open" />
            <el-option label="处理中" value="in_progress" />
            <el-option label="已解决" value="resolved" />
            <el-option label="不予采纳" value="wontfix" />
          </el-select>
        </label>

        <label class="field">
          <span>公开回复（提交人可见，变更后推送未读提醒）</span>
          <el-input
            v-model="editForm.admin_reply"
            type="textarea"
            :rows="3"
            maxlength="2000"
            show-word-limit
            :disabled="saving"
            placeholder="填写给员工的回复说明"
          />
        </label>

        <label class="field">
          <span>内部备注（仅管理员可见，绝不展示给提交人）</span>
          <el-input
            v-model="editForm.admin_note"
            type="textarea"
            :rows="3"
            maxlength="2000"
            show-word-limit
            :disabled="saving"
            placeholder="记录排查过程或版本排期备注"
          />
        </label>

        <p v-if="selected.handled_by_name" class="handler-tip">
          最近处理人：{{ selected.handled_by_name }} · 更新于 {{ formatDateTimeMinute(selected.updated_at) }}
        </p>

        <SiNotice v-if="saveError" type="warning" :title="saveError" :closable="false" />
      </section>
    </div>

    <template #footer>
      <el-button :disabled="saving" @click="drawerOpen = false">取消</el-button>
      <el-button type="primary" :loading="saving" @click="saveDetail">保存</el-button>
    </template>
  </el-drawer>
</template>

<style scoped>
.btn-ico { margin-right: 4px; }
.capsules { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; }
.capsule {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  height: 34px;
  padding: 0 14px;
  border: 1px solid var(--si-hair);
  border-radius: var(--si-radius-badge);
  background: var(--si-surface-1);
  color: var(--si-ink-2);
  font: var(--si-font-label);
  cursor: pointer;
  transition: border-color var(--si-d2) var(--si-ease-out), background-color var(--si-d2) var(--si-ease-out), color var(--si-d2) var(--si-ease-out);
}
.capsule:hover { border-color: var(--si-hair-strong); color: var(--si-ink-1); }
.capsule.active {
  border-color: var(--si-brand-2);
  background: var(--si-blue-tint);
  color: var(--si-blue-ink);
  font-weight: 600;
}
.cap-num {
  min-width: 20px;
  padding: 0 6px;
  border-radius: var(--si-radius-badge);
  background: var(--si-sunken);
  color: var(--si-ink-2);
  font: var(--si-font-badge);
  line-height: 18px;
  text-align: center;
}
.capsule.active .cap-num { background: var(--si-surface-1); color: var(--si-blue-ink); }

.filter-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-bottom: 14px; }
.f-cat { width: 132px; }
.f-date { width: 248px; }
.f-q { flex: 1; min-width: 190px; max-width: 280px; }
.mt-12 { margin-top: 12px; }
.loading-box { padding: 32px; text-align: center; color: var(--si-ink-3); font: var(--si-font-body); }

.table-wrap { overflow-x: auto; border: 1px solid var(--si-hair); border-radius: var(--si-radius-card); background: var(--si-surface-1); }
.fb-table { width: 100%; border-collapse: collapse; font: var(--si-font-body); }
.fb-table th,
.fb-table td { padding: 12px 14px; text-align: left; border-bottom: 1px solid var(--si-hair-faint); vertical-align: middle; }
.fb-table tr:last-child td { border-bottom: none; }
.fb-table th { font: var(--si-font-meta); font-weight: 500; color: var(--si-ink-3); background: var(--si-card-2); white-space: nowrap; }
.fb-row { cursor: pointer; transition: background-color var(--si-d2) var(--si-ease-out); }
.fb-row:hover { background: var(--si-hover-bg); }
.col-type { width: 104px; white-space: nowrap; }
.col-title { max-width: 340px; }
.title-text { color: var(--si-ink-1); font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; vertical-align: middle; }
.img-tag {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  margin-left: 8px;
  padding: 1px 6px;
  border-radius: var(--si-radius-badge);
  background: var(--si-sunken);
  color: var(--si-ink-3);
  font: var(--si-font-badge);
  vertical-align: middle;
}
.col-user { width: 170px; }
.user-main { color: var(--si-ink-1); }
.user-sub { font: var(--si-font-meta); color: var(--si-ink-3); }
.col-src { width: 132px; white-space: nowrap; }
.col-status { width: 104px; white-space: nowrap; }
.col-time { width: 148px; color: var(--si-ink-2); white-space: nowrap; }
.num { font-variant-numeric: tabular-nums; }
.pager { display: flex; justify-content: flex-end; margin-top: 14px; }

.drawer-body { display: grid; gap: 18px; }
.drawer-badges { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.meta-text { font: var(--si-font-meta); color: var(--si-ink-3); margin-left: auto; }
.detail-block { display: grid; gap: 8px; padding-top: 14px; border-top: 1px solid var(--si-hair-faint); }
.detail-block h3 { margin: 0; font: var(--si-font-label); font-weight: 600; color: var(--si-ink-1); }
.kv { display: grid; grid-template-columns: 88px minmax(0, 1fr); gap: 6px 12px; margin: 0; font: var(--si-font-body); }
.kv dt { color: var(--si-ink-3); }
.kv dd { margin: 0; color: var(--si-ink-1); overflow-wrap: anywhere; }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 13px; }
.ua-text { font: var(--si-font-meta); color: var(--si-ink-2); }
.desc-text { margin: 0; font: var(--si-font-body); color: var(--si-ink-1); white-space: pre-wrap; overflow-wrap: anywhere; }
.img-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); gap: 10px; }
.fb-image {
  width: 100%;
  height: 96px;
  border-radius: 8px;
  border: 1px solid var(--si-hair);
  background: var(--si-sunken);
  overflow: hidden;
  cursor: zoom-in;
}
.form-block { gap: 12px; }
.field { display: grid; gap: 6px; font: var(--si-font-label); color: var(--si-ink-1); }
.handler-tip { margin: 0; font: var(--si-font-meta); color: var(--si-ink-3); }
</style>
