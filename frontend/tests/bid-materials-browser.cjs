// Built Vue UI against deterministic, synthetic API replies; no real files or servers.
const assert = require('node:assert/strict')
const { existsSync } = require('node:fs')
const { resolve, sep } = require('node:path')
const test = require('node:test')
const { chromium } = require('playwright-core')

const origin = 'https://bid-fixture.invalid'
const dist = resolve(__dirname, '../dist')
const projectPath = '/bid/fictional-project'
const bidder = '虚构白桦设备有限公司'
const second = '虚构云杉机电有限公司'
const file = (id, name, state, bidder_id = null) => ({
  id, name, state, bidder_id, ext: 'docx', size_bytes: 42, page_count: 1, warnings: [],
  original_deleted: false, has_password: false, needs_password: false,
  error: state === 'failed' ? '虚构读取失败' : null,
})

test('补传发标名单会更新开标桌；同一项目的解析中和失败状态都不能推进', async () => {
  assert.ok(existsSync(resolve(dist, 'index.html')), '先构建 frontend')
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN, headless: true,
    args: ['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking'] })
  const ctx = await browser.newContext({ serviceWorkers: 'block' })
  const page = await ctx.newPage(), visits = [], uploads = [], errors = []
  page.setDefaultTimeout(10_000)
  page.on('pageerror', e => errors.push(e.message))
  const p = {
    id: 'fictional-project', title: '虚构设备采购', stage: 'preparing', status: 'draft', opening_date: '2026-11-29',
    last_activity_at: '2026-11-01T08:00:00Z', category_id: null, folder_id: null, policy: 'local_only',
    busy: false, error_message: null, bidders: [], files: [], invitees: [],
    limits: {bid_files: 20, tender_files: 10, file_mb: 100, pdf_pages: 600, ocr_pages: 1000},
    requirements: {enabled: 0, key: 0, extract_state: null},
    check: {state: null,error: null,ocr: {done: 0,total: 0},ocr_result: {state: null,included: null,version: null,note: null}},
    model: {state: null,error: null,done: 0,total: 0},
  }
  const reqs = () => ({
    invitees: p.invitees.map(name => ({name,source: 'table',file_id: 'list',loc: 'F2-T1-R2-C2'})),
    invitees_edited: false, quote_mode: 'fixed', extracted: p.files.some(f => !f.bidder_id && f.state === 'done'),
    tender_changed: p.files.some(f => f.id === 'list' && f.state === 'done'), items: [], company_checks: [],
    counts: {star:{total:0,covered:0,missing:[]},veto:{total:0,covered:0,missing:[]}},
    version: 1, extract_state: null, extract_error: null, stage: p.stage, receipt: null,
  })
  await ctx.route('**/*', async route => {
    const request = route.request(), u = new URL(request.url()), method = request.method()
    if (u.origin !== origin) return route.abort()
    if (!u.pathname.startsWith('/api/v1/')) {
      const f = resolve(dist, '.' + decodeURIComponent(u.pathname))
      if (request.resourceType() === 'document') return route.fulfill({path:resolve(dist,'index.html')})
      return f.startsWith(dist + sep) && existsSync(f) ? route.fulfill({path:f}) : route.fulfill({status:404})
    }
    const path = u.pathname.slice('/api/v1'.length)
    visits.push(method + ' ' + path)
    let body = {items: [], total: 0, count: 0}
    if (path === '/auth/me') body = {user:{id:'fictional-user',username:'fixture',display_name:'虚构人员',roles:[],permissions:['use.bid'],must_change_password:false},csrf_token:'fictional',alerts:[],version:'fixture'}
    else if (path === '/auth/notice') body = {ip:null,at:null}
    else if (path === '/auth/announcements/next') body = null // No release modal in the synthetic bidder workflow.
    else if (path === '/bid/folders') body = {folders:[],all:0,unfiled:0}
    else if (path === projectPath) body = p
    else if (path === projectPath + '/requirements') body = reqs()
    else if (path === projectPath + '/tender') body = {files:{},nodes:[],markers:[]}
    else if (path === projectPath + '/confirm') { p.stage = 'ready'; body = reqs() }
    else if (path === projectPath + '/check') { p.stage = 'checking'; body = p }
    else if (path === projectPath + '/files') {
      const data = request.postData()
      uploads.push(data)
      if (data.includes('fictional-tender.docx')) p.files.push(file('tender','虚构招标正文.docx','waiting'))
      else if (data.includes('fictional-list.docx')) p.files.push(file('list','虚构发标单位一览表.docx','waiting'))
      else if (data.includes('fictional-bid.docx') && data.includes('name="groups"') && data.includes(bidder)) {
        p.bidders = [{id:'firm',name:bidder,code:'A',seq:1,ocr:{done:0,total:0}}]
        p.files.push(file('bid','虚构投标文件.docx','waiting','firm'))
      } else if (data.includes('fictional-late.docx')) p.files.push(file('late','虚构补充招标文件.docx','waiting'))
      else return route.fulfill({status:422,contentType:'application/json',body:JSON.stringify({message:'夹具没有预期的 multipart 数据'})})
      p.status = 'parsing'; p.busy = true; body = p
    } else if (path === projectPath + '/parse') { p.files.at(-1).state = 'waiting'; p.status = 'parsing'; p.busy = true; body = p }
    return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)})
  })
  const desk = page.getByRole('region', {name:'开标桌'})
  const start = page.getByRole('button', {name:'开始检查',exact:true})
  const sendDrop = async (target, name) => {
    const transfer = await page.evaluateHandle(n => {
      const dt = new DataTransfer()
      dt.items.add(new File(['仅前端测试的合成文件'], n))
      return dt
    }, name)
    await Promise.all([
      page.waitForResponse(r => r.request().method() === 'POST' && r.url().endsWith(projectPath + '/files') && r.ok()),
      target.dispatchEvent('drop', {dataTransfer:transfer}),
    ])
    await transfer.dispose()
  }
  const poll = () => page.waitForResponse(r => r.request().method() === 'GET' && r.url().endsWith(projectPath) && r.ok())
  const finish = async ({last = 'done', invitees} = {}) => {
    const got = poll()
    p.files.at(-1).state = last
    p.busy = false; p.status = last === 'failed' ? 'parse_failed' : 'draft'
    if (invitees) p.invitees = invitees
    await got
  }
  try {
    await page.goto(origin + projectPath)
    await sendDrop(page.locator('.tender'), 'fictional-tender.docx')
    await page.locator('.acts').getByText('文件还在读取，完成后才能确认清单', {exact:true}).waitFor()
    assert.equal(await start.isDisabled(), true)
    await finish()
    await page.getByRole('button', {name:'核对条款'}).click()
    const drawer = page.getByRole('dialog', {name:'招标文件与条款'})
    const confirm = drawer.getByRole('button', {name:'确认清单',exact:true})
    await confirm.waitFor()
    await drawer.locator('summary').filter({hasText:'受邀投标单位'}).click()
    await page.getByText('未在招标文件中识别到发标单位一览表', {exact:false}).waitFor()

    // 抽屉已保留第一份文件的已读结果：第二份等待期间仍不能确认。
    await drawer.locator('summary').filter({hasText:'招标文件'}).click()
    await sendDrop(drawer.locator('.si-drop'), 'fictional-list.docx')
    await drawer.getByRole('contentinfo').getByText('文件还在读取，完成后才能确认清单', {exact:true}).waitFor()
    assert.equal(await confirm.isDisabled(), true)
    await confirm.dispatchEvent('click')
    assert.ok(!visits.includes('POST ' + projectPath + '/confirm'))
    await finish({invitees:[bidder,second]})
    await drawer.getByText(bidder, {exact:true}).waitFor()
    await confirm.click()
    await drawer.waitFor({state:'hidden'})
    const waiting = desk.getByRole('button', {name:'为 ' + bidder + ' 加入投标文件'})
    await sendDrop(waiting, 'fictional-bid.docx')
    await desk.getByRole('button', {name:new RegExp('投标人 A ' + bidder)}).waitFor()
    assert.equal(await waiting.count(), 0)
    assert.equal(await start.isDisabled(), true)
    // 投标文件首读完成，但真实页面仍显示扫描页识别，不能在这个时点推进。
    p.check.ocr = {done:0,total:1}; p.check.ocr_active = true
    p.bidders[0].ocr = {done:0,total:1}
    await finish()
    await desk.getByText('扫描页识别 0 / 1', {exact:true}).waitFor()
    await page.locator('.acts').getByText('扫描页还在识别，完成后才能继续').waitFor()
    assert.equal(await start.isDisabled(), true)
    await start.dispatchEvent('click')
    assert.ok(!visits.includes('POST ' + projectPath + '/check'))
    const ocrDone = poll()
    p.check.ocr = {done:1,total:1}; p.check.ocr_active = false
    p.bidders[0].ocr = {done:1,total:1}
    await ocrDone
    await page.waitForFunction(() => !document.querySelector('.acts button.el-button--primary')?.disabled)

    // 项目此前已就绪：新增文件正在解析或失败时，不能使用旧就绪状态。
    await sendDrop(page.locator('.tender'), 'fictional-late.docx')
    await start.dispatchEvent('click')
    assert.equal(await start.isDisabled(), true)
    await finish({last:'failed'})
    await page.locator('.acts').getByText('有招标文件读取失败，请先重试或移除', {exact:true}).waitFor()
    assert.equal(await start.isDisabled(), true)
    await start.dispatchEvent('click')
    assert.ok(!visits.includes('POST ' + projectPath + '/check'))
    // 重试由项目菜单的真实按钮发起。
    await page.getByRole('button', {name:'更多操作',exact:true}).click()
    await page.getByText('重新读取全部文件', {exact:true}).click()
    await page.locator('.acts').getByText('文件还在读取，完成后才能确认清单', {exact:true}).waitFor()
    await finish()
    await start.click()
    await page.getByText('检查完成后在这里列出问题').waitFor()
    assert.equal(visits.filter(r => r === 'POST ' + projectPath + '/check').length,1)
    assert.equal(uploads.length,4)
    assert.deepEqual(errors,[])
  } finally {
    await ctx.close()
    await browser.close()
  }
})
