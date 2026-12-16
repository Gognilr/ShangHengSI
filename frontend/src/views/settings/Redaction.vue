<script setup lang="ts">
import SiNotice from '@/components/ui/SiNotice.vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { onMounted, ref } from 'vue'
import { adminRedactionApi, type TermRow } from '@/api/admin'
import { ApiError } from '@/api/http'
import { redactionCategoryLabel } from '@/utils/labels'
import { formatDateTime } from '@/utils/time'
import { Search } from '@lucide/vue'
import EmptyState from '@/components/EmptyState.vue'
import RowMore from '@/components/RowMore.vue'
import TableSkeleton from '@/components/TableSkeleton.vue'
import KeepTerms from '@/components/settings/KeepTerms.vue'
import RedactionStats from '@/components/settings/RedactionStats.vue'
import SettingSection from '@/components/SettingSection.vue'
import RatioSetting from '@/components/settings/RatioSetting.vue'
import { useTableMaxHeight } from '@/utils/tableHeight'
import { useAuthStore } from '@/stores/auth'

// 各分区按权限点显示（V31-U5F-07）
const auth = useAuthStore()

const errText = (e: unknown, fallback: string) => (e instanceof ApiError ? e.message : fallback)

// ---- ① 数量脱敏 ----
const maskQuantity = ref(false), dateShift = ref(true)
const maskLoading = ref(false)
const tableMax = useTableMaxHeight(360)
const loadedOnce = ref({ custom: false, learned: false, our: false })
const maskError = ref('')

async function loadMask() {
  maskLoading.value = true
  maskError.value = ''
  try {
    const setting = await adminRedactionApi.getSetting(); maskQuantity.value = setting.mask_quantity; dateShift.value = setting.date_shift
  } catch (e) {
    maskError.value = `加载失败：${errText(e, '请刷新页面')}`
  } finally {
    maskLoading.value = false
  }
}

async function toggleMask(value: string | number | boolean) {
  const target = value === true
  maskLoading.value = true
  try {
    maskQuantity.value = (await adminRedactionApi.saveSetting(target)).mask_quantity
    ElMessage.success('已保存')
  } catch (e) {
    ElMessage.error(errText(e, '保存失败，请稍后重试'))
    await loadMask()
  } finally {
    maskLoading.value = false
  }
}

async function toggleExtra(key: 'date_shift', value: string | number | boolean) {
  maskLoading.value = true
  try { const result = await adminRedactionApi.saveSetting(maskQuantity.value, { [key]: value === true }); dateShift.value = result.date_shift; ElMessage.success('已保存') }
  catch (e) { ElMessage.error(errText(e, '保存失败，请稍后重试')); await loadMask() }
  finally { maskLoading.value = false }
}
// ---- ② 自定义敏感词 ----
const custom = ref<TermRow[]>([])
const customLoading = ref(false)
const customError = ref(''), customQuery = ref('')
const newTerm = ref('')
const adding = ref(false)

async function loadCustom() {
  customLoading.value = true
  customError.value = ''
  const query = customQuery.value.trim()
  if (query && !/^#[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(query)) {
    custom.value = []
    customError.value = '请粘贴拦截提示中的完整 #规则编号'
    customLoading.value = false
    return
  }
  try {
    custom.value = (await adminRedactionApi.terms('custom', query, 1)).items
  } catch (e) {
    customError.value = `加载失败：${errText(e, '请刷新页面')}`
  } finally {
    customLoading.value = false
    loadedOnce.value.custom = true
  }
}

async function addTerm() {
  const term = newTerm.value.trim()
  if (term.length < 2 || term.length > 100) {
    ElMessage.error('敏感词须为 2–100 个字符')
    return
  }
  adding.value = true
  try {
    await adminRedactionApi.addTerm(term)
    newTerm.value = ''
    ElMessage.success('已添加，之后新解析的文件会替换该敏感词')
    await loadCustom()
  } catch (e) {
    ElMessage.error(errText(e, '添加失败，请稍后重试'))
  } finally {
    adding.value = false
  }
}

