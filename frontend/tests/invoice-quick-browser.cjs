// 使用构建后的真实 Vue 入口。隔离虚拟源、虚构文件和 OA 数据，不向用户服务器或第三方联网。
const test = require('node:test')
const assert = require('node:assert/strict')
const { existsSync } = require('node:fs')
const { resolve, sep } = require('node:path')
const { chromium } = require('playwright-core')
const origin = 'https://reimbursement.invalid'
const dist = resolve(__dirname, '../dist')
const prefix = '/api/v1/invoice-folder/quick-check/batches'
const coverage = { live_allowed:true, ready:true, covered_from:'2026-01-01', covered_to:'2026-12-15', failure_count:0 }
const order = {
  company:'示例公司 A', flow_name:'费用报销', order_number:'BX-2026-1208-017', order_number_masked:false,
  declared_date:'2026-12-07', payment_status:'paid', paid_date:'2026-12-08',
}
const other = { ...order, company:'示例公司 B', flow_name:'差旅报销', order_number:'BX-2026-1209-006',
  declared_date:'2026-12-09', payment_status:'unconfirmed', paid_date:null }
const bill = {
  id:'1', kind:'invoice', file_index:0, file_name:'invoice-1.pdf', member_name:null, page:1,
  number_hint:'••••8387', issued_on:'2026-11-28', seller_name:'示例科技有限公司', total:'1280.00',
  reimbursement:'paid', reason:null, orders:[order,other], orders_total:2,
  covered_from:coverage.covered_from, covered_to:coverage.covered_to,
}
const mixed = [bill,
  { ...bill, id:'2', page:2, number_hint:'••••2406', issued_on:'2026-12-01', seller_name:'示例设备有限公司', total:'620.00',
    reimbursement:'closed', orders:[{ ...other, order_number:'BX-2026-1210-004' }], orders_total:1 },
  { ...bill, id:'3', file_index:1, member_name:'交通/车票.pdf', number_hint:'••••7162', issued_on:'2026-12-02',
    seller_name:'示例商贸有限公司', total:'359.00', reimbursement:'not_found', orders:[], orders_total:0 },
  { ...bill, id:'4', file_index:1, member_name:'住宿/发票.xml', page:null, number_hint:'••••0639', issued_on:'2026-12-16',
    seller_name:'示例酒店有限公司', total:'480.00', reimbursement:'unknown', reason:'outside', orders:[], orders_total:0 },
  { ...bill, id:'5', file_index:2, page:null, kind:'issue', number_hint:null, issued_on:null, seller_name:null,
    total:null, reimbursement:'unknown', reason:'timeout', orders:[], orders_total:0 },
]
const sample = name => ({ name, mimeType:'application/octet-stream', buffer:Buffer.from('fixture') })

