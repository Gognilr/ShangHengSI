// 仅加载生产构建；所有接口由虚构数据响应，不访问服务器。
const { test } = require('node:test')
const assert = require('node:assert/strict')
const { chromium } = require('playwright-core')
const path = require('node:path')
const dist = path.resolve(__dirname, '../dist')
const base = 'https://workbench.invalid'
const row = { id: 't1', kind: 'review', queue: 'waiting', queue_module: 'review', queue_reason: 'awaiting_confirm', status: 'awaiting_confirm', title: '虚构待办', last_activity_at: '2026-12-11T15:30:00Z' }
const emptySearch = { bids: [], sessions: [], findings: [], reviews: [] }
const history = (items = [], total = items.length) => ({ items, total, page_size: 20 })
const pending = { count: 1, first_event_id: 'e1' }
const idle = { count: 0, first_event_id: null }
const coverage = { live_allowed: false, ready: false, failure_count: 0, covered_from: null, covered_to: null, last_success_at: null }

function summary(...rows) {
  const counts = () => ({ review: 0, workbench: 0, bid: 0, meeting: 0, translate: 0 })
  const waiting = counts(), exceptions = counts()
  for (const r of rows) (r.queue === 'waiting' ? waiting : exceptions)[r.queue_module]++
  return { queue: 'pending', total: rows.length, items: rows.slice(0, 5), waiting, exceptions }
}
const refocus = page => page.evaluate(() => {
  document.dispatchEvent(new Event('visibilitychange'))
  window.dispatchEvent(new Event('focus'))
})
async function fixture(t, route, run, acceptDownloads = true) {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN, args: ['--no-sandbox'] })
  t.after(() => browser.close())
  const page = await browser.newPage({ acceptDownloads, viewport: { width: Number(process.env.WIDTH || 1366), height: Number(process.env.HEIGHT || 768) }, reducedMotion: 'reduce', serviceWorkers: 'block' })
  page.setDefaultTimeout(4500)
  await page.addInitScript(([shell, fs]) => localStorage.setItem('si.appearance', JSON.stringify({ shell, fx: 'off', fs })), [process.env.SHELL_THEME || 'light', process.env.FONT_SIZE || 'md'])
  const errors = []
  page.on('pageerror', () => errors.push('脚本异常'))
  page.on('console', msg => { if (msg.type() === 'error' && !msg.text().includes('503')) errors.push('控制台报错') })
  const data = { user: { id: 'u1', username: 'fixture', roles: [], permissions: ['use.assistant', 'use.review', 'use.bid', 'use.invoice_folder'] },
    summary: summary(), calls: [], history: history(), pending: idle, stats: { masked: 2, blocked: 1, calls: 1 }, search: emptySearch }
  await page.route('**/*', async r => {
    const url = new URL(r.request().url()), p = url.pathname
    if (url.origin !== base) { errors.push('非模拟请求'); return r.abort() }
    if (p === '/branding/company-logo.png') return r.fulfill({ status: 204 })
    if (!p.startsWith('/api/v1/')) {
      const file = path.resolve(dist, r.request().resourceType() === 'document' ? 'index.html' : '.' + p)
      return file.startsWith(dist + path.sep) ? r.fulfill({ path: file }) : r.abort()
    }
    let json = { items: [], total: 0 }
    data.calls.push(url)
    if (p.endsWith('/auth/me') || p.endsWith('/auth/login')) json = { user: data.user, alerts: [], csrf_token: 'test' }
    else if (p.endsWith('/announcements/next')) json = null
    else if (p.endsWith('/assistant/sessions/pending')) json = await data.summary
    else if (p.endsWith('/waiting')) json = { review: 1, workbench: 0, bid: 0, meeting: 0, translate: 0 }
    else if (p.endsWith('/assistant/sessions/history')) json = await data.history
    else if (p.endsWith('/bid/folders')) json = { folders: [], all: 0, unfiled: 0 }
    else if (p.endsWith('/invoice-folder/coverage')) json = coverage
    else if (p.endsWith('/invoice-folder/ledger')) json = { items: [], total: 0, more: false, coverage, counts: { paid: 0, closed: 0, not_found: 0, unknown: 0 } }
    else if (p.endsWith('/invoice-folder/pending')) json = await data.pending
    else if (p.endsWith('/assistant/sessions/stats')) json = await data.stats
    else if (p.endsWith('/search')) json = typeof data.search === 'function' ? await data.search() : data.search
    return json === 503 ? r.fulfill({ status: 503, json: { message: '服务暂不可用' } }) : r.fulfill({ json })
  })
  await run(page, data, () => page.goto(base + route))
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false)
  assert.deepEqual(errors, [])
}

