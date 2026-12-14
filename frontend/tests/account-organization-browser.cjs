// 正式构建的设置页，虚构身份和 API。只加载构建文件，不连接真实服务器。
const test = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const fs = require('node:fs')
const { chromium } = require('playwright-core')
const dist = path.resolve(__dirname, '../dist')
const origin = 'https://account-fixture.invalid'
const shots = process.env.ORG_SCREENSHOTS
if (shots) fs.mkdirSync(shots, { recursive: true })

async function run(browser, width, shell) {
  const ctx = await browser.newContext({ viewport: { width, height: width === 1366 ? 768 : 900 }, serviceWorkers: 'block' })
  const page = await ctx.newPage()
  page.setDefaultTimeout(6000)
  await page.addInitScript(shell => localStorage.setItem('si.appearance', JSON.stringify({ shell, fs: 'md', fx: 'off' })), shell)
  const errors = [], requests = [], writes = []
  page.on('pageerror', e => errors.push(e.message))
  page.on('console', m => { if (m.type() === 'error' && !m.text().includes('503')) errors.push(m.text()) })
  const full = width === 1366 && shell === 'light'
  const companies = [
    { id: 'a', name: '虚构甲公司', enabled: true, departments: [{ id: 'a1', name: '财务部', enabled: true }] },
    { id: 'b', name: '虚构乙公司', enabled: true, departments: [{ id: 'b1', name: '财务部', enabled: true }] },
  ]
  const assignment = c => ({ company_id: c.id, company_name: c.name, department_id: c.departments[0].id,
    department_name: c.departments[0].name, enabled: true })
  const users = [
    { id: 'admin', username: 'admin', display_name: '演示管理员', organization: assignment(companies[0]), role_ids: [1, 2] },
    { id: 'staff', username: 'lin', display_name: '演示职员', organization: null, role_ids: [1] },
  ].map(u => ({ ...u, status: 'active', online: 1, last_login_at: null }))
  const roles = [{ id: 1, name: '普通用户', builtin: 'user' }, { id: 2, name: '系统管理员', builtin: 'sys_admin' }]
  let fail = full, admin = true
  await ctx.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url())
    if (url.origin !== origin) { errors.push('站外请求'); return route.abort() }
    if (!url.pathname.startsWith('/api/v1/')) {
      const file = path.resolve(dist, req.resourceType() === 'document' ? 'index.html' : '.' + decodeURIComponent(url.pathname))
      return file.startsWith(dist + path.sep) && fs.existsSync(file) ? route.fulfill({ path: file }) : route.fulfill({ status: 404 })
    }
    const p = url.pathname.slice('/api/v1'.length)
    const user = admin ? users[0] : users[1]
    requests.push(p)
    let json = { items: [] }
    if (req.method() !== 'GET') {
      if (req.headers()['x-csrf-token'] !== 'mock') errors.push('未带 CSRF')
      const data = req.postDataJSON()
      if (p.startsWith('/admin/users')) {
        const { organization: org } = data
        const c = companies.find(x => x.id === org?.company_id)
        if (!c?.departments.some(d => d.id === org?.department_id)) errors.push('归属错配')
        writes.push({ org, keys: Object.keys(data) })
        if (p.endsWith('/staff')) users[1].organization = assignment(c)
        else if (p === '/admin/users') users.push({ ...users[1], id: 'new', username: data.username,
          display_name: data.display_name, organization: assignment(c) })
        else errors.push('意外写入')
      } else if (p === '/admin/organization/companies') {
        json = { id: 'c', name: data.name, enabled: true }
        companies.push({ ...json, departments: [] })
      } else if (p === '/admin/organization/companies/c/departments') {
        json = { id: 'c1', name: data.name, enabled: true }
        companies.find(c => c.id === 'c').departments.push(json)
      } else if (p === '/admin/organization/departments/c1') {
        json = Object.assign(companies.find(c => c.id === 'c').departments[0], data)
      } else errors.push(p)
    } else if (p === '/auth/me') {
      json = { user: { id: user.id, username: user.username, display_name: user.display_name, roles: admin ? ['普通用户', '系统管理员'] : ['普通用户'],
        permissions: admin ? ['sys.accounts'] : ['use.review'], must_change_password: false },
        organization: user.organization, version: 'fixture', alerts: [], csrf_token: 'mock' }
    } else if (p === '/auth/sessions') json = []
    else if (p === '/auth/announcements/next') return route.fulfill({ contentType: 'application/json', body: 'null' })
    else if (p === '/auth/release-notes') json = { user_id: user.id, server_version: 'fixture', items: [], pending_version: null }
    else if (p === '/admin/users') json = { items: users }
    else if (p === '/admin/roles') json = { items: roles, permissions: [] }
    else if (p === '/admin/organization') {
      if (fail) {
        fail = false
        await new Promise(resolve => setTimeout(resolve, 350))
        return route.fulfill({ status: 503, json: { code: 'TEST', message: '名录暂不可用' } })
      }
      json = companies
    }
    return route.fulfill({ json })
  })
  const shot = async name => {
    await page.evaluate(() => document.fonts.ready)
    if (shots) await page.screenshot({ path: path.join(shots, shell + '-' + width + '-' + name + '.png') })
    assert.equal(await page.evaluate(() => ['html', '.settings-content', '.el-dialog', '.el-drawer__body']
      .some(s => { const el = document.querySelector(s); return el && el.scrollWidth > el.clientWidth + 2 })), false)
  }
  const button = (area, name) => area.getByRole('button', { name, exact: true })
  const choose = async (area, i, name) => {
    await area.locator('.el-select').nth(i).click()
    await page.locator('.el-select-dropdown:visible').getByText(name, { exact: true }).click()
  }
  const dialog = page.locator('.el-dialog:visible')
  const edit = () => button(page.locator('.urow').filter({ hasText: '演示职员' }), '编辑账号').click()
  try {
    await page.goto(origin + '/settings/users')
    if (full) {
      await page.locator('.users-page .skel').waitFor()
      await page.getByText(/名录暂不可用/).waitFor()
      await button(page, '重新加载').click()
    }
    await button(page, '待分配 1 人').waitFor()
    await shot('list')
    await button(page, '公司与部门').click()
    const drawer = page.locator('.directory')
    await drawer.getByText('财务部', { exact: true }).waitFor()
    await shot('directory')
    if (full) {
      const box = page.locator('.el-message-box:visible')
      for (const [op, name] of [['新增公司', '虚构丙公司'], ['新增部门', '材料部'], ['更名', '供应部']]) {
        await button(drawer, op).click()
        await box.locator('input').fill(name)
        await button(box, '保存').click()
        await drawer.getByText(name, { exact: true }).first().waitFor()
      }
      await button(drawer, '停用').click()
      await button(box, '停用').click()
      await drawer.getByText('已停用', { exact: true }).waitFor()
    }
    await page.keyboard.press('Escape')
    await drawer.waitFor({ state: 'hidden' })
    await button(page, '待分配 1 人').click()
    assert.equal(await page.locator('.urow').count(), 1)
    await edit()
    await choose(dialog, 0, '虚构甲公司')
    await choose(dialog, 1, '财务部')
    await button(dialog, '确定').click()
    await page.getByText('lin · 虚构甲公司 / 财务部', { exact: true }).waitFor()
    await edit()
    await choose(dialog, 0, '虚构乙公司')
    await button(dialog, '确定').click()
    await dialog.getByText('请选择所属部门').waitFor()
    assert.equal(writes.length, 1)
    await choose(dialog, 1, '财务部')
    await dialog.getByText(/虚构甲公司.*→.*虚构乙公司/).waitFor()
    await dialog.getByText('请选择所属部门').waitFor({ state: 'hidden' })
    await page.keyboard.press('Tab')
    await shot('transfer')
    await button(dialog, '确定').click()
    await page.getByText('lin · 虚构乙公司 / 财务部', { exact: true }).waitFor()
    assert.deepEqual(writes, [
      { org: { company_id: 'a', department_id: 'a1', previous_department_id: null }, keys: ['organization'] },
      { org: { company_id: 'b', department_id: 'b1', previous_department_id: 'a1' }, keys: ['organization'] },
    ])
    const filters = page.locator('.filters')
    await choose(filters, 0, '虚构乙公司')
    await choose(filters, 1, '财务部')
    assert.equal(await page.locator('.urow').count(), 1)
    await filters.locator('input').first().fill('admin')
    await button(page, '清空筛选').click()
    if (full) {
      await button(page, '新增账号').click()
      const field = label => dialog.locator('.el-form-item').filter({ hasText: label }).locator('input').first()
      await field('用户名').fill('demo')
      await field('显示名').fill('新增人员')
      await field('初始密码').fill('Sample1234')
      await choose(dialog, 0, '虚构乙公司')
      await choose(dialog, 1, '财务部')
      await button(dialog, '确定').click()
      await page.getByText('demo · 虚构乙公司 / 财务部', { exact: true }).waitFor()
      assert.deepEqual(writes[2].org, { company_id: 'b', department_id: 'b1' })
    }
    admin = false
    requests.length = 0
    await page.goto(origin + '/settings/users')
    await page.waitForURL('**/settings/personal')
    await page.getByText('虚构乙公司', { exact: true }).waitFor()
    assert.equal(await button(page, '编辑账号').count(), 0)
    assert.equal(requests.some(p => p.startsWith('/admin/')), false)
    await page.getByText('虚构乙公司', { exact: true }).evaluate(el => el.scrollIntoView({ block: 'center' }))
    await shot('personal')
    if (full) {
      // 模拟初装，只有一名尚未分配的管理员。不能因没有公司而无法进入名录。
      admin = true
      companies.length = 0
      users.length = 1
      users[0].organization = null
      await page.goto(origin + '/settings/users')
      await page.getByText(/请先在“公司与部门”/).waitFor()
      assert.equal(await button(page, '新增账号').isDisabled(), true)
      await button(page, '公司与部门').press('Enter')
      await drawer.getByText('请先新增公司。').waitFor()
      const box = page.locator('.el-message-box:visible')
      for (const [op, name] of [['新增公司', '首家公司'], ['新增部门', '首个部门']]) {
        await button(drawer, op).click()
        await box.locator('input').fill(name)
        await button(box, '保存').click()
        await drawer.getByText(name, { exact: true }).first().waitFor()
      }
      await page.keyboard.press('Escape')
      await drawer.waitFor({ state: 'hidden' })
      assert.equal(await button(page, '新增账号').isEnabled(), true)
    }
    assert.deepEqual(errors, [])
  } catch (e) {
    if (shots) await page.screenshot({ path: path.join(shots, 'failure.png') })
    throw e
  } finally { await ctx.close() }
}

test('账号归属：名录、联动补录、跨公司调岗、筛选、个人只读', async t => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN, headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] })
  try {
    for (const width of [1366, 1440]) for (const shell of ['light', 'night']) {
      await t.test(width + ' ' + shell, () => run(browser, width, shell))
    }
  } finally { await browser.close() }
})
