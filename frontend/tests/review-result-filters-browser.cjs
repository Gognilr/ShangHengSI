// 从正式结果路由走查筛选，接口只返回虚构的固定记录。
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { chromium } = require('playwright-core')
const origin = 'https://review-result-fixture.invalid'
const dist = path.resolve(__dirname, '../dist')
const tid = 'fictional-task', rid = 'fictional-round', fid = 'fictional-file'
const stamp = '2026-12-08T03:20:00Z', name = '虚构送货协议.docx'
const doc = { id: fid, seq: 1, is_main: true, original_name: name, ext: 'docx', doc_type: 'contract', page_count: 1,
  parse_state: 'done', annotatable: true, warnings: [], storage_mode: 'server' }
const task = { id: tid, title: name, status: 'reviewed', stance: 'purchase', source: 'incoming', policy: 'ai',
  files: [doc], latest_run: { id: rid, run_no: 2, status: 'completed' } }
const clauses = ['验收期限由双方协商。', '设备交付地点另行约定。', '设备报价以订单为准。']
const finding = (id, seq, severity, category, handling_status) => ({ id, seq, severity, category, handling_status,
  title: '虚构问题 ' + seq, problem: '虚构问题说明', source: 'model', cite_status: 'verified', law_unverified: false,
  locs: ['F1-P' + seq], location: '第 ' + seq + ' 段', quote_excerpt: clauses[seq - 1], law_refs: [], marks: {}, unresolved: 0 })
const findings = [
  { ...finding('a', 1, 'high', 'legal', 'adopted'), source: 'template', law_unverified: true },
  finding('b', 2, 'high', 'commercial', 'pending'),
  finding('c', 3, 'low', 'legal', 'ignored'),
]
const run = { id: rid, task_id: tid, run_no: 2, status: 'completed', started_at: '2026-12-08T03:19:58Z',
  queued_at: stamp, finished_at: stamp, model_label: '虚构模型', model_name: 'mock', findings, requirement_results: [],
  coverage: { summary: '仅使用虚构样本', notes: [] }, sanctions: { level: null, reasons: [] }, file_ids: [fid] }
const receipt = { model: '虚构模型', protected: {}, protected_total: 0, kept: 0, date_shifted: false, ratios_sent: false, files: 1,
  not_sent: { images: 0, comments: 0, headers_footers: 0, hidden_sheets: 0 }, sent_at: stamp, calls: 1, chars: 9, rechecks: 1, blocked: 0 }
const chosen = { ...run, receipt, restore_stats: { restored: 0 }, doc_summary: '虚构摘要', doc_summary_marks: [] }