test('处理范围：本人本月额度、单证补取和终端保留互不混淆', t => fixture(t, '/assistant', async (page, data, go) => {
  await go()
  const trust = page.locator('.trust')
  await trust.locator('.num').first().waitFor()
  await page.getByRole('button', { name: '核对单证' }).click()
  const note = await page.locator('.template-row .where').innerText()
  assert.match(note, /先在.*内网.*缺项.*可能.*模型.*补取/)
  assert.match(await trust.innerText(), /本人本月[\s\S]*模型额度[\s\S]*审核按轮计/)
  assert.doesNotMatch(await trust.innerText(), /经网关发出/)
  assert.equal(data.calls.some(url => url.pathname.endsWith('/messages')), false)
}))

const downloadResponse = { contentType: 'application/octet-stream', headers: { 'Content-Disposition': 'attachment; filename="demo.docx"' }, body: 'demo' }
test('处理范围：两稿对比与导出各提交一次，普通下载不报已保存', t => fixture(t, '/compare', async (page, data, go) => {
  data.user.permissions.push('use.export')
  await page.addInitScript(() => { window.showSaveFilePicker = undefined })
  const forms = []
  await page.route(base + '/api/v1/review/contract-compare**', r => {
    const request = r.request(), content = request.postDataBuffer().toString()
    forms.push([new URL(request.url()).pathname, request.method(), content.includes('name="baseline"'), content.includes('name="revised"')])
    return request.url().endsWith('/export') ? r.fulfill(downloadResponse) : r.fulfill({ json: {
      changes: [], converted: true, baseline: [], revised: [], pairs: {}, baseline_omitted: [], revised_omitted: [],
    } })
  })
  await go()
  const lede = await page.locator('.compare-entry .entry-lede').innerText()
  for (const i of [0, 1]) await page.locator('.compare-entry input[type=file]').nth(i).setInputFiles({
    name: 'example-' + i + '.doc', mimeType: 'application/msword', buffer: Buffer.from('fixture-' + i),
  })
  await page.locator('.compare-entry .mid button').click()
  const message = await page.locator('.compare-seam .ttl').innerText()
  const event = page.waitForEvent('download')
  await page.getByRole('button', { name: '导出对比表' }).click()
  await event
  assert.deepEqual(forms, ['', '/export'].map(s => ['/api/v1/review/contract-compare' + s, 'POST', true, true]))
  assert.match(await page.locator('.el-message').innerText(), /已发起下载，请在下载记录中确认/)
  assert.match(lede, /由公司内网服务器临时比对，不加入审核历史/)
  assert.match(message, /导出.*两稿.*内网/)
  assert.doesNotMatch(message, /本机转换|不留记录/)
}))

