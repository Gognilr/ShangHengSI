// 仅加载生产构建；所有接口由虚构数据响应，不访问服务器。
const { test } = require('node:test')
const assert = require('node:assert/strict')
const { chromium } = require('playwright-core')
const path = require('node:path')
const dist = path.resolve(__dirname, '../dist')
const base = 'https://workbench.invalid'
const row = { id: 't1', kind: 'review', status: 'awaiting_confirm', title: '虚构待办', last_activity_at: '2026-12-11T15:30:00Z' }
const emptySearch = { bids: [], sessions: [], findings: [], reviews: [] }
const history = (items = [], total = items.length) => ({ items, total, page_size: 20 })
const pending = { count: 1, first_event_id: 'e1' }
const idle = { count: 0, first_event_id: null }

async function fixture(t, route, run) {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN, args: ['--no-sandbox'] })
  t.after(() => browser.close())
  const page = await browser.newPage({ viewport: { width: Number(process.env.WIDTH || 1366), height: 800 }, reducedMotion: 'reduce', serviceWorkers: 'block' })
  page.setDefaultTimeout(4500)
  await page.addInitScript(shell => localStorage.setItem('si.appearance', JSON.stringify({ shell, fx: 'off', fs: 'md' })), process.env.SHELL_THEME || 'light')
  const errors = []
  page.on('pageerror', () => errors.push('脚本异常'))
  page.on('console', msg => { if (msg.type() === 'error' && !msg.text().includes('503')) errors.push('控制台报错') })
  const data = { history: history(), pending: idle, stats: { masked: 2, blocked: 1, calls: 1 }, search: emptySearch }
  await page.route('**/*', async r => {
    const url = new URL(r.request().url()), p = url.pathname
    if (url.origin !== base) { errors.push('非模拟请求'); return r.abort() }
    if (!p.startsWith('/api/v1/')) {
      const file = path.resolve(dist, r.request().resourceType() === 'document' ? 'index.html' : '.' + p)
      return file.startsWith(dist + path.sep) ? r.fulfill({ path: file }) : r.abort()
    }
    let json = { items: [], total: 0 }
    if (p.endsWith('/auth/me')) json = { user: { id: 'u1', username: 'fixture', roles: [], permissions: ['use.assistant', 'use.review', 'use.invoice_folder'] }, alerts: [], csrf_token: 'test' }
    else if (p.endsWith('/announcements/next')) json = null
    else if (p.endsWith('/waiting')) json = { review: 1, workbench: 0, bid: 0, meeting: 0, translate: 0 }
    else if (p.endsWith('/assistant/sessions/history')) json = await data.history
    else if (p.endsWith('/invoice-folder/pending')) json = await data.pending
    else if (p.endsWith('/assistant/sessions/stats')) json = await data.stats
    else if (p.endsWith('/search')) json = typeof data.search === 'function' ? await data.search() : data.search
    return json === 503 ? r.fulfill({ status: 503, json: { message: '服务暂不可用' } }) : r.fulfill({ json })
  })
  await run(page, data, () => page.goto(base + route))
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false)
  assert.deepEqual(errors, [])
}
const retry = region => region.getByRole('button', { name: /重试/ }).click()

test('工作台：分项读取，失败不报清空，单项重试恢复，统计不阻塞业务', t => fixture(t, '/assistant', async (page, data, go) => {
  const hub = page.locator('.hub-mid')
  data.history = 503
  data.pending = pending
  const stats = Promise.withResolvers()
  data.stats = stats.promise
  await go()
  await hub.getByText('发票查重待核实').waitFor()
  await hub.getByRole('alert').waitFor()
  stats.resolve(503)
  data.history = history([row])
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
  data.history = 503
  await go()
  await hub.getByRole('alert').waitFor()
  assert.equal(await hub.locator('.todo-empty').count(), 0)
  data.history = history()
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