async function fixture(browser, permissions) {
  const context = await browser.newContext({
    viewport:{width:1440,height:900}, serviceWorkers:'block', reducedMotion:'reduce', permissions:['clipboard-read','clipboard-write'],
  })
  const page = await context.newPage()
  page.setDefaultTimeout(6500)
  const errors = [], jobs = [], requests = [], deletes = []
  let states = []
  page.on('pageerror', err => errors.push(err.message))
  await context.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url()), path = url.pathname
    if (url.origin !== origin) { errors.push('external'); return route.abort() }
    if (!path.startsWith('/api/v1/')) {
      const filename = resolve(dist, '.' + decodeURIComponent(path))
      if (req.resourceType() === 'document') return route.fulfill({ path:resolve(dist, 'index.html') })
      if (!filename.startsWith(dist + sep) || !existsSync(filename)) return route.fulfill({status:404})
      return route.fulfill({path:filename})
    }
    requests.push(path)
    const json = (body, status=200) => route.fulfill({status, contentType:'application/json',body:JSON.stringify(body)})
    if (path === '/api/v1/auth/me') return json({
      user:{ id:'fixture-user', username:'fixture', display_name:'示例经办', roles:[], permissions, must_change_password:false },
      csrf_token:'fixture-token', alerts:[], version:'fixture',
    })
    if (path === '/api/v1/auth/announcements/next') return json(null)
    if (path === '/api/v1/auth/release-notes') return json({user_id:'fixture-user',server_version:'fixture',items:[],pending_version:null})
    if (path === '/api/v1/auth/notice') return json({ip:null,at:null})
    if (path === '/api/v1/invoice-folder/coverage') return json(coverage)
    if (path === '/api/v1/invoice-folder/pending') return json({count:0,first_event_id:null})
    if (path === '/api/v1/invoice-folder/ledger') return json({
      coverage, items:[], total:0, more:false, counts:{paid:0,closed:0,not_found:0,unknown:0}, parse_failed_count:0,
    })
    if (path === prefix && req.method() === 'POST') {
      const form = req.postDataBuffer().toString()
      const fields = Array.from(form.matchAll(/name="files"; filename="([^"]+)"/g), m=>m[1])
      const ticket = {id:'job-'+(jobs.length+1), file_count:fields.length}
      jobs.push({ticket,fields,form,csrf:req.headers()['x-csrf-token']})
      return json(ticket, 202)
    }
    if (path.startsWith(prefix + '/')) {
      if (req.method() === 'DELETE') {
        deletes.push(path)
        return route.fulfill({status:204})
      }
      const ticket = jobs.at(-1).ticket
      const data = states.length > 1 ? states.shift() : states[0]
      if (!data) { errors.push('unexpected poll'); return route.fulfill({status:404}) }
      const { items, state, processed_files } = data
      const pending_count = items.filter(item => item.reimbursement === 'unknown').length
      return json({ ...ticket, state, processed_files:processed_files ?? ticket.file_count, items,
        pending_count, checked_count:items.length - pending_count })
    }
    return json({items:[], total:0, page:1, pages:1})
  })
  async function shot(name) {
    if (!process.env.CHECK_SHOTS) return
    await page.mouse.move(74, 4)
    await page.evaluate(() => document.fonts.ready)
    await page.screenshot({path:resolve(process.env.CHECK_SHOTS, name + '.png'), animations:'disabled'})
  }
  async function sendFiles(target, kind, names) {
    return target.evaluate((el, {kind, names}) => {
      const data = new DataTransfer()
      names.forEach(name => data.items.add(new File(['fixture'], name)))
      const args = { bubbles:true, cancelable:true }
      return el.dispatchEvent(kind === 'drop' ? new DragEvent('drop', {...args, dataTransfer:data}) :
        new ClipboardEvent('paste', {...args, clipboardData:data}))
    }, {kind,names})
  }
  return { context, page, jobs, requests, deletes, errors, shot, sendFiles, mock:(...data) => { states = data } }
}