test('处理范围：历史报告未获授权不可见，取消、确认写入和浏览器拒收分别回执', t => fixture(t, '/history', async (page, data, go) => {
  data.history = history([{ ...row, status: 'reviewed', latest_run_id: 'rr', queue: null, queue_reason: null, queue_module: null }])
  const more = page.locator('.history-page').getByRole('button', { name: '更多操作' })
  const action = page.getByRole('menuitem', { name: '导出最新一轮报告' })
  await go()
  await more.click()
  await page.getByRole('menuitem', { name: /删除/ }).waitFor()
  assert.equal(await action.count(), 0)
  data.user.permissions.push('use.export')
  let count = 0
  await page.route(base + '/api/v1/runs/rr/report', r => { count++; return r.fulfill(downloadResponse) })
  for (const [mode, receipt] of [['cancel', /已取消保存/], ['write', /已保存：demo/], ['deny', /已发起下载，请在下载记录中确认/]]) {
    await go()
    await page.evaluate(mode => {
      window.showSaveFilePicker = mode === 'deny' ? undefined : async () => {
        if (mode === 'cancel') throw new DOMException('', 'AbortError')
        return { name: 'demo.docx', createWritable: async () => ({
          write: async blob => { window.bytes = blob.size }, close: async () => { window.closedWrite = true },
        }) }
      }
    }, mode)
    const downloaded = mode === 'deny' ? page.waitForEvent('download') : null
    await more.click()
    await action.click()
    if (downloaded) assert.ok(await (await downloaded).failure())
    assert.match(await page.locator('.el-message').innerText(), receipt)
    assert.deepEqual(await page.evaluate(() => [window.bytes || 0, !!window.closedWrite]), mode === 'write' ? [4, true] : [0, false])
  }
  assert.equal(count, 3)
}, false))

const retry = region => region.getByRole('button', { name: /重试/ }).click()

test('工作台：分项读取，失败不报清空，单项重试恢复，统计不阻塞业务', t => fixture(t, '/assistant', async (page, data, go) => {
  const hub = page.locator('.hub-mid')
  data.summary = 503
  data.pending = pending
  const stats = Promise.withResolvers()
  data.stats = stats.promise
  await go()
  await hub.getByText('发票查重待核实').waitFor()
  await hub.getByRole('alert').waitFor()
  stats.resolve(503)
  data.summary = summary(row)
  await retry(hub)
  await hub.getByText(row.title).waitFor()
  assert.equal(await hub.locator('.todo-empty').count(), 0)
  data.pending = 503
  data.stats = { masked: 2, blocked: 1, calls: 1 }
  await go()
  await hub.getByText(row.title).waitFor()
  await hub.getByRole('alert').waitFor()
  data.pending = pending
  await retry(hub)
  await hub.getByText('发票查重待核实').waitFor()
  data.pending = idle
  data.summary = 503
  await go()
  await hub.getByRole('alert').waitFor()
  assert.equal(await hub.locator('.todo-empty').count(), 0)
  data.summary = summary()
  await retry(hub)
  await hub.locator('.todo-empty').waitFor()
}))

test('历史：首次失败、真空、筛选无命中、换页失败保留旧页与重试目标', t => fixture(t, '/history', async (page, data, go) => {
  const h = page.locator('.history-page')
  const first = Promise.withResolvers()
  data.history = first.promise
  await go()
  await h.locator('[aria-busy="true"]').waitFor()
  assert.doesNotMatch(await h.innerText(), /共 0 条|没有历史记录/)
  first.resolve(503)
  await h.getByRole('alert').waitFor()
  assert.doesNotMatch(await h.innerText(), /共 0 条|没有历史记录/)
  data.history = history()
  await retry(h)
  await h.getByText('没有历史记录', { exact: true }).waitFor()
  const input = h.getByRole('textbox', { name: '按文件名搜索' })
  await input.fill('虚构')
  await h.getByText('没有符合筛选条件的记录').waitFor()
  data.history = history([row], 21)
  await input.press('Enter')
  await h.getByText(row.title).waitFor()
  data.history = 503
  await h.locator('.btn-next').click()
  await h.getByRole('alert').waitFor()
  assert.match(await h.innerText(), /上次更新.*\d\d:\d\d/)
  await h.getByText(row.title).waitFor()
  data.history = history([{ ...row, title: '虚构第二页' }], 21)
  const req = page.waitForRequest(r => r.url().includes('/sessions/history'))
  await retry(h)
  const q = new URL((await req).url()).searchParams
  assert.equal(q.get('page'), '2')
  assert.equal(q.get('q'), '虚构')
  await h.getByText('虚构第二页').waitFor()
}))

