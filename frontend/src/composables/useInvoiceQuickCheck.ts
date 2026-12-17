import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { ApiError } from '@/api/http'
import { folderApi, type QuickCheckBatch, type QuickCheckItem } from '@/api/invoiceFolder'
import { quickStatus, visibleOrders } from '@/components/invoice/quickCheck'
import { useAuthStore } from '@/stores/auth'

const MIB = 1024 * 1024
const TTL = 30 * 60 * 1000
const types = new Map([
  ['image/png', 'png'], ['image/jpeg', 'jpg'], ['application/pdf', 'pdf'],
  ['application/ofd', 'ofd'], ['application/xml', 'xml'], ['text/xml', 'xml'],
  ['application/zip', 'zip'], ['application/x-7z-compressed', '7z'], ['application/vnd.rar', 'rar'],
])

interface Upload { file: File; extension: string; index: number }
interface Run {
  inputs: Upload[]
  owner: string
  retry: boolean
  id?: string
  controller: AbortController
  processed: number
  started: number
}

function issue(index: number, file: File, reason: string): QuickCheckItem {
  return {
    id: 'local-' + index, file_index: index, file_name: file.name, member_name: null, page: null,
    kind: 'issue', reimbursement: 'unknown', reason, number_hint: null, covered_from: null, covered_to: null,
  }
}

function prepare(files: File[]) {
  const inputs: Upload[] = [], rejected: QuickCheckItem[] = []
  files.forEach((file, index) => {
    const extension = file.name.match(/\.(pdf|ofd|xml|png|jpe?g|zip|rar|7z)$/i)?.[1]?.toLowerCase()
      ?? (!/\.[^.]+$/.test(file.name) ? types.get(file.type) : undefined)
    const archive = extension && ['zip', 'rar', '7z'].includes(extension)
    if (!extension) rejected.push(issue(index, file, 'unsupported_format'))
    else if (!file.size) rejected.push(issue(index, file, 'empty'))
    else if (file.size > (archive ? 32 : 20) * MIB) rejected.push(issue(index, file, archive ? 'archive_size' : 'file_size'))
    else inputs.push({ file, extension, index })
  })
  return { inputs, rejected }
}

// 一次轮询是全量快照，不能累加，也不能用文件名、页码或票号尾数猜测对应关系。
function project(run: Run, data: QuickCheckBatch, audit: boolean) {
  if (data.id !== run.id || data.file_count !== run.inputs.length || !Array.isArray(data.items) ||
    !Number.isInteger(data.processed_files) || data.processed_files < run.processed ||
    data.processed_files > run.inputs.length ||
    !['queued', 'running', 'completed', 'partial', 'failed'].includes(data.state)) throw new Error()
  const seen = new Set<string>()
  const next: QuickCheckItem[] = data.items.map(item => {
    const input = run.inputs[item.file_index]
    if (!input || !Number.isInteger(item.file_index) || !item.id || seen.has(item.id) ||
      !['invoice', 'issue'].includes(item.kind)) throw new Error()
    seen.add(item.id)
    return { ...item, orders: visibleOrders(item, audit), id: data.id + ':' + item.id, file_index: input.index, file_name: input.file.name }
  })
  // 服务端已处理却没有任何票或异常行时，显式标出，不能把漏行算作查无记录。
  const represented = new Set(next.map(item => item.file_index))
  for (const { index, file } of run.inputs.slice(0, data.processed_files)) {
    if (!represented.has(index)) next.push(issue(index, file, 'interrupted'))
  }
  return next
}

function failure(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 401 || error.status === 403) return '当前账号不能核验，请检查权限或重新登录。'
    if (error.status === 404) return '核验任务已失效，请重新选择文件。'
    if (error.status === 413 || error.status === 422) return '本批未被接收，请检查格式或减少文件后重试。'
    if (error.code === 'QUICK_BATCH_ACTIVE') return '已有一批正在核验，请稍后重试。'
    if (error.status === 429 || error.status === 503) return '当前核验繁忙，请稍后重试。'
  }
  return '未收到有效核验结果，请检查连接后重试。'
}