test('从发票管家打开核验首屏：同尺寸、三种上传入口、逐票结果、权限和原地重试', async () => {
  const browser = await chromium.launch({
    executablePath:process.env.CHROME_BIN,
    args:['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking','--disable-gpu'],
  })
  try {
    const v = await fixture(browser, ['use.invoice_batch','use.invoice_folder','content.invoice_audit_view'])
    const {page} = v
    const tabs = page.getByRole('navigation',{name:'发票管家分页'})
    const quick = page.getByRole('region',{name:'发票报销核验'})
    const drop = quick.locator('.check-drop')
    const printDrop = page.getByRole('button',{name:/上传发票到公司服务器识别/})
    const upload = quick.getByRole('button',{name:'选择文件核验',exact:true})
    const table = quick.getByRole('table',{name:'本批发票核验结果'})
    const control = label => quick.getByRole('button',{name:label,exact:true})
    async function choose(button, files) {
      const [picker] = await Promise.all([page.waitForEvent('filechooser'), button.click()])
      assert.equal(picker.isMultiple(), true)
      await picker.setFiles(files.map(sample))
    }
    const metrics = el => el.evaluate(node => {
      // 一次布局读取，两盒子相对位置不受路由转场动画影响。
      const m = node.getBoundingClientRect()
      const nav = node.closest('.invoice-page').querySelector('.modes').getBoundingClientRect()
      return [m.x,m.width,m.height,m.y - nav.bottom].map(Math.round)
    })
    await page.goto(origin + '/invoice')
    await printDrop.waitFor()
    for (const [w,h] of [[1440,900],[800,700]]) {
      await page.setViewportSize({width:w,height:h})
      await printDrop.waitFor()
      const before = await metrics(printDrop)
      const side = page.getByRole('link',{name:'发票管家',exact:true})
      assert.equal(await side.getAttribute('href'), '/invoice/quick-check')
      await side.click()
      await page.waitForURL('**/invoice/quick-check')
      await drop.waitFor()
      await printDrop.waitFor({state:'detached'})
      assert.deepEqual(await tabs.getByRole('link').allTextContents(), ['发票报销核验','批量识别与打印','企业发票夹'])
      assert.equal(await tabs.getByRole('link',{name:'发票报销核验'}).getAttribute('aria-current'),'page')
      const after = await metrics(drop)
      assert.deepEqual(after, before, w + '×' + h + ' 拖入区矩形或页签间距不一致')
      process.stdout.write('拖入区 ' + w + '×' + h + ' → ' + before[1] + '×' + before[2] + '，页签后 ' + before[3] + ' px\n')
      await v.shot('核验首屏-'+w)
      await page.goBack()
      await printDrop.waitFor()
    }
    await page.goForward()
    await upload.waitFor()
    await page.setViewportSize({width:1440,height:900})
    assert.equal(await quick.getByText(/不加入发票夹|不发起报销/).count(), 0)
    await v.sendFiles(page.locator('body'),'paste',['勿自动上传.pdf'])
    assert.equal(v.jobs.length, 0)

    v.mock({items:[bill],state:'completed'})
    await drop.focus()
    await v.sendFiles(drop,'paste',['虚构单票.pdf'])
    const single = quick.getByRole('article',{name:'单张核验结果'})
    await single.getByText('尾号 8387 · 示例科技有限公司',{exact:true}).waitFor()
    assert.match(await single.innerText(), /¥1,280.00/)
    assert.match(await single.innerText(), /OA 登记不代表银行到账/)
    await single.getByRole('button',{name:'复制 OA 表单号 BX-2026-1209-006',exact:true}).click()
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), 'BX-2026-1209-006')
    await v.shot('核验单票结果')

    v.mock({items:mixed.slice(0,2),state:'running',processed_files:1}, {items:mixed,state:'partial'})
    await choose(control('核验新一批'),['虚构差旅.pdf','虚构附件.7z','虚构补票.jpg'])
    await table.getByText(/虚构差旅\.pdf · 第 2 页/).waitFor()
    await quick.getByText(/正在核验 · 1 \/ 3 个文件/).waitFor()
    await table.getByText(/虚构附件\.7z · 交通\/车票\.pdf · 第 1 页/).waitFor()
    assert.equal(await table.locator('tr.record').count(),5)
    assert.deepEqual(v.jobs[1].fields,['invoice-1.pdf','invoice-2.7z','invoice-3.jpg'])
    assert.equal(v.jobs[1].csrf, 'fixture-token')
    assert.doesNotMatch(v.jobs[1].form,/虚构|manifest/)
    const details = table.getByRole('button',{name:'查看另外 1 张关联 OA 表单'})
    await details.click()
    await table.getByText('示例公司 B / 差旅报销',{exact:true}).waitFor()
    await v.shot('核验批量结果')
    await page.setViewportSize({width:800,height:700})
    await page.evaluate(() => document.documentElement.style.setProperty('--si-fs','1.25'))
    assert.ok(await quick.evaluate(el => el.scrollWidth <= el.clientWidth + 1))
    assert.ok(await table.evaluate(el => el.scrollWidth <= el.clientWidth + 1))
    await v.shot('核验批量结果-窄窗大字')
    await page.setViewportSize({width:1440,height:900})
    await page.evaluate(() => document.documentElement.style.removeProperty('--si-fs'))
    await table.getByRole('button',{name:'查看范围',exact:true}).click()
    await table.getByText('未查到不代表尚未报销。',{exact:true}).waitFor()
    await quick.getByRole('button',{name:'待核验 1',exact:true}).click()
    await table.getByRole('button',{name:'查看原因',exact:true}).click()
    await table.getByText(/开票日不在已同步范围/).waitFor()
    assert.equal(await table.getByRole('row').count(),3)
    await quick.getByRole('button',{name:'全部 5',exact:true}).click()

    v.mock({items:[{...bill, id:'6', page:null, number_hint:'••••1456'}],state:'completed'})
    await table.getByRole('button',{name:'重试此文件',exact:true}).click()
    await table.getByText(/尾号 1456/).waitFor()
    assert.deepEqual(v.jobs[2].fields,['invoice-1.jpg'])
    assert.equal(await table.locator('tr.record').count(),5)
    await control('清空本批').click()
    await drop.waitFor()
    assert.equal(await table.count(),0)

    const many = Array.from({length:12}, (_,i) => ({ ...bill, id:String(i+1), file_index:i, orders:[], orders_total:0 }))
    v.mock({items:many,state:'completed'})
    await v.sendFiles(drop,'drop',many.map((_,i) => '虚构-'+i+'.zip'))
    await quick.getByRole('button',{name:'全部 12',exact:true}).waitFor()
    assert.equal(v.jobs[3].fields.length,12)
    await control('清空本批').click()
    await tabs.getByRole('link',{name:'企业发票夹'}).click()
    await page.waitForURL('**/invoice/folder')
    await page.getByRole('heading',{name:'企业发票夹',exact:true}).waitFor()
    await page.locator('.invoice-check-page').waitFor({state:'detached'})
    assert.equal(await quick.count(),0)
    await page.getByText('临时核验请切换到「发票报销核验」。',{exact:false}).waitFor()
    await tabs.getByRole('link',{name:'发票报销核验',exact:true}).click()
    await page.waitForURL('**/invoice/quick-check')
    await upload.waitFor()
    assert.equal(await upload.count(),1)
    assert.ok(v.jobs.every(job => job.csrf === 'fixture-token'))
    assert.equal(v.deletes.length,4)
    assert.ok(!v.requests.some(path=>/ingest|invoice-oa|invoice\/batch/.test(path)))
    assert.deepEqual(v.errors,[])
    await v.context.close()

    const n = await fixture(browser,['use.invoice_folder'])
    const secure = n.page.getByRole('region',{name:'发票报销核验'})
    await n.page.goto(origin + '/invoice/quick-check')
    n.mock({items:[{...bill, orders:[order,{...other, order_number:'••••9006', order_number_masked:true}]}],state:'completed'})
    await secure.getByRole('button',{name:'选择文件核验',exact:true}).waitFor()
    await secure.locator('input[type=file]').setInputFiles([sample('虚构.pdf')])
    await secure.getByText('••••9006',{exact:true}).waitFor()
    assert.doesNotMatch(await secure.innerText(), /BX-2026|示例公司|申报 2026-12/)
    assert.equal(await secure.getByRole('button',{name:/复制 OA 表单号/}).count(),0)
    assert.deepEqual(n.errors,[])
    await n.context.close()

    const denied = await fixture(browser,['use.invoice_batch'])
    await denied.page.goto(origin + '/invoice/quick-check')
    await denied.page.waitForURL('**/invoice')
    await denied.page.getByRole('button',{name:/上传发票到公司服务器识别/}).waitFor()
    assert.equal(await denied.page.getByRole('link',{name:'发票报销核验',exact:true}).count(),0)
    assert.ok(!denied.requests.some(path=>path.startsWith(prefix)))
    await denied.context.close()
  } finally { await browser.close() }
})
