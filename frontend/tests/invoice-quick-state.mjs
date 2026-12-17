import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'
import * as vue from 'vue'

// 真实状态机、权限计算和投影，替换网络与时钟。所有样本均为虚构数据。
function compile(name, imports, globals = {}) {
  const source = readFileSync(new URL('../src/' + name + '.ts', import.meta.url), 'utf8')
  const exports = {}
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  })
  runInNewContext(outputText, { exports, require:key => imports[key], ...globals })
  return exports
}
const projection = compile('components/invoice/quickCheck', {
  '@/utils/labels': compile('utils/labels', {}), '@/utils/time': compile('utils/time', {}),
})
const tick = () => new Promise(resolve => setImmediate(resolve))
const file = name => new File(['mock'], name)
const bill = { id:'1', file_index:0, kind:'invoice', reimbursement:'paid', number_hint:'••••0012' }
const issue = { id:'2', file_index:0, kind:'issue', reimbursement:'unknown', reason:'parse' }
class ApiError extends Error { constructor(status) { super(); this.status = status } }
function fixture() {
  const auth = vue.reactive({ user:{ id:'A' }, audit:true, can:key => key === 'use.invoice_folder' || auth.audit })
  const posts = [], deletes = [], pending = []
  const folderApi = {
    async createQuickBatch(files) {
      posts.push(files)
      return { id:'job' + posts.length, file_count:files.length }
    },
    quickBatch(id, signal) {
      return new Promise((resolve, reject) => {
        const n = posts.at(-1).length
        pending.push({ signal, reject, finish:(items, state = 'completed', processed_files = n) =>
          resolve({ id, file_count:n, items, state, processed_files }) })
      })
    },
    async clearQuickBatch(id) { deletes.push(id) },
  }
  const { useInvoiceQuickCheck } = compile('composables/useInvoiceQuickCheck', {
    vue:{ ...vue, onMounted() {}, onBeforeUnmount() {} },
    '@/api/http':{ ApiError }, '@/api/invoiceFolder':{ folderApi },
    '@/components/invoice/quickCheck':projection, '@/stores/auth':{ useAuthStore:() => auth },
  }, { AbortController, window:{ setTimeout() {}, clearTimeout() {}, setInterval() {}, clearInterval() {} } })
  return { state:useInvoiceQuickCheck(), auth, posts, deletes, pending }
}

test('只信当次覆盖，掩码用户无完整单号、公司、申报日期或付款日期', () => {
  const data = { ...bill, reimbursement:'not_found', issued_on:'2026-12-11', covered_from:'2026-01-01', covered_to:'2026-12-12' }
  assert.equal(projection.quickStatus(data), 'not_found')
  for (const v of [{issued_on:'2026-12-13'}, {covered_to:null}, {reason:'future'}, {issued_on:null}]) {
    assert.equal(projection.quickStatus({...data,...v}), 'unknown')
  }
  assert.equal(projection.quickStatus({...issue,reason:'multiple'}), 'unknown')
  const order = { order_number:'BX-SAMPLE-9876', order_number_masked:false, company:'示例公司', paid_date:'2026-12-10' }
  assert.equal(projection.visibleOrders({...bill,orders:[order]}, true)[0].order_number, order.order_number)
  for (const masked of [true, false]) {
    const redacted = projection.visibleOrders({...bill,orders:[{...order,order_number_masked:masked}]}, false)
    assert.doesNotMatch(JSON.stringify(redacted), /SAMPLE|示例公司|2026-12/)
  }
})

test('压缩包部分失败：同名、同页、同尾号绝不合票，整组重试未成功时保留旧值', async () => {
  const { state, posts, pending } = fixture()
  const a = file('同名.zip'), b = file('同名.zip')
  state.start([a, file('无效.txt'), b])
  await tick()
  assert.equal(posts[0].length, 2)
  pending.shift().finish([bill, {...bill,id:'2',file_index:1}, {...issue,id:'3',file_index:1}], 'partial')
  await tick()
  const first = state.rows.value
  assert.equal(first.length, 4)
  assert.equal(first[1].reason, 'unsupported_format')
  assert.equal(first[3].file_index, 2)
  state.retry(2)
  await tick()
  assert.equal(posts[1].length, 1)
  assert.equal(posts[1][0].file, b)
  pending.shift().finish([issue], 'failed')
  await tick()
  assert.equal(state.rows.value, first)
  state.retry(2)
  await tick()
  pending.shift().finish([bill, {...bill,id:'2'}])
  await tick()
  assert.equal(state.rows.value.length, 4)
  assert.equal(state.rows.value[0], first[0])
  assert.equal(state.rows.value[3].file_index, 2)
  assert.equal(new Set(state.rows.value.map(r => r.id)).size, 4)
})

test('中断后只查原任务；清空、换账号与收回审计都阻止迟到结果', async () => {
  const { state, auth, pending, posts, deletes } = fixture()
  state.start([file('a.pdf')])
  await tick()
  pending.shift().reject(new ApiError(503))
  await tick()
  assert.ok(state.paused.value)
  state.resume()
  await tick()
  assert.equal(posts.length, 1)
  state.clear()
  assert.deepEqual(deletes, ['job1'])
  for (const reset of [() => { auth.user.id = 'B' }, () => { auth.audit = false }]) {
    state.start([file('b.pdf')])
    await tick()
    reset()
  }
  assert.ok(pending.every(job => job.signal.aborted))
  pending.forEach(job => job.finish([bill]))
  await tick()
  assert.equal(state.rows.value.length, 0)
  assert.equal(state.busy.value, false)
})
