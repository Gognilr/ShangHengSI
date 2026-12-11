// 运行构建后的唯一 Vue 产物；所有 URL 均在虚构 origin 内由测试接管，不访问现场。
// 环境：Chrome、Node 24 和独立测试目录的 playwright-core（不加入产品依赖）。
const assert = require('node:assert/strict')
const { existsSync } = require('node:fs')
const { resolve, sep } = require('node:path')
const test = require('node:test')
const { chromium } = require('playwright-core')

const origin = 'https://invoice-fixture.invalid'
const dist = resolve(__dirname, '../dist')
const eventId = '00000000-0000-4000-8000-000000000021'
const owner = '00000000-0000-4000-8000-000000000019'
const risk = {
  id: eventId, risk_type: 'oa_paid', status: 'open', severity: 'high',
  is_late: true, created_at: '2026-01-05T01:00:00Z', cross_company: false,
  orders: [{company:'甲公司（虚构）',order_number:'****0017',source:'OA',payment_status:'paid',paid_date:'2026-01-01'}],
}

test('真实浏览器：工作台到证据、Web 权限与桌面适配命令使用同一构建', async () => {
  assert.ok(existsSync(resolve(dist, 'index.html')), '请先构建 frontend')
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN, headless: true,
    args: ['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking'] })
  try {
    for (const desktop of [false, true]) {
      const ctx = await browser.newContext({ serviceWorkers: 'block' })
      const page = await ctx.newPage(), req = [], pageErrors = [], otherOrigins = []
      page.setDefaultTimeout(15_000)
      page.on('pageerror', error => pageErrors.push(error.message))
      if (desktop) await page.addInitScript(() => {
        let paused = false
        window.__calls = []
        window.__TAURI_INTERNALS__ = {invoke: async (cmd, args) => {
          window.__calls.push({cmd,args})
          if (cmd === 'desktop_invoice_pause') paused = args.paused
          if (cmd === 'desktop_invoice_status' || cmd === 'desktop_invoice_pause')
            return {state: paused ? 'paused' : 'watching', paused, bound:true, recursive:true, pending:1}
          return null
        }}
      })
      await ctx.route('**/*', async route => {
        const u = new URL(route.request().url())
        if (u.origin !== origin) { otherOrigins.push(u.origin); return route.abort() }
        if (!u.pathname.startsWith('/api/v1/')) {
          const file = resolve(dist, '.' + decodeURIComponent(u.pathname))
          if (!file.startsWith(dist + sep) && file !== dist) return route.abort()
          if (route.request().resourceType() === 'document') return route.fulfill({path:resolve(dist,'index.html')})
          return existsSync(file) ? route.fulfill({path:file}) : route.fulfill({status:404})
        }
        const path = u.pathname.slice('/api/v1'.length)
        req.push(path + u.search)
        let body = {items:[],total:0,page:1,pages:1}
        if (path === '/auth/me') body = { user:{id:owner,username:'fixture',display_name:'虚构经办',roles:[],permissions:['use.assistant','use.invoice_folder'],must_change_password:false},csrf_token:'fixture-only',alerts:[],version:'3.9-fixture'}
        else if (path === '/auth/notice') body = {ip:null,at:null}
        else if (path === '/auth/announcements/next') body = null
        else if (path === '/auth/release-notes') body = {user_id:owner,server_version:'3.9.1',items:[],pending_version:null}
        else if (path === '/invoice-folder/pending') body = {count:1,first_event_id:eventId}
        else if (path === '/invoice-folder/coverage') body = {live_allowed:false,ready:false,covered_from:null,covered_to:null,last_success_at:null,failure_count:0}
        else if (path === '/invoice-folder/risks/' + eventId) body = risk
        else if (path === '/invoice-folder/risks') body = {items: u.searchParams.get('status') === 'open' ? [risk] : []}
        else if (path.endsWith('/stats')) body = {masked:0,blocked:0,calls:0}
        return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)})
      })
      try {
        await page.goto(origin + '/assistant')
        await page.getByText('去核实',{exact:true}).click()
        await page.waitForURL('**/invoice/folder?risk=' + eventId)
        const drawer = page.getByRole('dialog', {name:'发票风险证据'})
        await drawer.getByText('甲公司（虚构）', {exact:true}).waitFor()
        assert.match(await drawer.innerText(), /\*\*\*\*0017/)
        assert.equal(await drawer.getByRole('button',{name:'核实本次事件'}).count(), 0)
        await page.goto(origin + '/invoice') // 只有发票夹权限时不得初始化批量识别。
        await page.waitForURL('**/invoice/folder')
        if (desktop) {
          await page.getByRole('button',{name:'暂停监听'}).click()
          await page.getByRole('button',{name:'恢复监听'}).waitFor()
          assert.ok(await page.evaluate(o=>window.__calls.some(x=>x.cmd==='desktop_invoice_pause' && x.args.ownerId===o && x.args.paused===true),owner))
          assert.equal(await page.getByText('本地目录监听仅在正式桌面端可用',{exact:true}).count(),0)
        } else {
          await page.getByText('本地目录监听仅在正式桌面端可用',{exact:true}).waitFor()
          assert.equal(await page.getByRole('button',{name:'选择本机目录'}).count(),0)
        }
        await Promise.all([
          page.waitForResponse(resp => resp.url().includes('/invoice-folder/sources?') && resp.url().includes('parse_failed=true')),
          page.getByRole('button',{name:'识别异常',exact:true}).click(),
        ])
        assert.ok(req.includes('/invoice-folder/risks/' + eventId))
        assert.ok(!req.some(u=>u.startsWith('/invoice/batches') || u.startsWith('/invoice-folder/audit')))
        assert.deepEqual(otherOrigins,[])
        assert.deepEqual(pageErrors,[])
      } finally { await ctx.close() }
    }
  } finally { await browser.close() }
})
