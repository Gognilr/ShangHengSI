// 正式构建路由，两个独立浏览器上下文共用虚构账号回执；不连接业务服务器或 Windows 主机。
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { chromium } = require('playwright-core')
const catalog = require('../../backend/app/auth/release_notes.json')
const dist = path.resolve(__dirname, '../dist')
const origin = 'https://release-notes-fixture.invalid'
const out = process.env.RELEASE_SCREENSHOTS
const note = catalog.find(n => n.version === '3.9.0')
const candidate = catalog.find(n => n.version === '3.9.5')
const pause = ms => new Promise(r => setTimeout(r, ms))

test('首次进入、双端回执、历史和不可打扰场景', async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN, headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] })
  const receipts = new Set(), writes = [], outside = [], errors = []
  async function client({ id='fixture-a', desktop=false, version='3.9.0', forced=false, slow=false, offline=false }={}) {
    const ctx = await browser.newContext({ viewport: { width: desktop ? 1366 : 1440, height: 900 }, reducedMotion: 'reduce', serviceWorkers: 'block' })
    const page = await ctx.newPage()
    page.setDefaultTimeout(5500)
    page.on('pageerror', e => errors.push(e.message))
    await page.addInitScript(({desktop}) => {
      localStorage.setItem('si.appearance', JSON.stringify({ shell:desktop ? 'night' : 'light', fx:'off', fs:desktop ? 'lg' : 'md' }))
      if (desktop) Object.defineProperty(window, '__TAURI_INTERNALS__', { value: { invoke: async () => null } })
    }, { desktop })
    let reads = 0
    await ctx.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url())
      if (url.origin !== origin) { outside.push(url.origin); return route.abort() }
      if (!url.pathname.startsWith('/api/v1/')) {
        if (req.resourceType() === 'document') return route.fulfill({ path: path.join(dist, 'index.html') })
        const file = path.resolve(dist, '.' + decodeURIComponent(url.pathname))
        return file.startsWith(dist + path.sep) && fs.existsSync(file) ? route.fulfill({ path: file }) : route.fulfill({status:404})
      }
      const p = url.pathname.slice('/api/v1'.length)
      const user = { id, display_name:'演示用户', username:id, roles:['普通用户'], permissions:['use.assistant','use.review'], must_change_password:forced }
      let body = { items:[] }
      if (p === '/auth/me') body = { user, version, alerts:[], csrf_token:'synthetic' }
      // 没有未读的管理员通知时服务端返回 null；不能用通用列表响应制造一个阻挡更新说明的弹窗。
      else if (p === '/auth/announcements/next') body = null
      else if (p === '/auth/release-notes') {
        reads++
        if (offline) return route.fulfill({ status:503, json:{message:'暂不可用'} })
        if (slow) await pause(800)
        body = { user_id:id, server_version:version, items:version === candidate.version ? [candidate,note] : [note], pending_version:version === note.version && !receipts.has(id) ? version : null }
      } else if (p === '/auth/release-notes/3.9.0/ack') {
        assert.equal(req.method(), 'POST'); assert.equal(req.headers()['x-csrf-token'], 'synthetic')
        receipts.add(id); writes.push(id); return route.fulfill({ status:204 })
      } else if (p === '/auth/notice') body = { at:null, ip:null }
      else if (p === '/auth/sessions') body = []
      else if (p.endsWith('/stats')) body = { masked:0, blocked:0, calls:0, today_calls:0, daily_cap:0 }
      else if (p === '/tasks/fictional-review') return route.fulfill({ status:404, json:{code:'NOT_FOUND', message:'虚构任务不存在'} })
      return route.fulfill({ json:body })
    })
    return { page, ctx, reads:() => reads, go: pathname => page.goto(origin + pathname), modal:page.getByRole('dialog',{name:'版本更新 · V3.9.0'}) }
  }
  async function capture(page, name) {
    if (out) { fs.mkdirSync(out, { recursive:true }); await page.evaluate(() => document.fonts.ready); await page.screenshot({ path:path.join(out, name + '.png') }) }
  }
  try {
    const a = await client()
    await a.go('/assistant'); await a.modal.waitFor()
    assert.equal(await a.modal.getByText('仅 Windows').count(), 1)
    assert.equal(await a.modal.locator('li').count(), note.changes.length)
    await capture(a.page, 'web-first-open')
    await a.modal.getByRole('button',{name:'知道了'}).click()
    await a.modal.waitFor({state:'hidden'}); assert.deepEqual(writes, ['fixture-a'])
    await a.ctx.close()

    const desktop = await client({ desktop:true })
    await desktop.go('/assistant'); await desktop.page.locator('.greet-title').waitFor(); await pause(450)
    assert.ok(desktop.reads() > 0); assert.equal(await desktop.modal.count(), 0)
    await desktop.go('/settings/personal'); const history = desktop.page.locator('details').filter({ hasText:note.title })
    await history.locator('summary').click(); await history.getByText(note.changes[0].title).waitFor()
    await history.scrollIntoViewIfNeeded(); await capture(desktop.page, 'windows-history')
    assert.deepEqual(writes, ['fixture-a']); await desktop.ctx.close()

    // 原界面以桌面布局为主；此浮层必须在窄视口内读完、关闭，不必横向寻找按钮。
    const narrow = await client({id:'fixture-narrow'})
    await narrow.page.setViewportSize({width:390,height:844})
    await narrow.go('/assistant'); await narrow.modal.waitFor()
    const panel = await narrow.page.locator(".el-dialog:visible").boundingBox(), button = await narrow.modal.getByRole('button',{name:'知道了'}).boundingBox()
    assert.ok(panel && panel.x >= 15 && panel.x + panel.width <= 375, JSON.stringify(panel))
    assert.ok(button && button.x >= 0 && button.x + button.width <= 390 && button.y + button.height <= 844)
    await capture(narrow.page, 'web-narrow-first-open')
    await narrow.ctx.close()

    const b = await client({id:'fixture-b', desktop:true})
    await b.go('/assistant'); await b.modal.waitFor(); await capture(b.page, 'windows-first-open')
    await b.page.keyboard.press('Escape'); await b.modal.waitFor({state:'hidden'})
    assert.deepEqual(writes, ['fixture-a','fixture-b']); await b.ctx.close()

    const patch = await client({ id:'fixture-patch', version:'3.9.1' })
    await patch.go('/assistant'); await patch.page.locator('.greet-title').waitFor(); await pause(450)
    assert.ok(patch.reads() > 0); assert.equal(await patch.modal.count(), 0); await patch.ctx.close()

    // 本次小版本只记历史，不主动弹窗或产生已读回执。
    assert.equal(candidate.announce, false)
    const silent = await client({ id:'fixture-silent', version:candidate.version })
    await silent.go('/assistant'); await silent.page.locator('.greet-title').waitFor(); await pause(450)
    assert.ok(silent.reads() > 0); assert.equal(await silent.page.getByRole('dialog').count(), 0)
    await silent.go('/settings/personal')
    const entry = silent.page.locator('details').filter({ hasText:candidate.title })
    await entry.locator('summary').click()
    await entry.getByText(candidate.changes[0].title, { exact:true }).waitFor()
    assert.equal(await entry.locator('li').count(), candidate.changes.length)
    assert.deepEqual(writes,['fixture-a','fixture-b']); await silent.ctx.close()

    const work = await client({id:'fixture-working'})
    await work.go('/review/fictional-review'); await pause(500)
    assert.equal(work.reads(),0); assert.equal(await work.modal.count(),0); await work.ctx.close()

    const reset = await client({id:'fixture-reset', forced:true})
    await reset.go('/assistant'); await reset.page.waitForURL('**/login*')
    assert.equal(reset.reads(),0); assert.equal(await reset.modal.count(),0); await reset.ctx.close()

    const typing = await client({id:'fixture-typing', slow:true})
    await typing.go('/assistant'); const draft = typing.page.locator('textarea').first()
    await draft.fill('虚构草稿'); await pause(1300)
    assert.ok(typing.reads() > 0); assert.equal(await typing.modal.count(),0); assert.equal(await draft.inputValue(),'虚构草稿'); await typing.ctx.close()

    const offline = await client({id:'fixture-offline', offline:true})
    await offline.go('/assistant'); await offline.page.locator('.greet-title').waitFor(); await pause(450)
    assert.ok(offline.reads() > 0); assert.equal(await offline.modal.count(),0); await offline.ctx.close()
    assert.deepEqual(writes,['fixture-a','fixture-b']); assert.deepEqual(outside,[]); assert.deepEqual(errors,[])
  } finally { await browser.close() }
})
