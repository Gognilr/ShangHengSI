<script setup lang="ts">
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { Lock, X } from '@lucide/vue'
import { bidApi, formatSize, type BidFile } from '@/api/bid'
import { ApiError } from '@/api/http'
import BidStatus from './BidStatus.vue'
import { fileReadState } from './materialState'

// 文件行：类型徽标 · 名称与大小页数 · 状态 · 移除；需要密码时就地输入，密码默认遮盖、本人可显示
const props = defineProps<{ projectId: string; files: BidFile[]; disabled: boolean; busy?: boolean; rowErrors?: Record<string, string> }>()
const emit = defineEmits<{ password: [fid: string, password: string]; remove: [fid: string] }>()
const passwords = reactive<Record<string, string>>({}), shown = reactive<Record<string, string>>({})
const current = ref(props.files.find(file => fileReadState(file).key === 'password')?.id ?? '')
const managing = ref(''), editing = ref(''), error = ref(''), formRoot = ref<HTMLElement>()
const groups = computed(() => [
  { key: 'action', name: '需处理', rows: props.files.filter(file => ['password', 'failed'].includes(fileReadState(file).key)) },
  { key: 'reading', name: '待解析或待核实', rows: props.files.filter(file => ['waiting', 'unknown'].includes(fileReadState(file).key)) },
  { key: 'done', name: '已解析', rows: props.files.filter(file => fileReadState(file).key === 'done') },
].filter(group => group.rows.length))
// 后端给出的警示文字仍完整呈现，不从非结构化文案猜页数。
const hasLowOcr = (file: BidFile) => file.warnings.some(w => /置信度低/.test(w))
const waitingOcr = (file: BidFile) => file.warnings.find(w => /正在后台识别|识别未完成|识别失败/.test(w))
const passwordOpen = (file: BidFile) => file.ext === 'pdf' && !file.original_deleted
  && current.value === file.id && (file.needs_password || editing.value === file.id)
function closePassword() {
  if (current.value) delete passwords[current.value]
  editing.value = ''
  current.value = ''
}
async function showPasswordEntry(file: BidFile, change = false) {
  if (!change && current.value === file.id) { closePassword(); return }
  closePassword()
  current.value = file.id
  if (change) editing.value = file.id
  if (managing.value) delete shown[managing.value]
  await nextTick()
  formRoot.value?.querySelector<HTMLInputElement>('.password input')?.focus()
}
let revealSeq = 0
function manage(id: string) {
  ++revealSeq
  if (managing.value) delete shown[managing.value]
  managing.value = managing.value === id ? '' : id
  error.value = ''
}
async function reveal(fid: string) {
  const seq = ++revealSeq
  if (fid in shown) { delete shown[fid]; return }
  try {
    const data = await bidApi.reveal(props.projectId, fid)
    if (seq === revealSeq && managing.value === fid && typeof data.password === 'string') shown[fid] = data.password
  } catch (e) { if (seq === revealSeq) error.value = e instanceof ApiError ? e.message : '密码读取失败' }
}
function submit(fid: string) {
  if (props.disabled || !passwords[fid]) return
  emit('password', fid, passwords[fid]!)
  delete passwords[fid]; editing.value = ''
}
watch(() => props.files, files => {
  if (current.value && !files.some(f => f.id === current.value && !f.original_deleted)) closePassword()
  if (managing.value && !files.some(f => f.id === managing.value && f.has_password)) manage(managing.value)
})
</script>

<template>
  <div ref="formRoot" class="bid-files">
    <section v-for="group in groups" :key="group.key" class="file-group" :class="group.key" :aria-label="group.name">
      <h4>{{ group.name }} <span>{{ group.rows.length }}</span></h4>
      <ul>
        <li v-for="file in group.rows" :key="file.id" class="file">
          <div class="line">
            <span class="badge">{{ file.ext.toUpperCase().slice(0, 4) }}</span>
            <div class="main">
              <span class="filename" :title="file.name">{{ file.name }}</span>
              <span class="sub num">
                {{ formatSize(file.size_bytes) }}<template v-if="file.page_count"> · {{ file.page_count }} 页</template>
                <template v-if="file.original_deleted"> · 原件已清理</template>
              </span>
            </div>
            <BidStatus class="state" :tone="fileReadState(file).tone" :label="fileReadState(file).label" />
            <el-button class="remove" text :disabled="disabled" :aria-label="`移除 ${file.name}`" title="移除" @click="emit('remove', file.id)"><X :size="16" :stroke-width="1.75" /></el-button>
          </div>
          <p v-if="(rowErrors?.[file.id] || file.error) && !passwordOpen(file)" class="detail error" role="alert">{{ rowErrors?.[file.id] || file.error }}</p>
          <div v-if="file.needs_password || file.has_password || file.warnings.length" class="file-extra">
            <div v-if="hasLowOcr(file) || waitingOcr(file)" class="warning-list" aria-label="识别警示">
              <span v-if="hasLowOcr(file)">存在 OCR 低置信度，请核对原件</span>
              <span v-if="waitingOcr(file)">{{ waitingOcr(file) }}</span>
            </div>
            <details v-if="file.warnings.length" class="warning-extra"><summary>识别详情（{{ file.warnings.length }} 条）</summary>
              <ul class="warning-list plain"><li v-for="warning in file.warnings" :key="warning">{{ warning }}</li></ul>
            </details>
            <button v-if="file.needs_password && !file.original_deleted" type="button" class="link" :aria-expanded="passwordOpen(file)" @click="showPasswordEntry(file)">
              <Lock :size="14" aria-hidden="true" />{{ passwordOpen(file) ? '收起密码输入' : '输入 PDF 密码' }}
            </button>
            <button v-else-if="file.has_password" type="button" class="link" :aria-expanded="managing === file.id" @click="manage(file.id)">
              <Lock :size="14" aria-hidden="true" />密码管理
            </button>
          </div>
          <div v-if="managing === file.id" class="detail manage">
            <span>PDF 打开密码 <code>{{ shown[file.id] ?? '••••••' }}</code></span>
            <button type="button" class="link" @click="reveal(file.id)">{{ file.id in shown ? '隐藏' : '显示' }}</button>
            <button type="button" class="link" :disabled="disabled" @click="showPasswordEntry(file, true)">更换</button>
          </div>
          <div v-if="passwordOpen(file)" class="detail password">
            <span class="ask" :class="{ wrong: rowErrors?.[file.id] }" :role="rowErrors?.[file.id] ? 'alert' : undefined">
              <Lock :size="14" :stroke-width="1.75" aria-hidden="true" />{{ rowErrors?.[file.id] || (editing === file.id ? '输入新的打开密码' : '此 PDF 需要打开密码') }}
            </span>
            <div class="password-fields">
              <el-input v-model="passwords[file.id]" type="password" show-password autocomplete="off" :aria-label="file.name + ' 打开密码'" placeholder="投标方提供的密码" :disabled="disabled" @keyup.enter="submit(file.id)" />
              <el-button :disabled="disabled || !passwords[file.id]" @click="submit(file.id)">验证并解析</el-button>
              <el-button v-if="editing === file.id" text @click="closePassword">取消</el-button>
            </div>
          </div>
        </li>
      </ul>
    </section>
    <p v-if="error" class="detail error" role="alert">{{ error }}</p>
  </div>