test('全局搜索：503 不报无命中，也不丢本地入口；改词时晚到结果失效', { timeout: 20000 }, t => fixture(t, '/assistant', async (page, data, go) => {
  await go()
  const box = page.locator('.global-search'), input = box.getByRole('textbox')
  await page.locator('.hub').waitFor()
  await page.keyboard.press('Control+k')
  data.search = 503
  await input.fill('虚构')
  await box.getByRole('alert').waitFor()
  assert.doesNotMatch(await box.innerText(), /没有找到匹配/)
  data.search = emptySearch
  await retry(box)
  await box.getByText('没有找到匹配的内容').waitFor()
  data.search = 503
  await input.fill('工作台')
  await box.getByRole('alert').waitFor()
  await box.getByRole('option', { name: /工作台/ }).waitFor()
  const late = Promise.withResolvers(), started = Promise.withResolvers()
  data.search = () => { started.resolve(); return late.promise }
  await input.fill('旧')
  await started.promise
  assert.equal(await box.getByRole('alert').count(), 0)
  assert.doesNotMatch(await box.innerText(), /没有找到匹配/)
  data.search = { ...emptySearch, reviews: [{ ...row, title: '新结果' }] }
  await input.fill('新')
  await box.getByRole('option', { name: /新结果/ }).waitFor()
  const finished = page.waitForResponse(r => r.url().endsWith('/search'))
  late.resolve({ ...emptySearch, reviews: [{ ...row, title: '旧结果' }] })
  await (await finished).finished()
  await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))))
  assert.doesNotMatch(await box.innerText(), /旧结果/)
  await box.getByRole('option', { name: /新结果/ }).waitFor()
  data.search = 503
  await input.fill('新 ')
  await box.getByRole('alert').waitFor()
  await box.getByRole('option', { name: /新结果/ }).waitFor()
  assert.match(await box.innerText(), /上次更新.*\d\d:\d\d/)
}))

const count = (data, path) => data.calls.filter(url => url.pathname.endsWith(path)).length
const badge = (page, path) => page.locator('.menu .item[href="' + path + '"] .count')
const frame = page => page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))))
const blocked = { ...row, kind: 'session', id: 's1', title: '虚构首轮拦截', status: 'active', blocked: false, queue: 'exception', queue_reason: 'blocked' }
const bid = { ...row, kind: 'bid', id: 'b1', title: '虚构条款', status: 'active', stage: 'checked', queue_module: 'bid', queue_reason: 'bid_extract' }
const done = { ...bid, id: 'b0', title: '普通历史已完成', queue_module: null, queue_reason: null, queue: null }

test('待办：第 21 条合同 + 两件发票，聚焦合并；前台满一分钟后处理完成', { timeout: 80000 }, t => fixture(t, '/assistant', async (page, data, go) => {
  data.history = history(Array.from({ length: 20 }, (_, i) => ({ ...done, id: 'd' + i })), 21)
  await go()
  await page.locator('.todo-empty').waitFor()
  assert.equal(count(data, '/sessions/pending'), 1)
  data.summary = summary(row)
  data.pending = { ...pending, count: 2 }
  await refocus(page)
  await page.getByText(row.title).waitFor()
  await page.getByText(/2 个待核实事件/).waitFor()
  await page.getByRole('link', { name: '文件审核 1', exact: true }).waitFor()
  assert.equal(await badge(page, '/review').textContent(), '1')
  assert.equal(await badge(page, '/invoice/folder').textContent(), '2')
  assert.equal(await page.locator('.todo-h .si-badge').count(), 0)
  assert.equal(count(data, '/sessions/pending'), 2)
  assert.equal(count(data, '/invoice-folder/pending'), 2)
  data.summary = summary()
  data.pending = idle
  // 实际保持前台，无聚焦、路由切换或模拟时钟。
  await page.waitForTimeout(61000)
  await page.locator('.todo-empty').waitFor()
  assert.equal(await page.locator('.menu .count').count(), 0)
  assert.equal(count(data, '/sessions/pending'), 3)
  assert.equal(count(data, '/invoice-folder/pending'), 3)
  assert.equal(count(data, '/sessions/history') + count(data, '/waiting'), 0)
}))

