// 构建后的真实法规列表与抽屉：网络仅允许虚构同源，正文均为虚构。
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { chromium } = require('playwright-core')
test('法规名称按本机实际条目读取，区分已收录、仅目录和读取失败', async () => {
  const dist = path.resolve(__dirname, '../dist')
  const browser = await chromium.launch({executablePath:process.env.CHROME_BIN, args:['--no-sandbox']})
  try {
    const page = await browser.newPage()
    page.setDefaultTimeout(5000)
    const calls = []
    let granted = true
    const rows = ['示例规程甲', '示例规程乙', '示例规程丙'].map((title,i) =>
      ({id:i+1,title,has_fulltext:false,status:'valid',category:'法律',source:'import'}))
    const origin='https://laws-fixture.invalid'
    await page.route('**/*',async r => {
      const u = new URL(r.request().url())
      if(u.origin !== origin)return r.abort()
      if(!u.pathname.startsWith('/api/v1/')){
        const f = path.resolve(dist, r.request().resourceType()==='document'?'index.html':'.'+u.pathname)
        return f.startsWith(dist+path.sep)&&fs.existsSync(f)?r.fulfill({path:f}):r.fulfill({status:404})
      }
      const p=u.pathname.slice(7)
      let json={items:[]},status=200
      if(p==='/auth/me')json={user:{id:'fixture',username:'fixture',permissions:granted ? ['content.laws'] : ['sys.lawsync'],must_change_password:false},alerts:[],csrf_token:'test',version:'3.9.1'}
      else if(p==='/auth/notice')json={ip:null,at:null}
      else if(p==='/auth/announcements/next')return r.fulfill({contentType:'application/json',body:'null'})
      else if(p==='/admin/laws')json={items:rows,counts:{total:3},total:3}
      else if(p==='/admin/settings/laws')json={refs_enabled:false}
      else if(p.endsWith('/fulltext')){
        calls.push(p)
        if(p.includes('/1/'))json={articles:[{seq:1,text:'第一条 虚构正文仅用于验证。'}]}
        else if(p.includes('/2/'))json={articles:[]}
        else {status=503;json={message:'示例临时错误'}}
      }
      return r.fulfill({status,json})
    })
    await page.goto(origin+'/settings/laws')
    await page.waitForURL(origin+'/laws')
    await page.getByRole('link',{name:'法规库',exact:true}).waitFor()
    assert.equal(await page.getByText('更新设置').count(),0)
    await page.getByRole('textbox',{name:'搜索法规'}).fill('虚构正文')
    const searched = page.waitForResponse(r => new URL(r.url()).searchParams.get('q') === '虚构正文')
    await page.getByRole('button',{name:'搜索',exact:true}).click()
    await searched
    for(const [i,title] of rows.map(r=>r.title).entries()){
      await page.getByRole('button',{name:title,exact:true}).click()
      const drawer=page.getByRole('dialog',{name:title})
      if(i===0) await drawer.locator('mark.current').filter({hasText:'虚构正文'}).waitFor()
      else await drawer.getByText(i===1?'本机仅有此版本的目录，尚无已确认生效的正文。':'未能读取全文，请重试。',{exact:true}).waitFor()
      if(i===2)assert.equal(await drawer.getByRole('button',{name:'重试'}).count(),1)
      await page.keyboard.press('Escape')
      await drawer.waitFor({state:'hidden'})
    }
    granted = false
    await page.goto(origin+'/laws')
    await page.waitForURL(url => url.pathname !== '/laws')
    assert.equal(await page.getByRole('button',{name:rows[0].title}).count(),0)
    await page.goto(origin+'/settings/laws')
    await page.getByRole('button',{name:'同步并补齐原文'}).waitFor()
    assert.equal(await page.getByRole('switch',{name:'法规库自动更新'}).count(),1)
    assert.equal(await page.getByText('查阅法规原文').count(),0)
    assert.deepEqual(calls, rows.map(r=>'/admin/laws/'+r.id+'/fulltext'))
  } finally {await browser.close()}
})

