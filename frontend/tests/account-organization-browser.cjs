// 正式前端构建 + 虚构身份和 API；所有请求由浏览器路由拦截，不连接真实服务。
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
  const full = width === 1366 && shell === 'light'
  const example = width === 1440 && shell === 'light'
  const ctx = await browser.newContext({ viewport: { width, height: width === 1024 ? 640 : (width === 1366 ? 768 : 900) }, serviceWorkers: 'block' })
  const page = await ctx.newPage()
  page.setDefaultTimeout(7500)
  await page.addInitScript(({ shell, fs }) => localStorage.setItem('si.appearance', JSON.stringify({ shell, fs, fx: 'off' })),
    { shell, fs: width === 1024 ? 'xl' : 'md' })
  const errors = [], requests = [], writes = []
  page.on('pageerror', e => errors.push(e.message))
  page.on('console', m => { if (m.type() === 'error' && !/\b(?:409|503)\b/.test(m.text())) errors.push(m.text()) })
  const dept = (id, name, enabled = true) => ({ id, name, enabled, user_count: 0 })
  const companies = [
    { id: 'a', name: '示例甲公司', enabled: true, departments: [dept('a1', '财务部'), dept('a2', '采购部')] },
    { id: 'b', name: '示例乙公司', enabled: true, departments: [dept('b1', '财务部'), dept('b2', '采购与供应协调组', false)] },
  ]
  const assignment = (c, d = c.departments[0]) => ({ company_id: c.id, company_name: c.name, department_id: d.id,
    department_name: d.name, enabled: c.enabled && d.enabled })
  const users = [
    { id: 'admin', username: 'admin', display_name: '演示管理员', organization: assignment(companies[0]), role_ids: [1, 2] },
    { id: 'staff', username: 'lin', display_name: '演示职员', organization: null, role_ids: [1] },
    { id: 'other', username: 'zhou', display_name: '演示协作员', organization: assignment(companies[1], companies[1].departments[1]), role_ids: [1] },
  ].map(u => ({ ...u, status: 'active', online: 1, last_login_at: '2026-12-11T02:00:00Z', last_login_ip: '192.0.2.18' }))
  const roles = [{ id: 1, name: '普通用户', builtin: 'user' }, { id: 2, name: '系统管理员', builtin: 'sys_admin' }]
  let failDirectory = full, conflictOnce = false, admin = true
  await ctx.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url())
    if (url.origin !== origin) { errors.push('站外请求'); return route.abort() }
    if (!url.pathname.startsWith('/api/v1/')) {
      const file = path.resolve(dist, req.resourceType() === 'document' ? 'index.html' : '.' + decodeURIComponent(url.pathname))
      return file.startsWith(dist + path.sep) && fs.existsSync(file) ? route.fulfill({ path: file }) : route.fulfill({ status: 404 })
    }
    const op = url.pathname.slice('/api/v1'.length)
    const user = admin ? users[0] : users[1]
    requests.push(op)
    let json = { items: [] }
    if (req.method() !== 'GET') {
      if (req.headers()['x-csrf-token'] !== 'mock') errors.push('未带 CSRF')
      const data = req.postDataJSON()
      if (op.startsWith('/admin/users')) {
        const { organization: org } = data
        const c = companies.find(x => x.id === org?.company_id)
        const d = c?.departments.find(x => x.id === org?.department_id)
        if (!d?.enabled || !c.enabled) { errors.push('归属错配或已停用'); return route.fulfill({ status: 422, json: { code: 'ORG_MISMATCH' } }) }
        if (op.endsWith('/staff')) {
          if (conflictOnce) {
            conflictOnce = false
            users[1].organization = assignment(companies[1], companies[1].departments[1])
            return route.fulfill({ status: 409, json: { code: 'ORG_CHANGED', message: '人员归属已发生变化，请刷新后再编辑' } })
          }
          if (org.previous_department_id !== (users[1].organization?.department_id ?? null)) errors.push('旧部门并发令牌不正确')
          users[1].organization = assignment(c, d)
          if (data.display_name) users[1].display_name = data.display_name
          json = users[1]
        } else if (op === '/admin/users') {
          json = { ...users[1], id: 'new', username: data.username, display_name: data.display_name, organization: assignment(c, d) }
          users.push(json)
        } else errors.push('意外写入')
        writes.push({ org, keys: Object.keys(data) })
      } else if (op === '/admin/organization/companies') {
        json = { id: 'c', name: data.name, enabled: true, user_count: 0 }
        companies.push({ ...json, departments: [] })
      } else if (op === '/admin/organization/companies/c/departments') {
        json = dept('c1', data.name)
        companies.find(c => c.id === 'c').departments.push(json)
      } else if (op === '/admin/organization/departments/c1') {
        json = Object.assign(companies.find(c => c.id === 'c').departments[0], data)
      } else errors.push(op)
    } else if (op === '/auth/me') {
      json = { user: { id: user.id, username: user.username, display_name: user.display_name, roles: admin ? ['普通用户', '系统管理员'] : ['普通用户'],
        permissions: admin ? ['sys.accounts'] : ['use.review'], must_change_password: false },
        organization: user.organization, version: 'fixture', alerts: [], csrf_token: 'mock' }
    } else if (op === '/auth/sessions') json = []
    else if (op === '/auth/announcements/next') return route.fulfill({ contentType: 'application/json', body: 'null' })
    else if (op === '/auth/release-notes') json = { user_id: user.id, server_version: 'fixture', items: [], pending_version: null }
    else if (op === '/admin/users') json = { items: users }
    else if (op === '/admin/roles') json = { items: roles, permissions: [] }
    else if (op === '/admin/organization') {
      if (failDirectory) {
        failDirectory = false
        await new Promise(resolve => setTimeout(resolve, 350))
        return route.fulfill({ status: 503, json: { code: 'TEST', message: '名录暂不可用' } })
      }
      json = companies.map(c => ({ ...c, user_count: users.filter(u => u.organization?.company_id === c.id).length,
        departments: c.departments.map(d => ({ ...d, user_count: users.filter(u => u.organization?.department_id === d.id).length })) }))
    }
    return route.fulfill({ json })
  })

  const shot = async name => {
    await page.evaluate(() => document.fonts.ready)
    if (shots && name && (example || (width === 1024 && name === '04-窄窗深色'))) {
      await page.locator('.el-message').first().waitFor({ state: 'hidden' })
      await page.screenshot({ path: path.join(shots, name + '.png'), animations: 'disabled' })
    }
    const overflow = await page.evaluate(() => ['html', '.settings-content', '.el-drawer__body'].filter(s => {
      const el = Array.from(document.querySelectorAll(s)).find(el => el.clientWidth > 0)
      return el && el.scrollWidth > el.clientWidth + 2
    }))
    assert.deepEqual(overflow, [], '页面不应横向滚动')
  }
  const button = (area, name) => area.getByRole('button', { name, exact: true })
  const tab = name => page.getByRole('tab', { name, exact: true })
  const choose = async (area, i, name) => {
    await area.locator('.el-select').nth(i).click()
    await page.locator('.el-select-dropdown:visible').getByText(name, { exact: true }).click()
  }
  const panel = page.locator('.el-drawer:visible')
  const directory = page.locator('.directory')
  const filters = page.locator('.filters')
  const search = page.getByRole('textbox', { name: '搜索账号' })
  const staff = page.locator('.urow').filter({ hasText: 'lin' })
  const edit = () => button(staff, '编辑账号').click()
  const field = label => panel.locator('.el-form-item').filter({ hasText: label }).locator('input').first()
  const more = area => button(area, '更多操作').click()
  const menu = name => page.getByRole('menuitem', { name, exact: true })
  const addName = async (op, name) => {
    await button(directory, op).click()
    const entry = directory.locator('.name-editor')
    await entry.locator('input').fill(name)
    await button(entry, '保存').click()
    await directory.getByText(name, { exact: true }).first().waitFor()
  }

  try {
    await page.goto(origin + '/settings/users')
    if (full) {
      await page.locator('.users-page .skel').first().waitFor()
      await page.getByText(/名录暂不可用/).waitFor()
      await button(page, '重新加载').click()
    }
    await button(page, '待分配 1 人').waitFor()
    await page.getByText('归属已停用', { exact: true }).waitFor()
    if (width === 1024) {
      await button(page, '展开侧栏').click()
      assert.ok(await page.locator('.users-page').evaluate(el => el.clientWidth <= 580), '窄窗应走紧凑布局')
    }
    assert.equal(await page.getByRole('columnheader', { name: '公司 / 部门' }).count(), 1)
    await page.locator('.urow').filter({ hasText: '演示管理员' }).getByText('系统管理员', { exact: true }).waitFor()
    await shot(width === 1024 ? '04-窄窗深色' : '01-人员账号')
    await button(page, '查看账号详情：演示协作员').press('Enter')
    await panel.getByText('192.0.2.18', { exact: true }).waitFor()
    await panel.getByText('2026-12-11 10:00:00', { exact: true }).waitFor()
    await panel.getByText('归属已停用，不等于账号已停用。', { exact: true }).waitFor()
    await page.keyboard.press('Escape')
    await panel.waitFor({ state: 'hidden' })

    await search.fill('lin')
    await tab('公司与部门').click()
    await directory.getByText('采购部', { exact: true }).waitFor()
    await shot('03-公司与部门')
    await button(directory, '查看 财务部 的 1 个账号').click()
    await page.locator('.urow').filter({ hasText: '演示管理员' }).waitFor()
    assert.equal(await page.locator('.urow').count(), 1)
    assert.equal(await search.inputValue(), '')
    await button(page, '返回名录').click()
    await directory.getByText('采购部', { exact: true }).waitFor()
    if (full) {
      await addName('新增公司', '示例丙公司')
      await addName('新增部门', '材料部')
      const deptRow = name => directory.locator('.dept').filter({ hasText: name })
      await more(deptRow('材料部'))
      await menu('修改部门名称').click()
      await directory.locator('.name-editor input').fill('供应部')
      await button(directory.locator('.name-editor'), '保存').click()
      await deptRow('供应部').waitFor()
      await more(deptRow('供应部'))
      await menu('停用部门').click()
      await page.getByText(/已有账号仍可按原状态登录/).waitFor()
      await button(page.locator('.el-message-box:visible'), '停用').click()
      await deptRow('供应部').getByText('已停用', { exact: true }).waitFor()
    }
    await tab('人员账号').click()
    assert.equal(await search.inputValue(), 'lin')
    await choose(filters, 0, '示例甲公司')
    await choose(filters, 1, '财务部')
    await button(page, '待分配 1 人').click()
    assert.equal(await search.inputValue(), 'lin')
    assert.equal(await page.locator('.urow').count(), 1)
    await button(staff, '分配归属').click()
    assert.equal(await panel.getByRole('heading', { name: '角色权限' }).count(), 0)
    await choose(panel, 0, '示例甲公司')
    await choose(panel, 1, '财务部')
    await button(panel, '保存归属').click()
    await panel.waitFor({ state: 'hidden' })
    await page.getByText('已全部分配', { exact: true }).waitFor()
    assert.equal(await search.inputValue(), 'lin')
    await button(page, '查看全部账号').click()
    await staff.getByText('示例甲公司', { exact: true }).waitFor()

    await edit()
    await choose(panel, 0, '示例乙公司')
    await button(panel, '保存更改').click()
    await panel.getByText('请选择所属部门').waitFor()
    assert.equal(writes.length, 1)
    await choose(panel, 1, '财务部')
    await panel.getByText(/示例甲公司.*→.*示例乙公司/).waitFor()
    await panel.getByText('请选择所属部门').waitFor({ state: 'hidden' })
    await shot('02-编辑账号')
    await button(panel, '保存更改').click()
    await panel.waitFor({ state: 'hidden' })
    await page.getByText(/演示职员 已调至 示例乙公司/).waitFor()
    await button(page, '查看该部门').click()
    await staff.getByText('示例乙公司', { exact: true }).waitFor()
    assert.deepEqual(writes, [
      { org: { company_id: 'a', department_id: 'a1', previous_department_id: null }, keys: ['organization'] },
      { org: { company_id: 'b', department_id: 'b1', previous_department_id: 'a1' }, keys: ['organization'] },
    ])

    if (full) {
      // 从已选部门新增；不再重复选择归属，保存后保留筛选。
      await button(page, '新增账号').click()
      await panel.getByText('已按当前筛选预填，可以修改。').waitFor()
      await field('用户名').fill('demo')
      await field('显示名').fill('新增人员')
      await field('初始密码').fill('Sample1234')
      await button(panel, '创建账号').click()
      await panel.waitFor({ state: 'hidden' })
      await page.locator('.urow').filter({ hasText: 'demo' }).getByText('示例乙公司', { exact: true }).waitFor()
      assert.equal(await page.locator('.urow').count(), 2)
      assert.deepEqual(writes[2].org, { company_id: 'b', department_id: 'b1' })

      // 竞争写入：保留修改的姓名和目标，须再次确认后才用最新归属发请求。
      conflictOnce = true
      await edit()
      await field('显示名').fill('演示职员新名')
      await choose(panel, 0, '示例甲公司')
      await choose(panel, 1, '财务部')
      await button(panel, '保存更改').click()
      await panel.getByText(/最新归属：示例乙公司.*采购与供应协调组/).waitFor()
      assert.equal(await field('显示名').inputValue(), '演示职员新名')
      assert.equal(await button(panel, '保存更改').isDisabled(), true)
      await button(panel, '已核对，继续编辑').click()
      await button(panel, '保存更改').click()
      await panel.waitFor({ state: 'hidden' })
      assert.deepEqual(writes[3], {
        org: { company_id: 'a', department_id: 'a1', previous_department_id: 'b2' },
        keys: ['organization', 'display_name'],
      })
    }

    admin = false
    requests.length = 0
    await page.goto(origin + '/settings/users')
    await page.waitForURL('**/settings/personal')
    await page.getByText(users[1].organization.company_name, { exact: true }).waitFor()
    assert.equal(await button(page, '编辑账号').count(), 0)
    assert.equal(requests.some(p => p.startsWith('/admin/')), false)
    // 只有账号管理页解除全站 1280px 最小宽，个人页仍沿用原设定。
    if (width >= 1280) await shot()
    else assert.equal(await page.evaluate(() => getComputedStyle(document.body).minWidth), '1280px')

    if (full) {
      admin = true
      companies.length = 0
      users.length = 1
      users[0].organization = null
      await page.goto(origin + '/settings/users')
      await page.getByText(/请先在“公司与部门”/).waitFor()
      assert.equal(await button(page, '新增账号').isDisabled(), true)
      await button(page, '去公司与部门').press('Enter')
      await directory.getByText(/请先新增公司/).waitFor()
      await addName('新增公司', '首家公司')
      await addName('新增部门', '首个部门')
      await tab('人员账号').click()
      assert.equal(await button(page, '新增账号').isEnabled(), true)
    }
    assert.deepEqual(errors, [])
  } catch (e) {
    if (shots) await page.screenshot({ path: path.join(shots, '失败-' + shell + '-' + width + '.png') })
    throw e
  } finally {
    await ctx.close()
  }
}

test('账号设置：查人、补归属、调岗、部门名录和本人只读', async t => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN, headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] })
  try {
    for (const [width, shell] of [[1366, 'light'], [1366, 'night'], [1440, 'light'], [1440, 'night'], [1024, 'night']]) {
      await t.test(width + ' ' + shell, () => run(browser, width, shell))
    }
  } finally {
    await browser.close()
  }
})