test('队列：确认、异常分项，标书两步与首轮拦截不显示已完成，查看全部不混入普通历史', t => fixture(t, '/assistant', async (page, data, go) => {
  const rows = [blocked, bid, { ...bid, id: 'b2', title: '虚构补查', model_state: 'awaiting', queue_reason: 'bid_model' },
    { ...row, id: 'r2', title: '虚构异常', queue: 'exception', queue_reason: 'parse_failed' }, row,
    { ...row, id: 's2', title: '第六项', kind: 'session', queue_module: 'workbench' }]
  data.summary = summary(...rows)
  data.pending = pending
  data.history = history(rows)
  await go()
  const hub = page.locator('.hub-mid')
  await hub.getByText(bid.title, { exact: true }).waitFor()
  assert.equal(await hub.locator('.td').count(), 6)
  assert.match(await hub.innerText(), /条款提取待确认/)
  assert.match(await hub.innerText(), /模型补查待确认/)
  assert.match(await hub.innerText(), /发送前复检拦截/)
  assert.doesNotMatch(await hub.innerText(), /第六项|已完成/)
  assert.equal(await badge(page, '/bid').textContent(), '2')
  assert.equal(await badge(page, '/review').textContent(), '1')
  assert.equal(await hub.getByText('文件审核 2').getAttribute('href'), '/history?queue=exception&type=review')
  assert.equal(await hub.getByText('对话 1').getAttribute('href'), '/history?queue=waiting&type=chat')
  await hub.getByText('查看全部').click()
  const h = page.locator('.history-page')
  await h.getByText('第六项').waitFor()
  const last = () => data.calls.findLast(url => url.pathname.endsWith('/sessions/history')).searchParams
  assert.equal(last().get('queue'), 'pending')
  assert.match(await h.innerText(), /条款提取待确认/)
  assert.match(await h.innerText(), /发送前复检拦截/)
  assert.equal(await h.locator('.ti-trip:visible').count(), 0)
  data.history = history([done])
  await h.getByRole('textbox', { name: '按文件名搜索' }).press('Enter')
  await h.getByRole('alert').waitFor()
  assert.doesNotMatch(await h.innerText(), /普通历史已完成/)
  await h.getByText('取消待办筛选').click()
  await h.getByText(done.title).waitFor()
  assert.equal(last().has('queue'), false)
  await h.locator('.ti-trip:visible').waitFor()
  assert.match(await h.innerText(), /仅内网处理/)
}))

test('待办：刷新失败，快照带时间只读；单项重试不重复拉发票，事件链接直达', t => fixture(t, '/assistant', async (page, data, go) => {
  data.summary = summary(row)
  data.pending = pending
  await go()
  const hub = page.locator('.hub-mid')
  await hub.getByText(row.title).waitFor()
  data.summary = 503
  await refocus(page)
  await hub.getByRole('alert').waitFor()
  assert.match(await hub.innerText(), /上次更新.*\d\d:\d\d/)
  assert.equal(await hub.getByText('去确认').isDisabled(), true)
  assert.equal(await hub.locator('a[href*="queue="]').count(), 0)
  assert.equal(await hub.getByText('去核实').isEnabled(), true)
  data.summary = summary()
  await retry(hub)
  await hub.getByText(row.title).waitFor({ state: 'detached' })
  assert.equal(count(data, '/invoice-folder/pending'), 2)
  await hub.getByText('去核实').click()
  await page.waitForURL('**/invoice/folder?risk=e1')
}))

