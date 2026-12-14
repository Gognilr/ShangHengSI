<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { FileSearch } from '@lucide/vue'
import { ApiError } from '@/api/http'
import { folderApi, type QuickCheckResult } from '@/api/invoiceFolder'
import SiNotice from '@/components/ui/SiNotice.vue'
import { useAuthStore } from '@/stores/auth'

defineProps<{ scope: import('@/api/invoiceSync').FolderCoverage | null }>()
const auth = useAuthStore()
const open = ref(false)
const input = ref<HTMLInputElement>()
const busy = ref(false)
const error = ref('')
const result = ref<QuickCheckResult | null>(null)
let active: AbortController | undefined

const labels = {
  paid: '已报销 · OA 已登记支付',
  closed: '已有报销申请，支付待确认',
  not_found: '已同步范围内未查到',
  unknown: '待核验',
}
const guidance: Record<string, string> = {
  disabled: '尚未开启 OA 同步，请联系管理员确认。',
  coverage: 'OA 历史同步记录不完整，请让管理员核对同步状态。',
  outside: '开票日不在已同步范围，请另查对应时段的 OA 记录。',
  no_date: '未读到有效开票日期，请换用原始电子发票。',
  parse: '未能完整识别单张发票，请换用清晰的单票原件。',
  multiple: '文件中有多张发票，请拆分后逐张核验。',
}
function clear() {
  active?.abort()
  active = undefined
  busy.value = false
  error.value = ''
  result.value = null
  if (input.value) input.value.value = ''
}
watch(() => auth.user?.id, () => { open.value = false; clear() })
onBeforeUnmount(clear)

async function check(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0]
  clear()
  if (!file || !open.value || !auth.can('use.invoice_folder')) return
  const extension = file.name.match(/\.(pdf|ofd|xml|png|jpe?g)$/i)?.[1]?.toLowerCase()
  if (!extension || !file.size || file.size > 20 * 1024 * 1024) {
    error.value = '请选择一份非空的 PDF、XML、OFD、JPG 或 PNG 文件，大小不超过 20 MB。'
    return
  }
  const controller = new AbortController()
  active = controller
  busy.value = true
  try {
    const data = await folderApi.quickCheck(file, extension, controller.signal)
    if (active !== controller) return
    if (!data || !Object.prototype.hasOwnProperty.call(labels, data.reimbursement)) {
      error.value = '未收到有效核验结果，请稍后重试。'
    } else result.value = data
  } catch (e) {
    if (active !== controller) return
    if (e instanceof ApiError && e.status === 429) error.value = '当前核验繁忙或操作过于频繁，请稍后重试。'
    else if (e instanceof ApiError && e.status === 403) error.value = '当前账号不能核验，请检查权限或重新登录。'
    else error.value = '核验未完成，请检查连接后重新选择发票。'
  } finally {
    if (active === controller) { active = undefined; busy.value = false }
  }
}
</script>

<template>
  <el-button type="primary" @click="open = true"><FileSearch :size="16" aria-hidden="true" /><span>核验一张发票</span></el-button>
  <el-dialog v-model="open" title="单票核验" width="min(460px, 92vw)" append-to-body destroy-on-close @close="clear">
    <div class="quick-check">
      <p>上传至公司服务器，只查已同步的 OA 记录。不加入发票清单，不发起报销。</p>
      <input ref="input" type="file" hidden accept=".pdf,.xml,.ofd,.jpg,.jpeg,.png" aria-label="发票文件" @change="check" />
      <SiNotice v-if="busy" title="正在识别并核对，尚无结论" description="图片和扫描件可能需要等待识别，请稍候。" />
      <SiNotice v-else-if="error" type="error" title="未完成核验" :description="error" />
      <template v-else-if="result">
        <SiNotice :type="result.reimbursement === 'paid' || result.reimbursement === 'unknown' ? 'warning' : 'info'"
          :title="labels[result.reimbursement]">
          <span v-if="result.reimbursement === 'paid'">请勿重复提交报销申请。支付登记不代表银行到账。</span>
          <span v-else-if="result.reimbursement === 'closed'">已有报销申请，请向经办人核实付款状态。</span>
          <span v-else-if="result.reimbursement === 'not_found'">未匹配已结束的报销单。不代表尚未报销，提交前请核对最新记录。</span>
          <span v-else>{{ guidance[result.reason ?? ''] ?? '请另行核对原件和 OA 记录。' }}</span>
        </SiNotice>
        <p v-if="result.number_hint" class="meta">票号 {{ result.number_hint }}
          <span v-if="result.covered_from && result.covered_to">共同覆盖 {{ result.covered_from }} 至 {{ result.covered_to }}</span>
          <span v-else-if="result.reason !== 'disabled'">共同覆盖不完整</span>
        </p>
      </template>
      <template v-else>
        <SiNotice v-if="scope && !scope.live_allowed" type="warning" title="OA 同步未开放" description="目前无法判断是否报销，请先联系管理员。" />
        <p class="meta">支持 PDF、XML、OFD、JPG、PNG，单张不超过 20 MB。</p>
      </template>
    </div>
    <template #footer>
      <el-button @click="open = false">{{ result ? '完成' : '关闭' }}</el-button>
      <el-button type="primary" :loading="busy" @click="input?.click()">{{ result ? '再核验一张' : '选择发票' }}</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.quick-check { display: grid; gap: 16px; }
.quick-check p { margin: 0; font: var(--si-font-body); color: var(--si-ink-2); }
.quick-check .meta { display: flex; flex-wrap: wrap; gap: 4px 12px; font: var(--si-font-meta); color: var(--si-ink-3); }
</style>