async function toggleTerm(row: TermRow, value: string | number | boolean) {
  try {
    await adminRedactionApi.setTermEnabled(row.id, value === true)
    ElMessage.success(value === true ? '已启用' : '已停用')
  } catch (e) {
    ElMessage.error(errText(e, '保存失败，请稍后重试'))
  }
  await loadCustom()
}

async function removeTerm(row: TermRow, reload: () => Promise<void>) {
  try {
    await ElMessageBox.confirm(
      `将删除「${row.term}」。已有任务的遮罩不会撤销。后续发送前复检不再引用本条公司规则，删除后无法恢复。`,
      '删除词条',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await adminRedactionApi.removeTerm(row.id)
    ElMessage.success('已删除')
  } catch (e) {
    ElMessage.error(errText(e, '删除失败，请稍后重试'))
  }
  await reload()
  if (row.is_our_party) await loadOurParties()
}

// ---- ③ 已记住的名称 ----
const learned = ref<TermRow[]>([])
const learnedTotal = ref(0)
const learnedPage = ref(1)
const learnedSize = ref(20)
const learnedQuery = ref('')
const learnedLoading = ref(false)
const learnedError = ref('')

async function loadLearned() {
  learnedLoading.value = true
  learnedError.value = ''
  try {
    const res = await adminRedactionApi.terms('learned', learnedQuery.value.trim(), learnedPage.value)
    learned.value = res.items
    learnedTotal.value = res.total
    learnedSize.value = res.page_size
    // 删除后当前页已超出范围时回到最后一页
    if (!res.items.length && res.total > 0 && learnedPage.value > 1) {
      learnedPage.value = Math.ceil(res.total / res.page_size)
      await loadLearned()
    }
  } catch (e) {
    learnedError.value = `加载失败：${errText(e, '请刷新页面')}`
  } finally {
    learnedLoading.value = false
    loadedOnce.value.learned = true
  }
}

function searchLearned() {
  learnedPage.value = 1
  void loadLearned()
}

// ---- ④ 我方主体 ----
const ourParties = ref<TermRow[]>([])
const ourLoading = ref(false)
const ourAdding = ref(false)
const ourError = ref('')
const ourName = ref('')
const ourRemoving = ref('')
async function loadOurParties() {
  ourLoading.value = true
  ourError.value = ''
  try { ourParties.value = (await adminRedactionApi.ourParties()).items }
  catch (e) { ourError.value = errText(e, '我方主体加载失败，请刷新页面') }
  finally { ourLoading.value = false; loadedOnce.value.our = true }
}
async function addOurParty() {
  if (ourAdding.value) return
  const name = ourName.value.trim()
  if (Array.from(name).length < 2 || Array.from(name).length > 100) {
    ourError.value = '我方主体名称须为 2–100 个字符'
    return
  }
  ourAdding.value = true
  ourError.value = ''
  try {
    await adminRedactionApi.addOurParty(name)
    ourName.value = ''
    await Promise.all([loadOurParties(), loadLearned()])
    ElMessage.success('已添加我方主体')
  } catch (e) { ourError.value = errText(e, '添加失败，请重试') }
  finally { ourAdding.value = false }
}
async function removeOurParty(row: TermRow) {
  if (ourRemoving.value) return
  try {
    await ElMessageBox.confirm(`将取消「${row.term}」的公司我方预置，已记住名称和本人选择保留。已解析任务不受影响。`,
      '删除我方主体', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' })
  } catch { return }
  ourRemoving.value = row.id
  ourError.value = ''
  try {
    await adminRedactionApi.removeOurParty(row.id)
    await Promise.all([loadOurParties(), loadLearned()])
    ElMessage.success('已删除我方主体')
  } catch (e) { ourError.value = errText(e, '删除失败，请重试') }
  finally { ourRemoving.value = '' }
}

// ---- 七类胶囊墙（二版 6.27）：单位卡 = 我方主体，其他卡 = 自定义敏感词，其余类别靠规则识别 ----
const KINDS = [
  { key: 'org', name: '单位' }, { key: 'person', name: '人名' }, { key: 'contact', name: '联系方式' }, { key: 'id', name: '证件' },
  { key: 'addr', name: '地址' }, { key: 'amount', name: '金额' }, { key: 'other', name: '其他' },
] as const
const kindWords = (key: string): TermRow[] => key === 'org' ? ourParties.value : key === 'other' ? custom.value : []
const addKey = ref<string | null>(null), draftWord = ref(''), addingBusy = ref(false)
function startAdd(key: string) { addKey.value = key; draftWord.value = '' }
async function commitAdd(key: string) {
  addingBusy.value = true
  try {
    if (key === 'org') { ourName.value = draftWord.value; await addOurParty(); if (!ourError.value) addKey.value = null }
    else { newTerm.value = draftWord.value; await addTerm(); if (!newTerm.value) addKey.value = null }
  } finally { addingBusy.value = false }
}

onMounted(() => {
  if (auth.can('redaction.words')) { void loadMask(); void loadCustom() }
  if (auth.can('redaction.names')) void loadLearned()
  if (auth.can('redaction.parties')) void loadOurParties()
})
</script>

<template>
  <div class="settings-page">
    <div class="panel setting-panel">
      <SettingSection v-if="auth.can('redaction.words')" title="识别与替换" description="设置只影响之后解析与重新计算的任务。">
        <SiNotice v-if="maskError" type="error" :closable="false" :title="maskError" />
        <div class="switch-row"><div><h3>数量脱敏</h3><p class="hint">开启后数量也会替换为代号，只影响之后解析的文件。</p></div><el-switch :model-value="maskQuantity" :loading="maskLoading" aria-label="数量脱敏" @change="toggleMask" /></div><div class="switch-row"><div><h3>日期整体平移</h3><p class="hint">发给模型的日期整体平移同一天数，回来后在本机换回；只影响之后重新计算的任务</p></div><el-switch :model-value="dateShift" :loading="maskLoading" aria-label="日期整体平移" @change="toggleExtra('date_shift', $event)" /></div>
      </SettingSection>
      <SettingSection v-if="auth.can('redaction.words')" title="发送本地财务比率" description="可选择把本机计算的比率用于模型分析，默认关闭。"><RatioSetting /></SettingSection>
      <SettingSection v-if="auth.can('redaction.words', 'redaction.parties')" title="七类名称" description="颜色与确认页一致。单位卡放我方主体（对所有人有效），其他卡放自定义敏感词；公司词条用于新解析和每次发送前复检，不覆盖任务自身的保护。">
        <SiNotice v-if="ourError || customError" type="error" :closable="false" :title="ourError || customError" class="gap" />
        <div v-if="auth.can('redaction.words')" class="filters">
          <el-input v-model="customQuery" clearable placeholder="粘贴自定义敏感词的 #规则编号" aria-label="按编号核对自定义词" class="learned-query" @keyup.enter="loadCustom" @clear="loadCustom" />
          <el-button @click="loadCustom">搜索</el-button>
        </div>
        <div class="kwall">
          <div v-for="k in KINDS" :key="k.key" class="kcard" :class="`k-${k.key}`">
            <div class="kh"><i class="kdot" /><b>{{ k.name }}</b><span class="num">{{ kindWords(k.key).length ? `${kindWords(k.key).length} 个词` : '自动识别' }}</span></div>
            <div class="kw">
              <span v-for="w in kindWords(k.key)" :key="w.id" class="chip" :class="{ off: !w.enabled }">
                <button v-if="k.key === 'other'" type="button" class="cw" :aria-pressed="w.enabled" :title="w.enabled ? '点击停用' : '点击启用'" @click="toggleTerm(w, !w.enabled)">{{ w.term }}</button><template v-else>{{ w.term }}</template>
                <button type="button" class="x" :aria-label="`删除 ${w.term}`" @click="k.key === 'other' ? removeTerm(w, loadCustom) : removeOurParty(w)">×</button>
              </span>
              <template v-if="k.key === 'org' || k.key === 'other'">
                <form v-if="addKey === k.key" class="addf" @submit.prevent="commitAdd(k.key)">
                  <input v-model="draftWord" class="addi" maxlength="100" :placeholder="k.key === 'org' ? '我方完整公司名称' : '2–100 个字符'" :aria-label="`添加${k.name}`" @keyup.esc="addKey = null">
                  <button type="submit" class="addb" :disabled="ourAdding || addingBusy">添加</button>
                </form>
                <button v-else-if="k.key === 'other' ? auth.can('redaction.words') : auth.can('redaction.parties')" type="button" class="chip add" @click="startAdd(k.key)">+ 添加</button>
              </template>
              <span v-if="!kindWords(k.key).length && k.key !== 'org' && k.key !== 'other'" class="none">{{ k.key === 'person' ? '手动遮住的人名仅限本任务' : '按规则自动识别，无需词表' }}</span>
            </div>
          </div>
        </div>
      </SettingSection>
      <SettingSection v-if="auth.can('redaction.names')" title="已记住的名称" description="公司共用的名称记录。手动遮住仅保护本任务；历史词条不会自动清除。" stacked>
        <div class="filters">
        <el-input v-model="learnedQuery" clearable placeholder="搜索名称或 #规则编号" aria-label="搜索已记住的名称" class="learned-query" @keyup.enter="searchLearned" @clear="searchLearned"><template #prefix><Search :size="16" :stroke-width="1.75" /></template></el-input>
        <el-button @click="searchLearned">搜索</el-button>
      </div>
      <SiNotice v-if="learnedError" type="error" :closable="false" :title="learnedError" />
      <TableSkeleton v-if="!loadedOnce.learned" :columns="['1fr', '80px', '90px', '120px', '170px', '90px', '70px']" />
      <el-table v-else v-loading="learnedLoading" :data="learned" size="small" :max-height="tableMax">
        <template #empty><EmptyState compact title="没有已记住的名称" description="没有符合当前条件的公司名称记录。" /></template>
        <el-table-column prop="term" label="名称" min-width="180" show-overflow-tooltip /><el-table-column label="主写法" min-width="160" show-overflow-tooltip><template #default="{row}">{{ row.alias_of || '—' }}</template></el-table-column>
        <el-table-column label="类别" width="80">
          <template #default="{ row }">{{ redactionCategoryLabel(row.category) }}</template>
        </el-table-column>
        <el-table-column label="公司预置" width="90">
          <template #default="{ row }">{{ row.is_our_party ? '是' : '否' }}</template>
        </el-table-column>
        <el-table-column label="记录人" width="120">
          <template #default="{ row }">{{ row.created_by_name ?? '—' }}</template>
        </el-table-column>
        <el-table-column label="记录时间" width="160" class-name="num">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column prop="hit_count" label="命中次数" width="90" class-name="num" />
        <el-table-column label="操作" width="70" fixed="right">
          <template #default="{ row }">
            <RowMore><el-dropdown-item class="danger-item" @click="removeTerm(row, loadLearned)">删除</el-dropdown-item></RowMore>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination
        v-if="learnedTotal > learnedSize"
        v-model:current-page="learnedPage"
        class="pager"
        :page-size="learnedSize"
        :total="learnedTotal"
        layout="total, prev, pager, next"
        @current-change="loadLearned"
      />
      </SettingSection>
<SettingSection v-if="auth.can('content.terms')" title="术语记忆" description="用户在确认页保留原文的词；带企业后缀、人名结构、已记住的敏感名称永不进入。" stacked><KeepTerms /></SettingSection>
<SettingSection v-if="auth.can('redaction.names', 'redaction.words', 'redaction.parties')" title="脱敏操作统计" description="汇总确认任务的操作与无法判断情况。" stacked><RedactionStats /></SettingSection>
</div></div></template>

<style scoped>
.switch-row { display: flex; align-items: center; justify-content: space-between; gap: 20px; margin-bottom: 20px; }
.switch-row h3 { font: var(--si-font-h3); margin: 0 0 4px; }
.switch-row .hint { margin: 0; }
h3 {
  margin: 0 0 16px;
  font: var(--si-font-h2);
}
.row {
  display: flex;
  gap: 12px;
  align-items: center;
}
.tip {
  margin: 0 0 16px;
}
.pager {
  margin-top: 12px;
  justify-content: flex-end;
}
.quantity-row, .section-heading { display: flex; justify-content: space-between; align-items: center; gap: 20px; }
.section-heading { margin-bottom: 16px; }
.section-heading h3, .section-heading .filters { margin: 0; }
.term-input { width: 360px; }
.learned-query { width: 240px; }
.filters { flex-wrap: wrap; }
.kwall { display: grid; grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); gap: 12px; }
.kcard { padding: 14px 14px 12px; border: 1px solid var(--si-hair); border-radius: var(--si-radius-card); background: var(--si-surface-1); box-shadow: inset 0 3px 0 var(--kc), var(--si-shadow-1); }
.k-org { --kc: var(--si-k-org); --kb: var(--si-k-org-bg); --ki: var(--si-k-org-ink); } .k-person { --kc: var(--si-k-person); --kb: var(--si-k-person-bg); --ki: var(--si-k-person-ink); }
.k-contact { --kc: var(--si-k-contact); --kb: var(--si-k-contact-bg); --ki: var(--si-k-contact-ink); } .k-id { --kc: var(--si-k-id); --kb: var(--si-k-id-bg); --ki: var(--si-k-id-ink); }
.k-addr { --kc: var(--si-k-addr); --kb: var(--si-k-addr-bg); --ki: var(--si-k-addr-ink); } .k-amount { --kc: var(--si-k-amount); --kb: var(--si-k-amount-bg); --ki: var(--si-k-amount-ink); }
.k-other { --kc: var(--si-k-other); --kb: var(--si-k-other-bg); --ki: var(--si-k-other-ink); }
.kh { display: flex; align-items: center; gap: 8px; }
.kdot { width: 8px; height: 8px; border-radius: 50%; background: var(--kc); }
.kh b { color: var(--si-ink-1); font: var(--si-font-label); font-weight: 600; }
.kh .num { margin-left: auto; color: var(--si-ink-3); font-size: 12px; }
.kw { display: flex; flex-wrap: wrap; align-items: center; gap: 5px; margin-top: 10px; }
.chip { display: inline-flex; align-items: center; gap: 2px; height: 24px; padding: 0 4px 0 8px; border: 0; border-radius: 6px; background: var(--kb); color: var(--ki); font: var(--si-font-meta); }
.chip.off { opacity: .5; text-decoration: line-through; }
.chip .cw, .chip .x { padding: 0; border: 0; background: transparent; color: inherit; font: inherit; cursor: pointer; }
.chip .x { width: 18px; height: 18px; border-radius: 4px; line-height: 1; }
.chip .x:hover { background: color-mix(in srgb, var(--ki) 18%, transparent); }
.chip.add { padding: 0 8px; background: transparent; border: 1px dashed var(--si-hair-strong); color: var(--si-ink-3); cursor: pointer; }
.addf { display: inline-flex; gap: 4px; }
.addi { width: 150px; height: 24px; padding: 0 8px; border: 1px solid var(--si-hair-strong); border-radius: 6px; background: var(--si-surface-1); color: var(--si-ink-1); font: var(--si-font-meta); }
.addb { height: 24px; padding: 0 8px; border: 0; border-radius: 6px; background: var(--si-brand-2); color: var(--si-white); font: var(--si-font-meta); cursor: pointer; }
.none { color: var(--si-ink-3); font: var(--si-font-caption); }
</style>