test('待办：旧账号两个晚到响应均不得污染新账号，未授权不读取发票', t => fixture(t, '/assistant', async (page, data, go) => {
  const old = Promise.withResolvers(), invoice = Promise.withResolvers()
  data.summary = old.promise
  data.pending = invoice.promise
  const requests = ['/sessions/pending', '/invoice-folder/pending'].map(path => page.waitForRequest(r => r.url().endsWith(path)))
  await go()
  await Promise.all(requests)
  await page.locator('.user').click()
  await page.getByRole('button', { name: '退出', exact: true }).click()
  await page.locator('input[aria-label="用户名"]').fill('second')
  data.user = { ...data.user, id: 'u2', username: 'second', permissions: ['use.assistant'] }
  data.summary = summary()
  await page.locator('input[aria-label="密码"]').fill('synthetic')
  await page.locator('.submit').click()
  await page.locator('.todo-empty').waitFor()
  const responses = ['/sessions/pending', '/invoice-folder/pending'].map(path => page.waitForResponse(r => r.url().endsWith(path)))
  old.resolve(summary(row))
  invoice.resolve(pending)
  await Promise.all(responses)
  await frame(page)
  assert.doesNotMatch(await page.locator('.hub-mid').innerText(), /虚构待办|发票查重待核实/)
  assert.equal(count(data, '/invoice-folder/pending'), 1)
  assert.equal(await page.locator('.menu .count').count(), 0)
}))

test('历史：本人处理后立即刷新；筛选、翻页失败与重试保留队列和模块', t => fixture(t, '/history?queue=exception&type=review', async (page, data, go) => {
  data.summary = summary(blocked, row)
  data.history = history([blocked], 21)
  await go()
  const h = page.locator('.history-page')
  await badge(page, '/review').waitFor()
  await h.getByText(blocked.title).waitFor()
  const box = h.getByRole('textbox', { name: '按文件名搜索' })
  await box.fill('虚构')
  await box.press('Enter')
  await h.locator('.btn-next').waitFor()
  data.history = 503
  await h.locator('.btn-next').click()
  await h.getByRole('alert').waitFor()
  data.history = history([blocked], 21)
  await retry(h)
  await h.getByRole('button', { name: '更多操作' }).click()
  const query = data.calls.findLast(url => url.pathname.endsWith('/sessions/history')).searchParams
  for (const [key, value] of Object.entries({ page: '2', queue: 'exception', type: 'review', q: '虚构' })) assert.equal(query.get(key), value)
  await page.getByRole('menuitem', { name: '删除' }).click()
  data.history = history()
  data.summary = summary()
  await page.locator('.el-message-box').getByRole('button', { name: '删除' }).click()
  await h.getByText('没有符合筛选条件的记录').waitFor()
  await badge(page, '/review').waitFor({ state: 'detached' })
}))