test('审核结果保留三个可组合筛选、顺序、原文与法规库状态', async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN, headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] })
  try {
    for (const variant of [{ width: 1440, shell: 'light', fs: 'md' }, { width: 1366, shell: 'night', fs: 'xl', rail: 400 }]) {
      const ctx = await browser.newContext({ viewport: { width: variant.width, height: 900 }, serviceWorkers: 'block', reducedMotion: 'reduce' })
      try {
        const page = await ctx.newPage(), errors = [], writes = [], outside = []
        page.setDefaultTimeout(8000)
        page.on('pageerror', e => errors.push(e.message))
        await page.addInitScript(({ shell, fs, rail }) => {
          Object.defineProperty(window, 'showSaveFilePicker', { configurable: true, value: undefined })
          localStorage.setItem('si.appearance', JSON.stringify({ shell, fx: 'off', fs }))
          if (rail) localStorage.setItem('si.review.railWidth', String(rail))
        }, variant)
        await ctx.route('**/*', async route => {
          const req = route.request(), url = new URL(req.url())
          if (url.origin !== origin) { outside.push(url.origin); return route.abort() }
          if (!url.pathname.startsWith('/api/v1/')) {
            if (req.resourceType() === 'document') return route.fulfill({ path: path.join(dist, 'index.html') })
            const file = path.resolve(dist, '.' + decodeURIComponent(url.pathname))
            return file.startsWith(dist + path.sep) && fs.existsSync(file) ? route.fulfill({ path: file }) : route.fulfill({ status: 404 })
          }
          if (req.method() !== 'GET') writes.push([req.method(), url.pathname])
          const p = url.pathname.slice('/api/v1'.length)
          let body = { items: [] }
          if (p === '/auth/me') body = { user: { id: 'fixture', username: 'fixture', display_name: '验收样例',
            permissions: ['use.review', 'use.export', 'use.assistant'], roles: [], must_change_password: false }, csrf_token: 'fixture', alerts: [], version: '3.9' }
          else if (p === '/auth/notice') body = { ip: null, at: null }
          else if (p === '/tasks/' + tid) body = task
          else if (p === '/tasks/' + tid + '/runs') body = { items: [run, { ...run, id: 'older', run_no: 1 }] }
          else if (p === '/runs/' + rid) body = variant.shell === 'light'
            ? { ...chosen, flow: { state: 'unconfirmed', confirmed: 1, unconfirmed: 1, blocked: 0 } }
            : { ...chosen, receipt: null, flow: { state: 'legacy_unknown', confirmed: 0, unconfirmed: 0, blocked: 0 } }
          else if (p.endsWith('/redaction')) body = { summary: {}, items: [], suspects: [], nodes: [] }
          else if (p.endsWith('/nodes')) body = { text_available: true, items: clauses.map((text, index) => ({
            loc: 'F1-P' + (index + 1), kind: 'paragraph', part: 'body', ord: index + 1, text, page: 1,
          })) }
          else if (p.endsWith('/chat')) body = { available: true, items: [] }
          return route.fulfill({ json: body })
        })
        await page.goto(origin + '/review/' + tid)
        const severity = page.getByRole('radiogroup', { name: '按等级筛选' })
        const status = page.getByRole('combobox', { name: '按处理状态筛选' })
        const category = page.getByRole('combobox', { name: '按类别筛选' })
        const cards = page.locator('[data-finding]')
        const order = async () => cards.evaluateAll(els => els.map(el => el.dataset.finding))
        await cards.last().waitFor()
        const flowButton = page.getByRole('button', { name: variant.shell === 'light' ? /有送达未确认的请求/ : /外发状态未记录/ })
        await flowButton.click()
        const evidence = page.locator('.receipt-pop:visible')
        await evidence.waitFor()
        assert.match(await evidence.innerText(), /仅本轮文件审核/)
        if (variant.shell === 'light') {
          assert.match(await evidence.innerText(), /已有 1 次请求收到模型回复/)
          assert.match(await evidence.innerText(), /1 次发送尝试未确认送达/)
        } else {
          assert.match(await evidence.innerText(), /缺少足以判断外发情况的记录/)
          assert.equal(await evidence.getByText('查看已回复请求的审核文字').count(), 0)
        }
        await flowButton.click()
        // 普通下载没有落盘回调；不能把“已生成 / 下载已启动”记成“已保存”。
        const report = page.getByRole('button', { name: '导出报告', exact: true })
        const download = page.waitForEvent('download')
        await report.click()
        await download
        await page.getByText('公司服务器已生成文件，浏览器已开始下载；请在下载记录中确认。').waitFor()
        assert.equal(await page.getByRole('button', { name: '已保存', exact: true }).count(), 0)
        assert.deepEqual(await order(), ['a', 'b', 'c'])
        assert.equal(await page.getByText('按严重程度排列').count(), 0)

        await severity.getByRole('radio', { name: '全部 3' }).focus()
        await page.keyboard.press('ArrowRight')
        await page.locator('[data-finding="c"]').waitFor({ state: 'detached' })
        assert.deepEqual(await order(), ['a', 'b'])
        await category.focus()
        await page.keyboard.press('Enter')
        await page.getByRole('option', { name: '法律', exact: true }).click()
        await page.locator('[data-finding="b"]').waitFor({ state: 'detached' })
        assert.deepEqual(await order(), ['a'])
        await status.press('Enter')
        await page.getByRole('option', { name: '已采纳 1', exact: true }).click()
        await cards.first().getByRole('button', { name: /虚构问题 1/ }).click()
        const both = cards.first().getByText('引用已校验 · 法规库未核实', { exact: true })
        await both.waitFor()
        assert.equal(await cards.first().getByText('引用未经法规库核实', { exact: true }).count(), 0)
        await cards.first().getByText('范本对照', { exact: true }).waitFor()

        const layout = await page.locator('.filter-row').evaluate(el => {
          const boxes = [...el.querySelectorAll('.si-segmented, .el-select')].map(x => x.getBoundingClientRect())
          return { sameRow: Math.abs(boxes[0].y - boxes[1].y) < 3,
            twoSelectsTogether: Math.abs(boxes[1].y - boxes[2].y) < 3,
            railOverflow: el.scrollWidth > el.clientWidth + 1 }
        })
        assert.deepEqual(layout, { sameRow: !variant.rail, twoSelectsTogether: true, railOverflow: false })
        const header = await page.locator('.toolbar > .top').evaluate(el => ({
          over: el.scrollWidth > el.clientWidth + 1,
          border: getComputedStyle(el.querySelector('.actions')).borderInlineStartWidth,
        }))
        assert.deepEqual(header, { over: false, border: '1px' }, '工具条分区应在 ' + variant.width + ' 宽度内完整展示')
        if (process.env.SI_REVIEW_FILTER_SHOTS) {
          fs.mkdirSync(process.env.SI_REVIEW_FILTER_SHOTS, { recursive: true })
          await page.evaluate(() => document.fonts.ready)
          await page.screenshot({ path: path.join(process.env.SI_REVIEW_FILTER_SHOTS, variant.shell + '.png') })
        }
        // “全部”是有效下拉选项，不需要依赖鼠标清除按钮。
        await status.press('Enter')
        await page.getByRole('option', { name: '全部状态 1', exact: true }).click()
        await category.press('Enter')
        await page.getByRole('option', { name: '全部类别', exact: true }).click()
        await severity.getByRole('radio', { name: '全部 3' }).click()
        assert.deepEqual(await order(), ['a', 'b', 'c'])
        assert.deepEqual(errors, [])
        assert.deepEqual(writes, [])
        assert.deepEqual(outside, [])
      } finally {
        await ctx.close()
      }
    }
  } finally {
    await browser.close()
  }
})
