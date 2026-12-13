// 生产前端、虚构正文与意见，所有接口均在浏览器上下文拦截。
const test = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const fs = require('node:fs')
const { chromium } = require('playwright-core')
const origin = 'https://density.invalid', dist = path.resolve(__dirname, '../dist')
const file = { id: 'doc', seq: 1, original_name: '虚构.docx', ext: 'docx', is_main: true, parse_state: 'done',
  annotatable: true, storage_mode: 'server', warnings: [], doc_type: 'contract' }
const task = { id: 'task', title: '虚构样本', policy: 'ai', status: 'reviewed', stance: 'purchase', files: [file],
  latest_run: { id: 'round', run_no: 1, status: 'completed' } }
const timestamp = '2026-12-08T01:00:00Z'
function sample(n, long = false) {
  const last = long ? 900 : 2
  const items = Array.from({ length: last }, (_, i) => ({ loc: 'F1-P' + (i + 1), kind: 'paragraph',
    part: 'body', ord: i + 1, text: '虚构条款' + (i + 1) + '。', page: 1 }))
  const findings = Array.from({ length: n }, (_, i) => {
    const index = i % 2 ? last - 1 : 0
    const loc = long && i === 2 ? 'F1-P9999' : items[index].loc
    return { id: 'f' + (i + 1), seq: i + 100, severity: i % 4 < 2 ? 'high' : 'low', category: 'legal',
      handling_status: 'pending', title: '虚构意见' + (i + 1), problem: '示例', source: 'model', cite_status: 'verified',
      locs: [loc], quote_excerpt: items[index].text, law_refs: [], marks: {}, unresolved: 0 }
  })
  const run = { ...task.latest_run, task_id: task.id, started_at: timestamp, queued_at: timestamp, finished_at: timestamp,
    model_label: '模拟', model_name: 'mock', findings, requirement_results: [], file_ids: [file.id], scope: 'full' }
  return { run, items }
}

