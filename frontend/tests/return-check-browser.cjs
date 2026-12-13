// 生产构建的会话“变化”，仅使用固定虚构稿件和隔离响应。
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { chromium } = require('playwright-core')
const origin = 'https://return-check-fixture.invalid', dist = path.resolve(__dirname, '../dist')
const sessionPath = '/assistant/sessions/synthetic'
const stamp = '2026-12-08T03:20:00Z'
const files = [1, 2, 3, 4].map(seq => ({
  id: 'doc' + seq, seq, draft_no: seq === 4 ? null : seq, prev_file_id: seq === 2 || seq === 3 ? 'doc' + (seq - 1) : null,
  original_name: '虚构协议' + seq + '.docx', ext: 'docx', is_main: seq === 1, doc_type: 'contract', page_count: 1,
  parse_state: 'done', confirmed_at: stamp, annotatable: true, warnings: [], storage_mode: 'server',
}))
const session = { id: 'synthetic', title: '虚构采购', status: 'active', purpose: 'chat', policy: 'ai', stance: 'purchase',
  source: 'incoming', is_review: true, review_running: false, material_version: 4, participants: [], messages: [],
  run_count: 1, generating: false, files, file_count: 4, can_send: true, created_at: stamp, last_activity_at: stamp }
const clause = '验收合格后支付尾款。', exception = '首批设备不受上述验收条件限制。'
const oldPrice = '采购总价为10000元。', newPrice = '采购总价为20000元。', duplicate = '核对附件。'
const run = { id: 'round', task_id: session.id, run_no: 1, status: 'completed', queued_at: stamp, finished_at: stamp,
  model_label: '虚构模型', model_name: 'mock', sanctions: { level: null, reasons: [] }, requirement_results: [],
  coverage: { summary: '虚构样本', notes: [] }, scope: 'full', file_ids: ['doc1'], findings: [
    { id: 'a', seq: 1, title: '虚构意见', severity: 'low', category: 'legal', cite_status: 'verified', handling_status: 'adopted',
      locs: ['F1-P1'], marks: {}, law_refs: [], problem: '核对条款', suggested_text: clause },
  ] }
const pair = { file_id: 'doc3', reference_id: 'doc1', expected_material_version: 4 }
const paras = [clause, oldPrice, duplicate].map((text, i) => ({
  loc: 'F1-P' + (i + 1), text, proposals: i === 1 ? [newPrice] : [],
}))
const other = { file_id: 'doc3', prev_file_id: 'doc2', no: 3, prev_no: 2, prev_name: files[1].original_name,
  trace: 'exact', ocr: false, summary: { add: 1, del: 0, mod: 0, move: 0, format: 0, untracked: 0 },
  changes: [{ id: 'C1', type: 'add', loc: 'F3-P1', clause: '第一条', segs: [], brief: { text: '上一稿的变化' } }] }