test('全库与本页分开统计，补全文排队、失败、确认与下一批不混淆', { timeout: 60000 }, async () => {
  const dist = path.resolve(__dirname, '../dist')
  const browser = await chromium.launch({executablePath:process.env.CHROME_BIN, args:['--no-sandbox']})
  try {
    const page = await browser.newPage({ viewport: { width: 1366, height: 768 } })
    page.setDefaultTimeout(12000)
    const origin = 'https://batch-fixture.invalid'
    const errors = [], writes = [], filters = []
    let state = 'idle'
    const batch = { id: 'sample', kind: 'sync', status: 'pending', created_at: '2026-01-01T01:00:00Z',
      added: 0, changed: 0, skipped: 0, unchanged: 40, batch: { matched: 1, failed: 1, eligible: 3 } }
    const row = { id: 1, title: '虚构目录甲', status: 'valid', category: '法律', source: 'sync', has_fulltext: false }
    page.on('pageerror', e => errors.push(e.message))
    await page.route('**/*', async r => {
      const u = new URL(r.request().url())
      if (u.origin !== origin) return r.abort()
      if (!u.pathname.startsWith('/api/v1/')) {
        const f = path.resolve(dist, r.request().resourceType()==='document'?'index.html':'.'+u.pathname)
        return f.startsWith(dist+path.sep)&&fs.existsSync(f)?r.fulfill({path:f}):r.fulfill({status:404})
      }
      const p = u.pathname.slice(7)
      if (r.request().method() !== 'GET') writes.push(p)
      let json = { items: [] }
      if (p === '/auth/me') json = { user: {id:'sample', username:'sample', permissions:['content.laws','sys.lawsync'], must_change_password:false}, alerts:[], csrf_token:'test', version:'3.9.5' }
      else if (p === '/auth/notice') json = {ip:null,at:null}
      else if (p === '/auth/announcements/next') return r.fulfill({contentType:'application/json',body:'null'})
      else if (p === '/admin/laws/coverage') {
        const n = state === 'applied' ? 10 : 9
        json = { items: [{status:'valid',category:'行政法规',total:30,readable:n-1,indexed:7},
          {status:'amended',category:'法律',total:10,readable:1,indexed:0}] }
      } else if (p === '/admin/laws') {
        const filter = u.searchParams.get('fulltext')
        filters.push(filter)
        const n = state === 'applied' ? 10 : 9
        json = {items:[row], counts:{total:40, valid:30, amended:10}, readable:{total:n,valid:n-1}, total:filter==='missing'?40-n:40}
      } else if (p === '/admin/settings/laws') json = {refs_enabled:false}
      else if (p === '/admin/settings/lawsync') {
        json = { enabled:true, interval:'weekly', running:state==='running', queue_state:state, progress:state==='running'?{total:2,matched:1,failed:0}:undefined,
          last_status: state === 'idle' ? null : {ok:true, at:batch.created_at}, last_run_at:batch.created_at }
        if (state === 'running') state = 'pending'
      } else if (p === '/admin/lawsync/run') {
        state = 'running'; json = {queued:true}
      } else if (p === '/admin/law-imports') json = {items:['pending','applied'].includes(state)?[batch]:[]}
      else if (p === '/admin/law-imports/sample') json = {...batch, diff: {fulltext_failed:[{title:'虚构目录乙', reason:'全文下载失败'}]}}
      else if (p === '/admin/law-imports/sample/apply') {
        state = batch.status = 'applied'; json = batch
      }
      return r.fulfill({json})
    })
    await page.goto(origin+'/laws')
    await page.getByText('查询结果 40 条 · 本页可读 0 / 1').waitFor()
    await page.getByText('全部收录状态',{exact:true}).click()
    await page.getByRole('option',{name:'仅目录'}).click()
    await page.getByText('查询结果 31 条 · 本页可读 0 / 1').waitFor()
    assert.equal(filters.at(-1),'missing')
    assert.deepEqual(writes,[])
    await page.getByRole('link',{name:'更新设置'}).click()
    await page.getByText('9 / 40',{exact:true}).waitFor()
    await page.getByText('8 / 30',{exact:true}).waitFor()
    const run = page.getByRole('button',{name:'同步并补齐原文'})
    await run.click()
    await page.getByText('已排队，等待后台开始同步，可离开本页').waitFor()
    await page.getByText('已处理 1 / 2 部，匹配 1 部，失败 0 部。可离开本页').waitFor()
    const dialog = page.getByRole('dialog',{name:'法规库更新差异'})
    await dialog.getByText('本轮尝试 2 部全文，匹配 1 部，失败 1 部。').waitFor()
    await dialog.getByText(/虚构目录乙.*全文下载失败/).waitFor()
    assert.equal(await run.isDisabled(),true)
    assert.deepEqual(writes,['/admin/lawsync/run'])
    assert.equal(await page.getByText('9 / 40',{exact:true}).count(),1)
    await dialog.getByRole('button',{name:'确认生效'}).click()
    await page.locator('.el-message-box').getByRole('button',{name:'确认生效'}).click()
    await page.getByText('10 / 40',{exact:true}).waitFor()
    await dialog.getByRole('button',{name:'关闭',exact:true}).last().click()
    await dialog.waitFor({state:'hidden'})
    assert.equal(await run.isEnabled(),true)
    assert.deepEqual(writes,['/admin/lawsync/run','/admin/law-imports/sample/apply'])
    assert.deepEqual(errors,[])
  } finally { await browser.close() }
})
