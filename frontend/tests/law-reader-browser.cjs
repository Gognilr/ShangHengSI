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
      if(p==='/auth/me')json={user:{id:'fixture',username:'fixture',permissions:['content.laws'],must_change_password:false},alerts:[],csrf_token:'test',version:'3.9.1'}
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
    for(const [i,title] of rows.map(r=>r.title).entries()){
      await page.getByRole('button',{name:title,exact:true}).click()
      const drawer=page.getByRole('dialog',{name:title})
      await drawer.getByText(['第一条 虚构正文仅用于验证。','本机仅有此版本的目录，尚无已确认生效的正文。','未能读取全文，请重试。'][i],{exact:true}).waitFor()
      if(i===2)assert.equal(await drawer.getByRole('button',{name:'重试'}).count(),1)
      await page.keyboard.press('Escape')
      await drawer.waitFor({state:'hidden'})
    }
    assert.deepEqual(calls, rows.map(r=>'/admin/laws/'+r.id+'/fulltext'))
  } finally {await browser.close()}
})