test('发票导航：登录、首页、授权入口、拒绝回退和 404 一致，不挂载无权页面', t => fixture(t, '/', async (page, data) => {
  const folder = '/invoice/folder', batch = '/invoice'
  const menu = page.locator('.menu a[href^="/invoice"]')
  const tabs = page.locator('[aria-label="发票管家分页"] a')
  const shell = page.locator('aside[aria-label="主导航"]')
  async function visit(path, target) {
    await page.goto(base + path)
    await shell.waitFor()
    assert.equal(new URL(page.url()).pathname, target)
  }
  for (const [permissions, home, label] of [
    [['use.invoice_folder'], folder, '企业发票夹'],
    [['content.invoice_audit'], folder, '企业发票夹'],
    [['use.export'], batch, '发票管家'],
    [['use.export', 'use.invoice_folder'], folder, '企业发票夹'],
    [['use.review', 'use.invoice_folder'], '/review', '文件审核'],
    [[], '/translate', '翻译'],
    [['use.review'], '/review', '文件审核'],
    [['use.bid'], '/bid', '标书初审'],
    [['use.translate', 'use.export'], '/translate', '翻译'],
    [['use.assistant', 'use.invoice_folder'], '/assistant', '工作台'],
    [['use.meeting', 'use.invoice_folder'], '/meeting', '会议纪要'],
  ]) {
    data.user.permissions = permissions
    data.calls.length = 0
    const own = permissions.includes('use.invoice_folder'), audit = permissions.includes('content.invoice_audit')
    const print = permissions.includes('use.export'), see = own || audit
    await visit('/', home)
    assert.deepEqual(await menu.evaluateAll(links => links.map(a => a.pathname)), see ? [folder] : print ? [batch] : [])
    await visit('/missing', '/missing')
    const back = page.locator('.not-found .actions button').first()
    assert.equal((await back.innerText()).trim(), '回到' + label)
    await back.click()
    await page.waitForURL(base + home)
    await page.keyboard.press('Control+k')
    await page.getByRole('textbox', { name: '搜索', exact: true }).fill('发票')
    await frame(page)
    const options = page.getByRole('option')
    assert.deepEqual(await options.allTextContents(), [
      ...(see ? ['企业发票夹'] : []), ...(print ? ['发票管家 · 批量识别与打印'] : []),
    ])
    if (see || print) {
      await options.last().click()
      await page.waitForURL(base + (print ? batch : folder))
    }
    await visit(batch, print ? batch : see ? folder : home)
    assert.equal(await page.getByRole('heading', { name: '发票管家', exact: true }).count(), Number(print))
    await visit(folder, see ? folder : home)
    assert.equal(await tabs.count(), see && print ? 2 : 0)
    if (see && print) {
      await tabs.first().click()
      await page.waitForURL(base + batch)
      await tabs.last().click()
      await page.waitForURL(base + folder)
    }
    assert.equal(await page.getByRole('button', { name: '核验一张发票', exact: true }).count(), Number(own))
    await page.locator('.user').click()
    await page.getByRole('button', { name: '退出', exact: true }).click()
    await page.locator('input[aria-label="用户名"]').fill('fixture')
    await page.locator('input[aria-label="密码"]').fill('synthetic')
    await page.locator('.submit').click()
    await shell.waitFor()
    assert.equal(new URL(page.url()).pathname, home)
    assert.equal(count(data, '/invoice/windows-client') > 0, print)
    assert.equal(count(data, '/invoice-folder/ledger') > 0, own)
    assert.equal(count(data, '/invoice-folder/audit/risks') > 0, audit)
    assert.equal(count(data, '/invoice-folder/risks') > 0, own)
    if (!see) assert.ok(!data.calls.some(url => url.pathname.includes('/invoice-folder/')))
    assert.ok(!data.calls.some(url => url.pathname.includes('/invoice-oa/')))
  }
}))

test('发票导航：优先保留站内返回地址，首次改密前不挂载；无权或无效去处回本人首页', t => fixture(t, '/invoice/folder?from=fixture#details', async (page, data, go) => {
  data.user.permissions = ['use.invoice_folder', 'use.review']
  data.user.must_change_password = true
  await go()
  await page.locator('input[name="new-password"]').fill('Synthetic1')
  await page.locator('input[name="confirm-password"]').fill('Synthetic1')
  assert.ok(!data.calls.some(url => url.pathname.includes('/invoice-folder/')))
  data.user.must_change_password = false
  await page.locator('.submit').click()
  await page.waitForURL(base + '/invoice/folder?from=fixture#details')
  await page.getByRole('heading', { name: '企业发票夹', exact: true }).waitFor()
  for (const [target, expected] of [['/invoice/folder?from=test', '/invoice/folder?from=test'], ['/missing', '/review'], ['/bid', '/review'], ['//else.invalid', '/review']]) {
    await page.goto(base + '/login?redirect=' + encodeURIComponent(target))
    await page.locator('aside[aria-label="主导航"]').waitFor()
    assert.equal(page.url(), base + expected)
  }
}))
