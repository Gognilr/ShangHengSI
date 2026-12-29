// 从生产构建进入设置路由。所有网络请求及桌面调用均由虚构环境接收。
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { chromium } = require(process.env.PLAYWRIGHT_CORE || 'playwright-core')
const dist = path.resolve(__dirname, '../dist')
const origin = 'https://assist-fixture.invalid'
const now = new Date().toISOString()
const users = [
  ['林夏', 'lin.xia', '财务部'], ['周宁', 'zhou.ning', '技术部'], ['江予', 'jiang.yu', '采购部'],
  ['高扬', 'gao.yang', '设备部'], ['苏禾', 'su.he', '项目部'], ['杨知', 'yang.zhi', '综合部'],
  ['陈远', 'chen.yuan', '行政部'],
].map(([display_name, username, department_name], i) => ({
  id: username, username, display_name, organization: { department_name, company_name: '虚构公司' },
  status: 'active', is_online: i < 6, active_clients: [], last_active_at: now,
}))
const devices = [
  [0, 'FIN-LAPTOP', 22], [0, 'CASHIER-01', 21, 'locked'], [1, 'DESIGN-01', 23],
  [1, 'CAD-02', 24], [2, 'BUY-03', 25], [3, 'MAINT-02', 26, 'locked'], [4, 'PMO-01', 27, 'busy'],
].map(([i, device_name, n, assist_status = 'available']) => {
  const ip = '192.0.2.' + n
  users[i].active_clients.push({ session_id: 'login-' + n, kind: 'windows', device_name, ip, last_heartbeat_at: now })
  return { user_id: users[i].id, display_name: users[i].display_name, username: users[i].username,
    device_session_id: 'device-' + n, device_name, ip, assist_status, can_assist: assist_status === 'available',
    is_self_device: false, reported_at: now, unavailable_reason: assist_status === 'locked' ? '终端已锁屏' : null }
})
users[5].active_clients.push({ session_id: 'login-web', kind: 'web', ip: '192.0.2.28', last_heartbeat_at: now })

async function setup(browser, desktop = true, dark = false) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' })
  const state = { page, devices, status: 200, posts: [], errors: [], directoryReads: 0 }
  page.setDefaultTimeout(5000)
  page.on('console', msg => {
    if (msg.type() === 'error' && !msg.text().startsWith('Failed to load resource:')) state.errors.push(msg.text())
  })
  page.on('pageerror', e => state.errors.push(e.message))
  await page.addInitScript(({ desktop, dark }) => {
    localStorage.setItem('si.appearance', JSON.stringify({ shell: dark ? 'night' : 'light', fs: dark ? 'xl' : 'md', fx: dark ? 'off' : 'full' }))
    window.confirms = []
    if (desktop) window.__TAURI_INTERNALS__ = { invoke: async (cmd, args) => {
      if (cmd === 'desktop_get_app_info') return { updatesDisabled: true }
      if (cmd === 'desktop_assist_status') return { supported: true, componentReady: true }
      if (cmd === 'desktop_assist_confirm_invite') {
        window.confirms.push(args)
        return { confirmToken: 'fixture' }
      }
      return null
    } }
  }, { desktop, dark })
  await page.route('**/*', route => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.origin !== origin) { state.errors.push(url.origin); return route.abort() }
    if (!url.pathname.startsWith('/api/v1/')) {
      const file = path.resolve(dist, request.resourceType() === 'document' ? 'index.html' : '.' + url.pathname)
      return file.startsWith(dist + path.sep) && fs.existsSync(file) ? route.fulfill({ path: file }) : route.abort()
    }
    const p = url.pathname.slice(7)
    let json = { items: [] }
    if (p === '/auth/me') json = { user: { id: 'admin', username: 'admin', display_name: '王磊',
      roles: [], permissions: ['sys.accounts'], must_change_password: false }, alerts: [], csrf_token: 'fixture' }
    if (p === '/auth/announcements/next') return route.fulfill({ body: 'null', contentType: 'application/json' })
    if (p === '/admin/users') { state.directoryReads++; json = { items: users } }
    if (p === '/assist/devices') {
      if (state.hold) {
        const hold = state.hold
        state.hold = null
        return hold(route)
      }
      if (state.status !== 200) return route.fulfill({ status: state.status, json: { code: 'FIXTURE', message: '协助接口错误' } })
      const ip = url.searchParams.get('ip')
      json = { items: state.devices.filter(d => !ip || d.ip === ip) }
    }
    if (p === '/assist/sessions') {
      state.posts.push(request.postDataJSON())
      json = { id: 'invitation', status: 'pending', target_device_name: 'CAD-02', requested_mode: 'view_only' }
    }
    return route.fulfill({ json })
  })
  await page.goto(origin + '/settings/online-users')
  await page.locator('.online-panel').getByText('林夏', { exact: true }).first().waitFor()
  return state
}