test('长文和密集同处意见：两条路由共用原编号，键盘、筛选与双向定位一致', async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN, args: ['--no-sandbox', '--disable-dev-shm-usage'] })
  try {
    for (const [width, shell, fsSize, url] of [[1440, 'light', 'md', '/assistant/task?mode=review'], [1280, 'night', 'xl', '/review/task']]) {
      const page = await browser.newPage({ viewport: { width, height: 720 }, serviceWorkers: 'block', reducedMotion: 'reduce' })
      const unexpected = []
      let data, nodesReady
      page.setDefaultTimeout(8000)
      page.on('pageerror', e => unexpected.push(e.name))
      await page.addInitScript(({ shell, fsSize }) => {
        localStorage.setItem('si.appearance', JSON.stringify({ shell, fs: fsSize, fx: 'off' }))
        localStorage.setItem('si.review.railWidth', '400')
      }, { shell, fsSize })
      await page.route('**/*', route => {
        const req = route.request(), u = new URL(req.url())
        if (u.origin !== origin || req.method() !== 'GET') { unexpected.push(req.method()); return route.abort() }
        if (!u.pathname.startsWith('/api/v1/')) {
          const f = path.resolve(dist, req.resourceType() === 'document' ? 'index.html' : '.' + decodeURIComponent(u.pathname))
          return f.startsWith(dist + path.sep) && fs.existsSync(f) ? route.fulfill({ path: f }) : route.fulfill({ status: 404 })
        }
        const p = u.pathname.slice('/api/v1'.length)
        let json = { items: [] }
        if (p === '/auth/me') json = { user: { id: 'fixture', username: 'fixture', display_name: '验收',
          permissions: ['use.review', 'use.assistant'], roles: [], must_change_password: false }, alerts: [], csrf_token: 'fictional', version: '3.9' }
        else if (p === '/auth/announcements/next' || p.endsWith('/runs/outbound-block')) json = null
        else if (p === '/assistant/sessions/task') json = { ...task, status: 'active', purpose: 'chat', is_review: true, review_running: false,
          material_version: 1, participants: [], messages: [], run_count: 1, generating: false, file_count: 1, can_send: true }
        else if (p === '/tasks/task') json = task
        else if (p.endsWith('/runs')) json = { items: [task.latest_run] }
        else if (p === '/runs/round') json = data.run
        else if (p.endsWith('/nodes')) {
          const send = () => route.fulfill({ json: { text_available: true, items: data.items } })
          return nodesReady ? nodesReady.promise.then(send) : send()
        }
        else if (p.endsWith('/redaction')) json = { summary: {}, items: [], suspects: [] }
        else if (p.endsWith('/chat')) json = { available: true, items: [] }
        return route.fulfill({ json })
      })
      const open = async n => {
        data = sample(n)
        await page.goto(origin + url)
        await page.waitForFunction(n => document.querySelectorAll('[data-finding]').length === n && document.querySelector('.ann-tag'), n)
      }
      for (const n of [2, 200]) {
        await open(n)
        const metrics = await page.evaluate(async n => {
          const frame = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
          await frame()
          const dom = document.querySelectorAll('*').length, render = performance.now()
          const nodes = [...document.querySelectorAll('.paper [data-node]')]
          const chars = nodes.map(node => [...node.querySelectorAll('button')].map(b => b.textContent).join('').length)
          const start = performance.now()
          document.querySelector('[data-finding="f' + n + '"] .head').click()
          await frame()
          return { n, dom, render: Math.round(render), select: Math.round(performance.now() - start), maxChars: Math.max(...chars) }
        }, n)
        console.info({ shell, ...metrics })
        assert.equal(await page.locator('[data-node="F1-P2"].ann-hit').count(), 1)
        assert.equal(await page.locator('.selected .no').innerText(), String(n).padStart(2, '0'))
        assert.equal(await page.locator('.revision-save').count(), 0)
        assert.ok(metrics.maxChars < 40)
        if (n === 2) assert.equal(await page.locator('.ann-more').count(), 0)
        assert.deepEqual(await page.evaluate(() => [document.documentElement.dataset.shell, document.documentElement.dataset.fs]), [shell, fsSize])
      }
      const group = page.locator('[data-node="F1-P2"]')
      const more = group.getByRole('button', { name: /另有 98 条/ })
      await more.press('Enter')
      assert.equal(await group.locator('.ann-tag').count(), 100)
      assert.equal(await group.evaluate(el => el.scrollWidth <= el.clientWidth + 1), true)
      await page.keyboard.press('Tab')
      await page.keyboard.press('Enter')
      await page.locator('[data-finding="f10"].selected').waitFor()
      await page.keyboard.press('End')
      await page.keyboard.press('Enter')
      await page.locator('[data-finding="f200"].selected').waitFor()
      assert.equal(await page.locator('[data-finding="f200"]').evaluate(el => {
        const zone = el.closest('.zone').getBoundingClientRect(), card = el.getBoundingClientRect()
        return card.top >= zone.top - 1 && card.top < zone.bottom
      }), true)
      await page.keyboard.press('Escape')
      assert.equal(await more.evaluate(el => el === document.activeElement && el.ariaExpanded === 'false'), true)
      await page.keyboard.press('ArrowUp')
      await page.locator('[data-finding="f199"].selected').waitFor()
      assert.equal(await page.locator('[data-node="F1-P1"].ann-hit').count(), 1)
      const severity = page.getByRole('radiogroup', { name: '按等级筛选' })
      await severity.getByRole('radio', { name: '低 100' }).click()
      await page.waitForFunction(() => document.querySelectorAll('[data-finding]').length === 100)
      assert.equal(await page.locator('[data-finding] .no').first().innerText(), '03')
      await group.getByRole('button', { name: '问题 04' }).click()
      await page.locator('[data-finding="f4"].selected').waitFor()
      assert.equal(await group.getByRole('button', { name: /另有 48 条/ }).count(), 1)
      // 节点加载尚未返回就先选中两条意见，延迟回包不得反向定位到第一条。
      data = sample(202, true)
      data.run.scope = 'delta'
      for (const [i, f] of data.run.findings.entries()) f.carry = i % 2 ? 'unchanged' : 'new'
      nodesReady = Promise.withResolvers()
      await page.goto(origin + url)
      await page.locator('[data-finding="f1"] .head').press('Enter')
      await page.locator('[data-finding="f202"] .head').press('Enter')
      nodesReady.resolve()
      await page.locator('[data-node="F1-P900"].ann-hit.flash').waitFor()
      assert.equal(await page.locator('[data-node="F1-P1"].flash, [data-node="F1-P1"] .flash').count(), 0)
      assert.ok(await page.locator('.fold').count() > 0, '跳到已有原文锚点不应撑开全部折叠段落')
      await page.locator('[data-finding="f3"] .head').click()
      await page.getByText('未找到这条意见对应的原文位置，请对照原件核实。').waitFor()
      assert.equal(await page.locator('.ann-hit').count(), 0)
      await page.getByRole('button', { name: /仍存在 101/ }).click()
      assert.equal(await page.locator('[data-node="F1-P1"] .ann-tag').count(), 0)
      await page.locator('[data-node="F1-P900"] .ann-tag').first().click()
      await page.locator('[data-finding="f2"].selected').waitFor()
      assert.equal(await page.getByText('未找到这条意见对应的原文位置，请对照原件核实。').count(), 0)
      assert.deepEqual(unexpected, [])
      await page.close()
    }
  } finally { await browser.close() }
})
