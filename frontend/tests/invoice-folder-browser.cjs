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
const coverage = {live_allowed:true,ready:true,covered_from:'2026-01-01',covered_to:'2026-12-12',last_success_at:'2026-12-12T00:10:00Z',failure_count:0}
const ledger = {
  coverage, more: false,
  items: ['paid','closed','not_found','unknown'].map((state,i) => ({
    source_id: 'mock-' + i, observed_at:'2026-12-11T00:30:00Z', is_baseline:i === 0,
    number_hint: '••••' + (2101 + i), issued_on: i === 3 ? null : '2026-11-02',
    total: ['563.15','890.00','309.80',null][i], reimbursement:state, reason:i===3?'no_date':null,
    orders:i<2?1:0, paid_date:i===0?'2026-12-09':null,
  })),
}
// 按原顺序分成 20 / 20 / 1，已报销分散在三页，收录日期与开票日不同。
const history = Array.from({length:41}, (_,i) => ({
  ...ledger.items[i % 2 === 0 ? 0 : 1 + ((i - 1) / 2) % 3],
  source_id:'history-' + i, number_hint:'••••' + (2101+i),
  observed_at:i<20?'2026-12-11T00:30:00+08:00':'2026-12-10T23:59:59+08:00',
}))
function historyPage(params) {
  const offset = Number(params.get('offset')), limit = Number(params.get('limit'))
  const from = params.get('from'), to = params.get('to'), state = params.get('reimbursement')
  const inRange = history.filter(r => (!from || r.observed_at.slice(0,10)>=from) && (!to || r.observed_at.slice(0,10)<=to))
  const counts = {paid:0,closed:0,not_found:0,unknown:0}
  for (const row of inRange) counts[row.reimbursement]++
  const hits = inRange.filter(r => !state || state === r.reimbursement)
  return {coverage, items:hits.slice(offset,offset+limit), total:hits.length, counts, more:offset+limit<hits.length}
}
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
    for (const desktop of [false, true]) for (const role of ['neither','print','audit','owner']) {
      const ctx = await browser.newContext({ serviceWorkers: 'block' })
      const page = await ctx.newPage(), req = [], pageErrors = [], otherOrigins = []
      const checks = []
      let offline = false, outside = true
      page.setDefaultTimeout(15_000)
      page.on('pageerror', error => pageErrors.push(error.message))
      if (desktop) await page.addInitScript(ledger => {
        let paused = false, bound = false
        window.__calls = []
        window.__TAURI_INTERNALS__ = {invoke: async (cmd, args) => {
          window.__calls.push({cmd,args})
          if (cmd === 'desktop_invoice_ledger') {
            if (window.__oldDesktop) throw Error('unsupported')
            return {...ledger, items:[...ledger.items.map((r,i)=>({...r, file_index:Math.floor(i/2)})),
              {source_id:null,file_index:2,reason:'pending',reimbursement:'unknown'}]}
          }
          if (cmd === 'desktop_invoice_bind') {
            bound = true
            return {state:'baseline', paused:false, bound:true, recursive:args.recursive, pending:1}
          }
          if (cmd === 'desktop_invoice_status' && !bound)
            return {state:'unbound', paused:false, bound:false, recursive:false, pending:0}
          if (cmd === 'desktop_invoice_pause') paused = args.paused
          if (cmd === 'desktop_invoice_status' || cmd === 'desktop_invoice_pause')
            return {state: paused ? 'paused' : 'watching', paused, bound:true, recursive:true, pending:1}
          return null
        }}
      }, ledger)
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
        if (path === '/auth/me') body = { user:{id:owner,username:'fixture',display_name:'虚构经办',roles:[],permissions:role==='neither'?[]:role==='print'?['use.export']:role==='audit'?['content.invoice_audit']:['use.assistant','use.invoice_folder'],must_change_password:false},csrf_token:'fixture-only',alerts:[],version:'3.9-fixture'}
        else if (path === '/auth/notice') body = {ip:null,at:null}
        else if (path === '/auth/announcements/next') body = null
        else if (path === '/auth/release-notes') body = {user_id:owner,server_version:'3.9.1',items:[],pending_version:null}
        else if (path === '/invoice-folder/pending') body = {count:1,first_event_id:eventId}
        else if (path === '/invoice-folder/coverage') body = coverage
        else if (path === '/invoice-folder/ledger') {
          if (offline) return route.fulfill({status:503})
          body = historyPage(u.searchParams)
        }
        else if (path === '/invoice-folder/quick-check') {
          const r = route.request()
          checks.push([r.method(), r.headers()['x-csrf-token'], u.search, r.headers()['content-type']?.split(';')[0]])
          const reimbursement = outside ? 'unknown' : ['paid','closed','not_found','unknown'][checks.length - 1]
          body = {reimbursement, number_hint: !outside && reimbursement === 'unknown' ? null : '••••2101',
            reason: outside ? 'outside' : reimbursement === 'unknown' ? 'multiple' : null,
            covered_from: coverage.covered_from, covered_to: coverage.covered_to}
        }
        else if (path === '/invoice-folder/risks/' + eventId) body = risk
        else if (path === '/invoice-folder/risks') body = {items: u.searchParams.get('status') === 'open' ? [risk] : []}
        else if (path.endsWith('/stats')) body = {masked:0,blocked:0,calls:0}
        return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)})
      })
      try {
        // 每种角色一个全新上下文，不得继承上一轮页面的异步请求或桌面状态。
        if (role !== 'owner') {
          await page.goto(origin + '/invoice/folder?risk=' + eventId)
          await page.locator('aside[aria-label="主导航"]').waitFor()
          await page.waitForLoadState('networkidle')
          for (const name of ['核验一张发票','选择收票文件夹','我的发票','收录记录']) {
            assert.equal(await page.getByRole('button',{name,exact:true}).count(),0)
          }
          const invoiceCalls = req.filter(r => r.startsWith('/invoice-folder/'))
          if (role === 'audit') {
            assert.ok(invoiceCalls.some(r => r.startsWith('/invoice-folder/audit/risks')))
            assert.ok(invoiceCalls.includes('/invoice-folder/risks/' + eventId))
            assert.ok(!invoiceCalls.some(r => /ledger|quick-check|sources|ingest/.test(r)))
            await page.getByRole('button',{name:'核实本次事件'}).waitFor()
          } else {
            assert.deepEqual(invoiceCalls,[])
            assert.equal(await page.getByRole('dialog',{name:'发票风险证据'}).count(),0)
          }
          if (desktop) assert.ok(await page.evaluate(() => !window.__calls.some(x => /desktop_invoice_(bind|ledger|status|pause)/.test(x.cmd))))
          assert.deepEqual(otherOrigins,[])
          assert.deepEqual(pageErrors,[])
          continue
        }
        await page.goto(origin + '/assistant')
        await page.getByText('去核实',{exact:true}).click()
        await page.waitForURL('**/invoice/folder?risk=' + eventId)
        const drawer = page.getByRole('dialog', {name:'发票风险证据'})
        await drawer.getByText('甲公司（虚构）', {exact:true}).waitFor()
        assert.match(await drawer.innerText(), /\*\*\*\*0017/)
        assert.equal(await drawer.getByRole('button',{name:'核实本次事件'}).count(), 0)
        await page.goto(origin + '/invoice') // 只有发票夹权限时不得初始化批量识别。
        await page.waitForURL('**/invoice/folder')
        const bind = page.getByRole('button',{name:'选择收票文件夹',exact:true})
        if (desktop) {
          await bind.waitFor()
          if (process.env.LEDGER_SHOTS) await page.screenshot({path:process.env.LEDGER_SHOTS + '/desktop-first.png'})
        }
        const openCheck = page.getByRole('button',{name:'核验一张发票',exact:true})
        await openCheck.click()
        const dialog = page.getByRole('dialog',{name:'单票核验'})
        await dialog.getByText(/只查已同步的 OA 记录/).waitFor()
        async function choose(name) {
          const [picker] = await Promise.all([
            page.waitForEvent('filechooser'),
            dialog.getByRole('button',{name:/选择发票|再核验一张/}).click(),
          ])
          assert.equal(picker.isMultiple(),false)
          await picker.setFiles({name, mimeType:'application/xml', buffer:Buffer.from('<EInvoice/>')})
        }
        await choose('outside.xml')
        await dialog.getByText(/开票日不在已同步范围/).waitFor()
        assert.doesNotMatch(await dialog.innerText(), /已同步范围内未查到|已报销|未报销/)
        assert.deepEqual(checks.splice(0), [['POST','fixture-only','','multipart/form-data']])
        outside = false
        await dialog.getByRole('button',{name:'完成', exact:true}).click()
        await dialog.waitFor({state:'hidden'})
        if (desktop) {
          assert.ok(await page.evaluate(()=>!window.__calls.some(x=>['desktop_invoice_bind','desktop_invoice_ledger'].includes(x.cmd))))
          await bind.click()
          await page.getByText('正在建立目录基线，请稍后刷新。',{exact:true}).waitFor()
          assert.ok(await page.evaluate(o=>window.__calls.some(x=>x.cmd==='desktop_invoice_bind' && x.args.ownerId===o && x.args.recursive===true), owner))
          await page.getByRole('button',{name:'管理目录'}).click()
          await page.getByRole('button',{name:'刷新本机状态'}).click()
          await page.getByRole('button',{name:'收起管理'}).click()
        }
        const list = page.getByRole('list', {name:'逐票核对结果'})
        await list.getByText('票号 ••••2101', {exact:true}).waitFor()
        assert.equal(await list.getByRole('listitem').count(), desktop ? 5 : 20)
        const content = await list.innerText()
        for (const label of ['已报销','支付待确认','已同步范围内未查到','待核验']) assert.ok(content.includes(label))
        assert.ok(!content.includes('未报销'))
        for (const [width, shell] of [[1366,'light'],[1440,'dark'],[1366,'dark'],[1440,'light']]) {
          await page.setViewportSize({width,height:900})
          await page.evaluate(t => { document.documentElement.dataset.shell = t === 'dark' ? 'night' : 'light' }, shell)
          assert.ok(await list.evaluate(el => el.scrollWidth <= el.clientWidth))
          if (process.env.LEDGER_SHOTS) {
            await page.screenshot({path:process.env.LEDGER_SHOTS + '/' + (desktop?'desktop':'web') + '-' + shell + '-' + width + '.png'})
          }
        }
        await page.setViewportSize({width:720,height:760})
        assert.ok(await list.evaluate(el => el.scrollWidth <= el.clientWidth))
        await openCheck.click()
        await dialog.getByText(/只查已同步的 OA 记录/).waitFor()
        await choose('rejected.zip')
        await dialog.getByText('未完成核验',{exact:true}).waitFor()
        assert.equal(checks.length,0)
        for (const [index, title] of ['已报销 · OA 已登记支付','已有报销申请，支付待确认','已同步范围内未查到','待核验'].entries()) {
          await choose('private.xml')
          await dialog.getByText(title,{exact:true}).waitFor()
          assert.equal(checks.length,index+1)
          assert.deepEqual(checks[index], ['POST','fixture-only','','multipart/form-data'])
          const summary = await dialog.innerText()
          assert.doesNotMatch(summary,/^未报销|private|虚构经办/m)
          assert.ok(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth))
          if (index === 2) {
            assert.match(summary, /不代表尚未报销/)
            assert.match(summary, /2026-12-12/)
            await page.setViewportSize({width:1366,height:900})
            if (process.env.LEDGER_SHOTS) {
              await page.screenshot({path:process.env.LEDGER_SHOTS + '/' + (desktop?'desktop':'web') + '-quick.png'})
            }
          }
          if (index === 3) assert.match(summary,/拆分后逐张核验/)
        }
        await dialog.getByRole('button',{name:'完成',exact:true}).click()
        await dialog.waitFor({state:'hidden'})
        await openCheck.click()
        await dialog.getByRole('button',{name:'选择发票'}).waitFor()
        assert.doesNotMatch(await dialog.innerText(),/拆分|2101/)
        await dialog.getByRole('button',{name:'关闭',exact:true}).last().click()
        await dialog.waitFor({state:'hidden'})
        assert.ok(!req.some(path => path.includes('/ingest') || path.includes('/invoice-oa/')))
        assert.equal(await list.getByRole('listitem').count(), desktop ? 5 : 20)
        await page.setViewportSize({width:1366,height:900})
        if (desktop) {
          assert.equal(await page.getByPlaceholder('收录开始日期').count(),0)
          await page.getByRole('button',{name:/^已报销/}).click()
          assert.equal(await list.getByRole('listitem').count(), 1)
          await page.getByRole('button',{name:/^本页全部/}).click()
          assert.equal(await list.getByText(/^文件 1 ·/).count(), 2)
          assert.ok(await page.evaluate(o=>window.__calls.some(x=>x.cmd==='desktop_invoice_ledger' && x.args.ownerId===o && x.args.offset===0),owner))
          await page.getByRole('button',{name:'管理目录'}).click()
          await page.getByRole('button',{name:'暂停监听'}).click()
          await page.getByRole('button',{name:'恢复监听'}).waitFor()
          assert.ok(await page.evaluate(o=>window.__calls.some(x=>x.cmd==='desktop_invoice_pause' && x.args.ownerId===o && x.args.paused===true),owner))
          assert.equal(await page.getByText('本地目录监听仅在正式桌面端可用',{exact:true}).count(),0)
          await page.evaluate(()=>window.__oldDesktop=true)
          await page.getByRole('button',{name:'刷新清单'}).click()
          await page.getByText('未能读取发票清单',{exact:true}).waitFor()
          assert.equal(await list.count(),0)
          await page.getByRole('button',{name:'本人历史',exact:true}).click()
          await list.getByText('票号 ••••2101',{exact:true}).waitFor()
          assert.equal(await list.getByRole('listitem').count(),20)
        } else {
          assert.equal(await page.getByRole('button',{name:'本机目录',exact:true}).count(),0)
          assert.equal(await page.getByRole('button',{name:'选择收票文件夹'}).count(),0)
        }
        const filters = page.getByRole('group',{name:'筛选历史报销状态'})
        const nav = page.getByRole('navigation',{name:'发票清单翻页'})
        const next = nav.getByRole('button',{name:'下一页'})
        await page.getByText('共匹配 41 条',{exact:true}).waitFor()
        assert.deepEqual(await filters.locator('b').allTextContents(), ['41','21','7','7','6'])
        await filters.getByRole('button',{name:/^已报销/}).click()
        await page.getByText('共匹配 21 条',{exact:true}).waitFor()
        assert.equal(await list.getByRole('listitem').count(),20)
        assert.equal(await list.getByText('已报销',{exact:true}).count(),20)
        await next.click()
        await list.getByText('票号 ••••2141',{exact:true}).waitFor()
        assert.equal(await list.getByRole('listitem').count(),1)
        assert.ok(await next.isDisabled())
        const from = page.getByPlaceholder('收录开始日期'), to = page.getByPlaceholder('收录结束日期')
        async function setDay(day) {
          await from.fill(day)
          await to.fill(day)
          await to.press('Enter')
        }
        await setDay('2026-12-10')
        await page.getByText('共匹配 11 条',{exact:true}).waitFor()
        assert.equal(await list.getByRole('listitem').count(),11)
        assert.deepEqual(await filters.locator('b').allTextContents(), ['21','11','3','4','3'])
        await page.getByRole('button',{name:'清空筛选'}).click()
        await page.getByText('共匹配 41 条',{exact:true}).waitFor()
        await setDay('2026-12-12')
        await page.getByText('没有符合条件的收录记录。').waitFor()
        await page.getByRole('button',{name:'清空筛选'}).click()
        await page.getByText('共匹配 41 条',{exact:true}).waitFor()
        assert.equal(await from.inputValue(),'')
        await next.click()
        await nav.getByText('第 2 页').waitFor()
        await next.click()
        await nav.getByText('第 3 页').waitFor()
        assert.equal(await list.getByRole('listitem').count(),1)
        offline = true
        await filters.getByRole('button',{name:/^待核验/}).click()
        await page.getByText('未能读取发票清单',{exact:true}).waitFor()
        assert.equal(await list.count(),0)
        offline = false
        await page.getByRole('button',{name:'刷新清单'}).click()
        await page.getByText('共匹配 6 条',{exact:true}).waitFor()
        assert.equal(await list.getByRole('listitem').count(),6)
        await page.getByRole('button',{name:'收录记录',exact:true}).click()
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