test('回稿核对：主动选择参考稿和整段文字；例外、重复句、旧稿与原件缺失独立呈现', { timeout: 60000 }, async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN, headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] })
  try {
    for (const [width, shell] of [[1366, 'light'], [1440, 'night']]) {
      const ctx = await browser.newContext({ viewport: { width, height: 860 }, serviceWorkers: 'block', reducedMotion: 'reduce' })
      try {
        const page = await ctx.newPage(), errors = [], writes = [], calls = []
        page.setDefaultTimeout(6000)
        page.on('pageerror', e => errors.push(e.message))
        await page.addInitScript(shell => {
          localStorage.setItem('si.appearance', JSON.stringify({ shell, fx: 'off', fs: shell === 'night' ? 'xl' : 'md' }))
          localStorage.setItem('si.review.railWidth', '400')
        }, shell)
        let missing = false, pdf = false, delayed, signal
        const pending = new Promise(resolve => { signal = resolve })
        await ctx.route('**/*', async route => {
          const req = route.request(), url = new URL(req.url())
          if (url.origin !== origin) { errors.push('非隔离请求'); return route.abort() }
          if (!url.pathname.startsWith('/api/v1/')) {
            if (req.resourceType() === 'document') return route.fulfill({ path: path.join(dist, 'index.html') })
            const file = path.resolve(dist, '.' + decodeURIComponent(url.pathname))
            return file.startsWith(dist + path.sep) && fs.existsSync(file) ? route.fulfill({ path: file }) : route.fulfill({ status: 404 })
          }
          const p = url.pathname.slice('/api/v1'.length)
          let body = { items: [], total: 0 }
          if (req.method() !== 'GET' && !p.includes('/diff/return-')) writes.push(p)
          if (p === '/auth/me') body = { user: { id: 'fixture', username: 'fixture', display_name: '验收样例',
            permissions: ['use.review', 'use.export', 'use.assistant'], roles: [], must_change_password: false }, csrf_token: 'fixture', alerts: [], version: '3.9' }
          else if (p === '/auth/announcements/next' || p.endsWith('/runs/outbound-block')) body = null
          else if (p === sessionPath) body = pdf ? { ...session, files: files.map(f => f.seq === 3 ? { ...f, ext: 'pdf', original_name: '虚构扫描稿.pdf' } : f) } : session
          else if (p.endsWith('/runs')) body = { items: [run] }
          else if (p === '/runs/round') body = run
          else if (p.endsWith('/redaction')) body = { summary: {}, items: [], suspects: [], nodes: [] }
          else if (p.endsWith('/nodes')) {
            const n = p.match(/doc(\d)/)?.[1] ?? 1
            body = { text_available: true, items: [clause, oldPrice, duplicate].map((text, i) => ({
              loc: 'F' + n + '-P' + (i + 1), kind: 'paragraph', part: 'body', ord: i + 1, text, page: 1,
            })) }
          } else if (p === sessionPath + '/diff') body = other
          else if (p === sessionPath + '/diff/return-options') {
            const submitted = req.postDataJSON()
            calls.push(submitted)
            if (missing) return route.fulfill({ status: 410, json: { code: 'RETURN_ORIGINAL_REQUIRED', message: '原件不可用，请先提供与该稿匹配的原件' } })
            if (submitted.reference_id === 'doc2') {
              await new Promise(resolve => { delayed = resolve; signal() })
              body = { paragraphs: [] }
            } else body = { paragraphs: paras }
          } else if (p === sessionPath + '/diff/return-check') {
            const submitted = req.postDataJSON()
            calls.push(submitted)
            body = { items: submitted.items.map(({ loc, text }, i) => ({
              reference_loc: loc, original: paras[i].text, expected: text, loc: i === 2 ? null : 'F3-P' + (i + 1),
              returned: [clause, newPrice, null][i], verdict: ['same', 'changed', 'unknown'][i],
              reason: i === 2 ? '参考稿存在重复或歧义，未覆盖此段' : null,
            })), changes: [{ type: 'add', loc: 'F3-P4', prev_loc: null, before: null, after: exception },
              { type: 'del', loc: null, prev_loc: 'F1-P5', before: '另行约定。', after: null }] }
          }
          return route.fulfill({ json: body })
        })
        await page.goto(origin + '/assistant/synthetic?mode=review')
        const changes = page.getByRole('button', { name: /^变化/ })
        await changes.click()
        await page.getByText('上一稿的变化', { exact: true }).waitFor()
        const panel = page.getByRole('region', { name: '回稿核对' })
        assert.equal(await panel.count(), 1, '变化栏缺少回稿核对入口')
        const click = name => panel.getByRole('button', { name, exact: typeof name === 'string' }).first().click()
        await click(/核对我方改法/)
        assert.equal(calls.length, 0)
        const choose = async n => {
          await panel.locator('.el-select:not(.el-select-v2)').first().click()
          await page.locator('.el-select-dropdown__item:visible').first().waitFor()
          assert.equal(await page.locator('.el-select-dropdown__item:visible').count(), 2)
          await page.locator('.el-select-dropdown__item:visible').filter({ hasText: '第 ' + n + ' 稿 · 虚构协议' + n + '.docx' }).click()
        }
        await choose(2)
        await pending
        assert.ok(delayed)
        await choose(1)
        await panel.getByText('搜索并添加原句').waitFor()
        delayed()
        assert.deepEqual(calls[1], pair)
        const add = async n => {
          await panel.getByRole('combobox', { name: '添加原句' }).click()
          await page.getByText(new RegExp('^F1-P' + n + ' ·')).first().click()
        }
        await add(1)
        assert.ok(await panel.getByRole('button', { name: '核对 1 段文字' }).isDisabled())
        await click('沿用原句')
        await add(2)
        await click('参考改法 1')
        assert.equal(await panel.locator('textarea').nth(1).inputValue(), newPrice)
        await panel.locator('textarea').nth(1).fill('虚构多行。\n不可核对。')
        assert.ok(await panel.getByRole('button', { name: '核对 2 段文字' }).isDisabled())
        await panel.locator('textarea').nth(1).fill('采购总价为15000元。')
        await add(3)
        await panel.locator('textarea').nth(2).fill(duplicate)
        assert.equal(calls.length, 2)
        await click('核对 3 段文字')
        await panel.getByText('所选文字一致', { exact: true }).waitFor()
        assert.deepEqual(calls[2], { ...pair, items: paras.map((p, i) => ({ loc: p.loc, text: i === 1 ? '采购总价为15000元。' : p.text })) })
        for (const text of ['有变化', '无法可靠定位', '其他增删', exception, '另行约定。', '未覆盖此段']) {
          await panel.getByText(text).first().waitFor()
        }
        assert.doesNotMatch(await panel.innerText(), /已落实|全文核过|已发送/)
        await click('原句 · F1-P1')
        await page.locator('[data-node="F1-P1"]:visible').first().waitFor()
        await click('回稿原句 · F3-P1')
        await page.locator('[data-node="F3-P1"]:visible').first().waitFor()
        assert.ok(await panel.evaluate(el => el.scrollWidth <= el.clientWidth + 1))
        if (process.env.SH395_B03_SHOTS) {
          await panel.locator('summary').evaluate(el => el.closest('.zone').scrollTo(0, 0))
          await page.locator('aside.rail:visible').first().screenshot({ path: path.join(process.env.SH395_B03_SHOTS, shell + '.png') })
        }
        missing = true
        await choose(2)
        await panel.getByText(/原件不可用/).waitFor()
        assert.equal(await panel.getByText('所选文字一致', { exact: true }).count(), 0)
        await page.getByText('上一稿的变化', { exact: true }).waitFor()
        const before = calls.length
        pdf = true
        await page.reload()
        await changes.click()
        await click(/核对我方改法/)
        await panel.getByText(/未覆盖此稿/).waitFor()
        assert.equal(calls.length, before)
        assert.deepEqual(errors, [])
        assert.deepEqual(writes, [])
        assert.equal(await page.evaluate(s => JSON.stringify(localStorage).includes(s) || JSON.stringify(sessionStorage).includes(s), clause), false)
      } finally { await ctx.close() }
    }
  } finally { await browser.close() }
})
