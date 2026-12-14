// Node 24；构建后使用外置 playwright-core 与 CHROME_BIN。全程虚构文件和同源模拟服务。
const assert = require('node:assert/strict')
const { existsSync, readFileSync } = require('node:fs')
const { resolve, sep } = require('node:path')
const { test } = require('node:test')
const { chromium } = require('playwright-core')
const dist = resolve(__dirname, '../dist')
const origin = 'https://invoice-print.invalid'
const owner = '00000000-0000-4000-8000-000000000019'
const row = (seq, total) => ({ seq, total, number:String(seq), code:'', kind:'虚构票', hints:[], files:[],
  sources:[{source_id:String(seq),page:1}], amount:total, tax:'0.00' })

test('页面导入、分组排版、混纸预览、组内操作与输出', async () => {
  const { default: lib } = await import('../dist/invoice-print/pdf-lib.mjs')
  async function pdf(name, w, h) {
    const doc = await lib.PDFDocument.create()
    doc.addPage([w*72/25.4,h*72/25.4]).drawRectangle({x:20,y:45,width:120,height:44})
    return { name, mimeType:'application/pdf', buffer:Buffer.from(await doc.save()) }
  }
  const a = await pdf('A.pdf',210,297)
  const files = [a, {...a,name:'A2.pdf'}, await pdf('B.pdf',240,140), await pdf('C.pdf',297,210)]
  const browser = await chromium.launch({ executablePath:process.env.CHROME_BIN, args:['--no-sandbox','--disable-dev-shm-usage'] })
  try {
    for (const desktop of [false,true]) {
      const context = await browser.newContext({serviceWorkers:'block',viewport:{width:1366,height:768}})
      const page = await context.newPage()
      const errors = [], uploads = []
      page.on('pageerror', err => errors.push(err.message))
      page.on('response',res => { if (res.status() === 404) errors.push(res.url()) })
      page.on('console', msg => {
        if (msg.type() === 'error' && !msg.text().includes('401')) errors.push(msg.text())
      })
      page.setDefaultTimeout(7000)
      await page.addInitScript(desktop => {
        window.prints = []
        window.showSaveFilePicker = undefined
        window.print = () => {
          window.prints.push([...document.querySelectorAll('[data-si-invoice-print] img')].map(img => img.naturalWidth))
          window.dispatchEvent(new Event('afterprint'))
        }
        if (desktop) window.__TAURI_INTERNALS__ = { invoke:async cmd => {
          if (cmd === 'desktop_print_window') { window.bridgePrinted = true; window.print() }
          return null
        }}
      },desktop)
      let logged = desktop
      await context.route('**/*', async route => {
        const u = new URL(route.request().url())
        if (u.origin !== origin) { errors.push('外部请求'); return route.abort() }
        if (u.pathname === '/branding/company-logo.png') return route.fulfill({path:resolve(dist,'icons/icon-192.png')})
        if (!u.pathname.startsWith('/api/v1/')) {
          const file = resolve(dist,'.' + decodeURIComponent(u.pathname))
          if (route.request().resourceType() === 'document') return route.fulfill({path:resolve(dist,'index.html')})
          return file.startsWith(dist+sep) && existsSync(file) ? route.fulfill({path:file}) : route.fulfill({status:404})
        }
        const path = u.pathname.slice(7)
        let json = { items:[],total:0 }
        if (path === '/auth/me') {
          if (!logged) return route.fulfill({status:401,json:{}})
          json = { user:{id:owner,username:'mock',display_name:'虚构经办',roles:[],permissions:['use.export'],must_change_password:false},
            csrf_token:'fixture-only',alerts:[],version:'3.9-fixture' }
        } else if (path === '/auth/announcements/next') return route.fulfill({contentType:'application/json',body:'null'})
        else if (path === '/auth/release-notes') json = {user_id:owner,server_version:'3.9.6',items:[],pending_version:null}
        else if (path === '/invoice/windows-client') json = { version:'1.0.0' }
        else if (path === '/invoice/batches') { uploads.push(path); json = { id:'a'.repeat(32) } }
        else if (path.startsWith('/invoice/batches/')) json = { id:'a'.repeat(32),status:'done',progress:{done:4,total:4},
          expires_at:new Date(Date.now()+600000).toISOString(),rows:[row(1,'0.10'),row(2,'0.20'),row(3,'-0.05'),row(4,'0.00')],
          summary:{count:4,amount:'0.25',total:'0.25',hinted:0,tax:'0.00'} }
        return route.fulfill({json})
      })
      const q = selector => page.locator(selector)
      const button = name => page.getByRole('button',{name,exact:true})
      const tabs = q('nav[aria-label="纸型分组"]')
      const tab = name => tabs.getByRole('button',{name})
      const proof = async name => {
        if (process.env.INVOICE_TEST_EVIDENCE) await page.screenshot({path:resolve(process.env.INVOICE_TEST_EVIDENCE,name+'.png')})
      }
      try {
        if (!desktop) {
          await page.goto(origin+'/login')
          await q('a[href$="Invoice-x64-ocr-setup.exe"]').waitFor()
          logged = true
        }
        await page.goto(origin+'/invoice')
        await q('.windows-download').waitFor()
        assert.deepEqual(await q('.windows-download a').evaluateAll(links => links.map(a=>a.pathname.split('/').pop())),
          ['ShanghengInvoice-x64-ocr-setup.exe','ShanghengInvoice-x64-ocr-portable.zip'])
        await q('input[type=file]').first().setInputFiles(files)
        await q('.stage img').first().waitFor()
        assert.equal(await q('.face').count(),4)
        assert.equal(await button('打印本组').count(),0)
        await q('.preview button').filter({hasText:'全部'}).click()
        await q('.grid article').nth(2).locator('img').waitFor()
        const ratios = await q('.grid .sheet').evaluateAll(els=>els.map(el=>el.offsetWidth/el.offsetHeight))
        assert.ok(Math.abs(ratios[0]-210/297)<.015 && Math.abs(ratios[2]-240/140)<.015 && Math.abs(ratios[3]-297/210)<.015)
        const card = q('article').nth(2)
        await card.click()
        assert.equal(await card.evaluate(el=>el.classList.contains('current')),true)
        const before = await q('.grid .sheet').first().evaluate(el=>el.offsetWidth)
        await button('放大预览').click()
        assert.ok(await q('.grid .sheet').first().evaluate(el=>el.offsetWidth)>before)
        await button('125%').click()
        await proof('mixed')
        await card.dblclick()
        assert.match(await q('article').innerText(),/第 3 页 · 凭证纸/)
        await tab('A4 纵向').focus()
        await page.keyboard.press('Enter')
        await button('2×1').click()
        assert.ok(await page.getByLabel('裁切线').isChecked())
        await q('.face').first().getByLabel('下移').click()
        assert.match(await q('.face').first().innerText(),/A2.pdf/)
        await q('.face').first().getByLabel('旋转 90°').click()
        assert.match(await q('.face').first().innerText(),/90°/)
        const marker = q('.slot-marker').first()
        await marker.waitFor()
        const box = await marker.boundingBox()
        await page.mouse.move(box.x+20,box.y+20); await page.mouse.down()
        await page.mouse.move(box.x+25,box.y+23); await page.mouse.up()
        await button('放大票面').click()
        assert.match(await q('.fine').innerText(),/105%/)
        await button('重置').click()
        for (const width of [1366,1440]) for (const theme of ['light','night']) {
          await page.setViewportSize({width,height:768})
          await page.evaluate(theme=>document.documentElement.dataset.shell=theme,theme)
          await q('.stage img').first().waitFor()
          assert.ok(await q('.workspace').evaluate(el => el.scrollWidth<=el.clientWidth+1 &&
            el.querySelector('footer').getBoundingClientRect().bottom<=innerHeight))
          await page.evaluate(() => Promise.all(document.getAnimations().filter(a=>a instanceof CSSTransition).map(a=>a.finished.catch(()=>{}))))
          await proof(theme+width)
        }
        await tab('凭证纸').click()
        assert.equal(await button('1×1').getAttribute('aria-pressed'),'true')
        await page.getByLabel('输出纸型').selectOption('custom')
        await page.getByLabel('自定义宽度').fill('0')
        assert.ok(await button('打印本组').isDisabled())
        await page.getByLabel('自定义宽度').fill('220')
        await page.getByLabel('自定义高度').fill('150')
        assert.match(await q('article').innerText(),/220 × 150/)
        await button('打印本组').click()
        await button('确认本组出纸').click()
        assert.equal(await page.evaluate(()=>!!window.bridgePrinted),desktop)
        assert.deepEqual(await page.evaluate(()=>window.prints),[[Math.round(220*300/25.4)]])
        if (!desktop) {
          const download = page.waitForEvent('download')
          await button('另存 PDF').click()
          const saved = await lib.PDFDocument.load(readFileSync(await (await download).path()))
          assert.equal(saved.getPageCount(),1)
          assert.ok(Math.abs(saved.getPage(0).getHeight()*25.4/72-150)<.01)
        }
        await tab('A4 纵向').click()
        assert.equal(await button('2×1').getAttribute('aria-pressed'),'true')
        await page.getByLabel('批量份数').fill('2')
        await button('应用份数').click()
        assert.equal(await q('.face').filter({hasText:'2 份'}).count(),2)
        await button('查重').click()
        await button('仅勾选重复项').click()
        assert.equal(await q('.face input:checked').count(),1)
        assert.deepEqual(uploads,[])
        await q('.bulk .danger').click()
        await q('.el-dialog .el-button--danger').click()
        await tab('全部 3').waitFor()
        await tab('凭证纸').click()
        assert.match(await q('.face').innerText(),/1 份/)
        await q('.face select').selectOption('landscape')
        await tab('A4 横向 2').waitFor()
        await page.getByText('发票清单',{exact:true}).first().click()
        await button('生成清单').click()
        await q('.total-value').waitFor()
        await page.getByText('排版打印',{exact:true}).first().click()
        await tab('A4 横向').click()
        assert.match(await q('.amount').innerText(),/−¥0\.05/)
        assert.equal(uploads.length,1)
        assert.deepEqual(errors,[])
      } catch (error) {
        await proof('failure')
        throw Error(`${error.message} · ${errors.join(',')} · ${(await q('body').innerText()).slice(-450)}`)
      } finally { await context.close() }
    }
  } finally { await browser.close() }
})
