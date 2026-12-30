import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import { cancelJob } from '../src/api/toolbox'
import { useToolboxState } from '../src/composables/useToolboxState'
import WorkView from '../src/views/WorkView.vue'

const tb = useToolboxState()
const job = (status: string, cleanup_confirmed?: boolean) =>
  Response.json({ job_id: 'one', job_token: 'test', operation: 'word_pdf', status, cleanup_confirmed })
const missing = () => new Response(null, { status: 404 })
function deferredUpload() {
  let resolve!: (response: Response) => void
  let reject!: (error: Error) => void
  const promise = new Promise<Response>((ok, fail) => { resolve = ok; reject = fail })
  return { promise, resolve, reject }
}

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
  tb.setUnfinishedJob(false)
  tb.goHome(true)
})

it('仅同一任务的已确认终态允许离开，HTTP 200 本身不足以放行', async () => {
  vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(job('cancelled'))
    .mockResolvedValueOnce(job('processing', true))
    .mockResolvedValueOnce(job('cleaned', true))
  expect((await cancelJob('one', 'test')).cleanupConfirmed).toBe(false)
  expect((await cancelJob('one', 'test')).cleanupConfirmed).toBe(false)
  expect((await cancelJob('other', 'test')).cleanupConfirmed).toBe(false)
})

async function submit(input: Promise<Response>) {
  const api = vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(Response.json({
      service: { pdf_available: true }, engines: { office: { available: true } },
      operations: [{ code: 'word_pdf', available: true }],
    }))
    .mockResolvedValueOnce(job('upload_ready', false))
    .mockImplementationOnce(() => input)
  await tb.loadCapabilities(true)
  tb.openDocumentTool('word', 'home', [new File(['PK'], 'a.docx')])
  const wrapper = mount(WorkView)
  const click = async (label: string) => {
    await wrapper.findAll('button').find(b => b.text() === label)!.trigger('click')
    await flushPromises()
  }
  await flushPromises()
  await click('开始内网处理')
  return { api, wrapper, click }
}

it('上传断网后核实、离开和清空沿用原凭据，404 与清理未完成都不能放行', async () => {
  const input = deferredUpload()
  const { api, wrapper, click } = await submit(input.promise)
  try {
    input.reject(new TypeError('offline'))
    await flushPromises()
    expect(tb.hasUnfinishedJob.value).toBe(true)
    expect(wrapper.text()).not.toContain('返回文件列表')
    api.mockResolvedValueOnce(missing()).mockResolvedValueOnce(missing())
      .mockResolvedValueOnce(job('failed', false)).mockResolvedValueOnce(job('upload_ready', false))
      .mockResolvedValueOnce(job('cancelled', true))
    await click('核实状态')
    tb.clearSelectedFiles()
    expect(await tb.confirmLeave()).toBe(false)
    expect(tb.selectedFiles.value).toHaveLength(1)
    await click('核实状态')
    await click('核实状态')
    expect(tb.hasUnfinishedJob.value).toBe(true)
    expect(api.mock.calls.filter(([, opt]) => opt?.method === 'POST')).toHaveLength(2)
    await click('重试清理')
    expect(tb.hasUnfinishedJob.value).toBe(false)
    expect(tb.selectedFiles.value).toHaveLength(1)
  } finally {
    wrapper.unmount()
  }
})

it('待取时删除断网仍在结果页，清理重试确认后才能离开', async () => {
  const { api, wrapper, click } = await submit(Promise.resolve(Response.json({
    job_id: 'one', status: 'ready', result_expires_at: new Date(Date.now() + 180000).toISOString(),
    result: { output_extension: '.pdf', output_bytes: 100 },
  })))
  try {
    api.mockRejectedValueOnce(new TypeError('offline')).mockResolvedValueOnce(job('cancelled', true))
    await click('删除结果')
    expect(wrapper.text()).toContain('下载 PDF')
    expect(wrapper.text()).toContain('核实状态')
    expect(tb.hasUnfinishedJob.value).toBe(true)
    await click('重试清理')
    expect(wrapper.text()).toContain('开始内网处理')
    expect(tb.hasUnfinishedJob.value).toBe(false)
  } finally {
    wrapper.unmount()
  }
})

it('切换工具前终止传输，忽略迟到的上传响应，202 后由同任务 GET 确认清理', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  const input = deferredUpload()
  const { api, wrapper } = await submit(input.promise)
  try {
    api.mockResolvedValueOnce(Response.json({job_id: 'one', status: 'cancelling', cleanup_confirmed: false}, {status: 202}))
      .mockResolvedValueOnce(job('cancelled', true))
    tb.openCad()
    expect(await tb.confirmLeave()).toBe(false)
    expect(api.mock.calls[2][1]?.signal?.aborted).toBe(true)
    input.resolve(job('ready', false))
    await flushPromises()
    expect(wrapper.text()).toContain('正在取消')
    expect(tb.hasUnfinishedJob.value).toBe(true)
    await vi.advanceTimersByTimeAsync(900)
    expect(tb.hasUnfinishedJob.value).toBe(false)
    expect(wrapper.text()).not.toContain('下载 PDF')
  } finally {
    wrapper.unmount()
  }
})