</template>

<style scoped>
.bid-files { display: grid; gap: 10px; min-width: 0; container-type: inline-size; }
.file-group { border: 1px solid var(--si-hair); border-radius: var(--si-radius-md); min-width: 0; }
.file-group h4 { margin: 0; padding: 7px 10px; border-radius: var(--si-radius-md) var(--si-radius-md) 0 0; background: var(--si-card-2); color: var(--si-ink-2); font: var(--si-font-label); }
.file-group.action h4 { background: var(--si-warn-soft); color: var(--si-warn-ink); }
.file-group h4 span { margin-inline-start: 4px; font: var(--si-font-meta); }
.file-group > ul { margin: 0; padding: 0 10px; list-style: none; }
.file { padding: 8px 0; border-top: 1px solid var(--si-hair-faint); min-width: 0; }
.file:first-child { border-top: 0; }
.line { display: grid; grid-template-columns: auto minmax(0, 1fr) max-content auto; align-items: start; gap: 7px; min-width: 0; }
.badge { box-sizing: border-box; min-width: 32px; height: 28px; padding: 0 4px; display: grid; place-items: center; border: 1px solid var(--si-hair); border-radius: var(--si-radius-tag); font: var(--si-font-code-sm); color: var(--si-ink-3); }
.main { min-width: 0; display: grid; gap: 2px; }
.filename { white-space: normal; overflow-wrap: anywhere; font: var(--si-font-body); color: var(--si-ink-1); }
.sub { font: var(--si-font-meta); color: var(--si-ink-3); }
.link { display: inline-flex; align-items: center; gap: 4px; padding: 0 2px; border: 0; background: none; color: var(--si-blue-ink); font: var(--si-font-meta); cursor: pointer; }
.link:hover { text-decoration: underline; }
.link:disabled { color: var(--si-ink-4); cursor: default; text-decoration: none; }
.state { align-self: start; min-width: 0; }
.remove { margin: 0; min-height: 24px; height: 24px; padding: 3px; color: var(--si-ink-4); }
.remove:hover { color: var(--si-ink-1); }
.detail, .file-extra { margin: 6px 0 0 39px; }
.file-extra { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: start; gap: 5px 8px; }
.warning-list { flex-basis: 100%; display: grid; gap: 2px; margin: 0; padding: 0; list-style: none; color: var(--si-warn-ink); font: var(--si-font-meta); overflow-wrap: anywhere; }
.warning-list.plain { margin-top: 5px; color: var(--si-ink-3); }
.warning-extra summary { cursor: pointer; color: var(--si-blue-ink); font: var(--si-font-meta); }
.manage, .password { padding: 6px 8px; border-radius: var(--si-radius-control); background: var(--si-surface-2); }
.manage { display: flex; align-items: center; flex-wrap: wrap; gap: 7px; font: var(--si-font-meta); }
.manage code { font: var(--si-font-code-sm); overflow-wrap: anywhere; }
.password { display: grid; gap: 5px; background: var(--si-warn-soft); }
.password-fields { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.password-fields .el-input { flex: 1 1 135px; min-width: 0; }
.password-fields .el-button { margin: 0; }
.ask { display: inline-flex; align-items: center; gap: 6px; font: var(--si-font-meta); color: var(--si-warn-ink); }
.error, .ask.wrong { color: var(--si-danger-ink); font: var(--si-font-meta); }
@container (max-width: 325px) { .detail, .file-extra { margin-inline-start: 0; } }
</style>