const button = (el, name) => el.getByRole('button', { name, exact: true })
test('电脑名和 IP 只匹配对应终端，多机先选择再确认', async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN })
  try {
    const state = await setup(browser)
    const { page } = state
    const panel = page.locator('.online-panel')
    const search = panel.locator('input').first()
    for (const input of ['CASHIER-01', '192.0.2.21']) {
      await search.fill(input)
      await panel.getByText('CASHIER-01', { exact: true }).waitFor()
      assert.equal(await panel.getByText('FIN-LAPTOP').count(), 0)
      await button(panel, '查看详情').click()
      const details = page.getByRole('dialog')
      await details.getByText('终端已锁屏').waitFor()
      assert.equal(await details.getByRole('button', { name: /发起协助|发送邀请/ }).count(), 0)
      await page.keyboard.press('Escape')
      await details.waitFor({ state: 'hidden' })
    }
    await search.fill('')
    await panel.getByText('FIN-LAPTOP', { exact: true }).waitFor()
    await panel.getByText(/6 人在线，3 人可协助（共 4 台电脑）/).waitFor()
    await search.fill('技术部')
    await button(panel, '选择电脑').click()
    const send = button(page, '发送邀请')
    await send.waitFor()
    assert.equal(await send.isDisabled(), true)
    await page.getByRole('radio', { name: /CAD-02/ }).check()
    await send.click()
    await button(page, '撤回邀请').waitFor()
    assert.deepEqual(await page.evaluate(() => window.confirms.map(x => x.targetDeviceSessionId)), ['device-24'])
    assert.deepEqual(state.posts.map(x => x.target_device_session_id), ['device-24'])
    assert.equal(state.posts[0].requested_mode, 'view_only')
    assert.deepEqual(state.errors, [])
  } finally { await browser.close() }
})

test('同名电脑换会话或锁屏，刷新后不改选、不发送', async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN })
  try {
    const state = await setup(browser)
    const { page } = state
    const panel = page.locator('.online-panel')
    await button(panel, '离线 1').click()
    await panel.getByText('陈远', { exact: true }).waitFor()
    assert.equal(await button(panel, '发起协助').count(), 0)
    await button(panel, '在线 6').click()
    state.devices = devices.map(d => d.device_name === 'FIN-LAPTOP' ? { ...d, is_self_device: true } : d)
    await button(panel, '刷新').click()
    await panel.getByText('当前本机').waitFor()
    for (const name of ['林夏', '杨知']) {
      const row = panel.locator('.person-row').filter({ hasText: name })
      assert.equal(await button(row, '查看详情').count(), 1)
    }
    await button(page, '发起协助').click()
    const send = button(page, '发送邀请')
    await send.waitFor()
    assert.equal(await send.isEnabled(), true)
    state.devices = devices.map(d => d.device_name === 'BUY-03' ? { ...d, device_session_id: 'replacement' } : d)
    await send.click()
    await page.getByRole('dialog').getByText(/会话已变化/).waitFor()
    assert.equal(await send.isDisabled(), true)
    await page.getByRole('radio', { name: /BUY-03/ }).check()
    state.devices = state.devices.map(d => d.device_name === 'BUY-03'
      ? { ...d, assist_status: 'locked', can_assist: false, unavailable_reason: '终端已锁屏' } : d)
    await send.click()
    await page.getByRole('dialog').getByText(/终端已锁屏/).first().waitFor()
    assert.equal(await send.isDisabled(), true)
    await button(page, '取消').click()
    await page.getByRole('dialog').waitFor({ state: 'hidden' })
    await panel.locator('.person-row').filter({ hasText: '周宁' }).getByRole('button', { name: '选择电脑' }).click()
    await page.getByRole('radio', { name: /CAD-02/ }).check()
    state.devices = state.devices.filter(d => d.device_name !== 'CAD-02')
    await send.click()
    await page.getByRole('dialog').getByText(/电脑已离线/).waitFor()
    assert.equal(await send.isDisabled(), true)
    assert.equal(await page.getByRole('radio', { name: /DESIGN-01/ }).isChecked(), false)
    assert.deepEqual(await page.evaluate(() => window.confirms), [])
    assert.deepEqual(state.posts, [])
    assert.deepEqual(state.errors, [])
  } finally { await browser.close() }
})