export function useInvoiceQuickCheck() {
  const auth = useAuthStore()
  const allowed = computed(() => auth.can('use.invoice_folder'))
  const audit = computed(() => auth.can('content.invoice_audit_view', 'content.invoice_audit'))
  const inputs = shallowRef<Upload[]>([])
  const rows = shallowRef<QuickCheckItem[]>([])
  const count = ref(0), processed = ref(0), seconds = ref(0)
  const error = ref(''), stage = ref('')
  const active = shallowRef<Run>()
  const busy = computed(() => !!active.value)
  const retrying = computed(() => active.value?.retry ? active.value.inputs[0]?.file.name : undefined)
  const paused = ref(false)
  const single = computed(() => count.value === 1 && rows.value.length === 1 &&
    !['zip', 'rar', '7z'].includes(inputs.value[0]?.extension ?? ''))
  let pollTimer: number | undefined, expiry: number | undefined, clock: number | undefined

  function retire(run: Run) {
    if (run.id && run.owner === auth.user?.id) {
      // 终态也及时释放服务器临时数据；断网时由服务端到期清理。
      void folderApi.clearQuickBatch(run.id).catch(() => {})
    }
  }
  function finish() {
    const run = active.value
    active.value = undefined
    window.clearTimeout(pollTimer)
    window.clearInterval(clock)
    paused.value = false
    if (run) {
      run.controller.abort()
      retire(run)
    }
  }
  function clear() {
    finish()
    window.clearTimeout(expiry)
    rows.value = []
    inputs.value = []
    count.value = processed.value = 0
    error.value = ''
  }
  function expireLater() {
    window.clearTimeout(expiry)
    expiry = window.setTimeout(() => {
      clear()
      error.value = '上一批已到期清除，请重新选择文件。'
    }, TTL)
  }
  watch([() => auth.user?.id, allowed, audit], clear, { flush: 'sync' })
  onMounted(() => window.addEventListener('pagehide', clear))
  onBeforeUnmount(() => {
    window.removeEventListener('pagehide', clear)
    clear()
  })

  function notFinished(run: Run, reason: string) {
    if (run.retry) return
    const missing = run.inputs.slice(run.processed).map(({ file, index }) => issue(index, file, reason))
    rows.value = [...rows.value, ...missing].sort((a, b) => a.file_index - b.file_index)
  }
  function cancel() {
    const run = active.value
    if (!run) return
    notFinished(run, 'canceled')
    error.value = run.retry ? '重试已取消，已保留原结果。' : '已取消核验，未完成的文件可分别重试。'
    finish()
  }
  function fail(run: Run, cause: unknown) {
    if (active.value !== run) return
    const status = cause instanceof ApiError ? cause.status : undefined
    if (status === 401 || status === 403 || (status === 404 && !run.retry)) clear()
    else if (run.id && (status === 0 || status === 429 || (status && status >= 500))) {
      // 仅重新查询已有任务，不自动重传。暂停时仍可取消或清空。
      paused.value = true
      stage.value = '查询暂停'
    } else {
      notFinished(run, 'interrupted')
      finish()
    }
    error.value = failure(cause) + (run.retry && count.value && !paused.value ? '已保留原结果。' : '')
  }
  function replaceGroup(run: Run, next: QuickCheckItem[], state: QuickCheckBatch['state']) {
    const index = run.inputs[0]!.index
    const old = rows.value.filter(item => item.file_index === index && item.kind === 'invoice')
    // id 只在同一任务内有效。整份原文件完整核验后才原子替换，避免失败、缺页或取消覆盖已知结果。
    if (state !== 'completed' || next.length < old.length || !next.length ||
      next.some(item => item.kind !== 'invoice' || quickStatus(item) === 'unknown')) {
      error.value = '该文件仍未完整核验，已保留原结果。'
      return
    }
    if (rows.value.some(item => item.id === 'local-' + index) && processed.value < count.value) processed.value++
    rows.value = [...rows.value.filter(item => item.file_index !== index), ...next]
      .sort((a, b) => a.file_index - b.file_index)
  }
  async function poll(run: Run) {
    try {
      const data = await folderApi.quickBatch(run.id!, run.controller.signal)
      if (active.value !== run) return
      const next = project(run, data, audit.value)
      const done = data.state !== 'running' && data.state !== 'queued'
      if (done && data.processed_files !== data.file_count) throw new Error()
      run.processed = data.processed_files
      if (!run.retry) {
        const local = rows.value.filter(item => !run.inputs.some(input => input.index === item.file_index))
        rows.value = [...local, ...next].sort((a, b) => a.file_index - b.file_index)
        processed.value = count.value - run.inputs.length + run.processed
      } else if (done) replaceGroup(run, next, data.state)
      if (done) {
        finish()
        if (!run.retry) expireLater()
        return
      }
      stage.value = data.state === 'queued' ? '等待核验' : '正在核验'
      pollTimer = window.setTimeout(() => void poll(run), seconds.value > 30 ? 2500 : 1000)
    } catch (e) { fail(run, e) }
  }
  function resume() {
    if (!paused.value || !active.value?.id) return
    paused.value = false
    error.value = ''
    stage.value = '查询进度'
    void poll(active.value)
  }
  async function send(files: Upload[], retry: boolean) {
    if (!files.length || !auth.user || !allowed.value || busy.value) return
    const run: Run = {
      inputs: files, owner: auth.user.id, controller: new AbortController(), retry, processed: 0, started: Date.now(),
    }
    active.value = run
    error.value = ''
    stage.value = '正在上传'
    seconds.value = 0
    clock = window.setInterval(() => { seconds.value = Math.floor((Date.now() - run.started) / 1000) }, 1000)
    try {
      const ticket = await folderApi.createQuickBatch(files, run.controller.signal)
      if (!ticket?.id || !/^[a-zA-Z0-9_-]+$/.test(ticket.id)) throw new Error()
      run.id = ticket.id
      if (active.value !== run) { retire(run); return }
      if (ticket.file_count !== files.length) throw new Error()
      stage.value = '等待核验'
      await poll(run)
    } catch (e) { fail(run, e) }
  }
  function start(files: File[]) {
    if (!files.length || busy.value || !allowed.value) return
    if (files.length > 50) { error.value = '本次未上传，每批最多 50 个文件，请分批选择。'; return }
    const batch = prepare(files)
    if (batch.inputs.reduce((n, input) => n + input.file.size, 0) > 100 * MIB) {
      error.value = '本次未上传，每批合计不能超过 100 MiB，请分批选择。'
      return
    }
    clear()
    count.value = files.length
    processed.value = batch.rejected.length
    rows.value = batch.rejected
    inputs.value = batch.inputs
    expireLater()
    void send(inputs.value, false)
  }
  function canRetry(item: QuickCheckItem) {
    return item.kind === 'issue' && inputs.value.some(input => input.index === item.file_index)
  }
  function retry(index: number) {
    const input = inputs.value.find(item => item.index === index)
    if (input) void send([input], true)
  }
  return { allowed, audit, busy, count, processed, seconds, stage, retrying, paused, rows, single, error,
    start, clear, retry, canRetry, cancel, resume }
}