test('协助失败独立重试，403 与浏览器均只查目录或终端', { timeout: 20000 }, async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN })
  try {
    const state = await setup(browser, false, true)
    const { page } = state
    const panel = page.locator('.online-panel')
    assert.equal(await panel.getByRole('button', { name: /选择电脑|发起协助/ }).count(), 0)
    state.status = 503
    await button(panel, '刷新').click()
    const retry = button(panel, '重试协助状态')
    await retry.waitFor()
    await panel.getByText('FIN-LAPTOP', { exact: true }).waitFor()
    const reads = state.directoryReads
    // 局部重试慢于后发的整页刷新。旧的成功结果不得恢复 403 已隐藏的信息。
    const held = Promise.withResolvers()
    state.hold = route => held.resolve(route)
    await retry.click()
    const delayed = await held.promise
    assert.equal(state.directoryReads, reads)
    state.status = 403
    await button(panel, '刷新').click()
    await retry.waitFor({ state: 'hidden' })
    const received = page.waitForResponse(r => r.url().endsWith('/assist/devices') && r.status() === 200)
    await delayed.fulfill({ json: { items: devices } })
    await (await received).finished()
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
    await panel.getByText('杨知', { exact: true }).waitFor()
    assert.equal(await panel.getByText(/可协助/).count(), 0)
    assert.deepEqual(state.posts, [])
    assert.deepEqual(state.errors, [])
  } finally { await browser.close() }
})

async function screenshot(page, name, height) {
  if (!process.env.RA2_SCREENSHOTS) return
  const folder = process.env.RA2_SCREENSHOTS
  fs.mkdirSync(folder, { recursive: true })
  await page.evaluate(() => document.fonts.ready)
  await page.waitForTimeout(550)
  const clip = height ? { x: page.viewportSize().width - 1024, y: 0, width: 1024, height } : undefined
  await page.screenshot({ path: path.join(folder, name + '.png'), clip })
}

test('原设置容器中的在线人员与选机抽屉', { skip: !process.env.RA2_SCREENSHOTS }, async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN })
  try {
    for (const dark of [false, true]) {
      const state = await setup(browser, true, dark)
      const { page } = state
      const panel = page.locator('.online-panel')
      const search = panel.locator('input').first()
      for (const width of [1440, 1366, 1280]) {
        await page.setViewportSize({ width, height: width === 1280 ? 720 : 834 })
        await page.evaluate(() => document.fonts.ready)
        const fits = await page.locator('.settings-content, .online-panel, .person-row, .terminal')
          .evaluateAll(nodes => nodes.every(e => e.scrollWidth <= e.clientWidth + 1))
        assert.ok(fits)
        const columns = await page.locator('.terminal').evaluateAll(nodes =>
          nodes.map(n => [...n.children].map(cell => Math.round(cell.getBoundingClientRect().x))))
        assert.ok(columns.every(c => c.every((x, i) => x === columns[0][i])))
        if (width === 1440 && !dark) await screenshot(page, '01-list', 747)
        if (width === 1280 && dark) await screenshot(page, '01-compact')
        if (width === 1366) continue
        await search.focus()
        await page.keyboard.press('Tab')
        assert.ok(await panel.locator('button:focus-visible').count())
        await panel.getByRole('button', { name: '选择电脑' }).first().click()
        await page.locator('textarea').fill('一起检查打印设置，解决报销单右侧内容打印不全的问题。')
        await page.locator('textarea').blur()
        if (width === 1440 && !dark) await screenshot(page, '02-invite', 834)
        if (width === 1280 && dark) await screenshot(page, '02-compact')
        await button(page, '取消').click()
        await page.getByRole('dialog').waitFor({ state: 'hidden' })
      }
      await search.fill('未匹配人员')
      await panel.getByText('当前筛选下暂无人员').waitFor()
      await search.fill('')
      state.status = 503
      await button(panel, '刷新').click()
      await button(panel, '重试协助状态').waitFor()
      if (dark) await screenshot(page, '01-retry')
      assert.deepEqual(state.errors, [])
      await page.close()
    }
  } finally { await browser.close() }
})
