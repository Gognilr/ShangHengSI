// 构建后的「设置 → 发票与 OA」实际路由。仅截获本站请求，不连接 OA 或真实商衡。
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs'), path = require('node:path')
const { chromium } = require('playwright-core')
const origin = 'https://settings-fixture.invalid', dist = path.resolve(__dirname, '../dist')
const config = '/admin/invoice-oa/config', testUrl = '/admin/invoice-oa/test-connection'
const initial = {connection:null, templates:[], field_defaults:{}}
test('地址未获准时在测试处说明；通过后保存、回读；诊断或回读失败不冒充成功', async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_BIN, args:['--no-sandbox','--disable-dev-shm-usage']})
  try {
    const ctx = await browser.newContext({viewport:{width:1366,height:768},serviceWorkers:'block'})
    const page = await ctx.newPage(), requests = [], faults = []
    let allowed = false, failReadback = false, state = initial
    page.setDefaultTimeout(10_000)
    page.on('pageerror', e => faults.push(e.message))
    await ctx.route('**/*', async r => {
      const u = new URL(r.request().url())
      if (u.origin !== origin) { faults.push('跨域请求'); return r.abort() }
      if (!u.pathname.startsWith('/api/v1/')) {
        const file = path.resolve(dist,'.'+u.pathname)
        if (r.request().resourceType() === 'document') return r.fulfill({path:path.join(dist,'index.html')})
        return file.startsWith(dist+path.sep) && fs.existsSync(file) ? r.fulfill({path:file}) : r.fulfill({status:404})
      }
      const p = u.pathname.slice(7), m = r.request().method()
      let body = {items:[]}, status = 200
      if (p === '/auth/me') body = {user:{id:'00000000-0000-4000-8000-000000000022', username:'fixture',display_name:'虚构经办',roles:[],permissions:['sys.invoice_oa'],must_change_password:false},alerts:[],csrf_token:'fixture',version:'3.9.1'}
      else if (p === '/auth/notice') body = {ip:null,at:null}
      else if (p === '/auth/announcements/next') body = null
      else if (p === '/auth/release-notes') body = {user_id:'00000000-0000-4000-8000-000000000022',server_version:'3.9.1',items:[],pending_version:null}
      else if (p === '/admin/invoice-oa/sync') body = {live_allowed:false,templates:[]}
      else if (p === config || p === testUrl) {
        requests.push(m+' '+p)
        if (p === testUrl) {
          status = allowed ? 200 : 403
          body = allowed ? {ok:true} : {code:'OA_ORIGIN_NOT_ALLOWED', message:'虚构错误'}
        } else if (m === 'PUT') {
          const {base_url,rest_username,login_name,enabled,templates} = r.request().postDataJSON()
          state = {connection:{base_url,rest_username,login_name,enabled,password_set:true},templates,field_defaults:{}}
          body = state
        } else if (failReadback) { failReadback=false; status=503 }
        else body = state
      }
      return r.fulfill({status,contentType:'application/json',body:JSON.stringify(body)})
    })
    await page.goto(origin+'/settings/invoice-oa')
    const section = name => page.locator('section.setting-section').filter({has:page.getByRole('heading',{name,exact:true})})
    const conn = section('只读连接'), tpl = section('报销模板'), diag = section('分步诊断')
    const run = conn.getByRole('button',{name:'测试只读连接'}), save = tpl.getByRole('button',{name:'保存连接与模板'})
    await conn.getByLabel('OA 基础地址').fill('https://fixture.internal/seeyon')
    await conn.getByLabel('REST 账号').fill('mock')
    await conn.getByLabel('REST 密码').fill('fixture-only')
    await conn.getByLabel('绑定人员').fill('mock-reader')
    await run.click()
    const block = conn.getByRole('alert')
    await block.waitFor()
    assert.match(await block.innerText(), /尚未连接 OA.*部署管理员/)
    assert.equal(await block.evaluate(el => {const r=el.getBoundingClientRect();return r.top>=0 && r.bottom<=innerHeight}), true)
    assert.equal(await save.isEnabled(), false)
    await tpl.getByRole('button',{name:'添加公司模板'}).click()
    await tpl.getByLabel('公司显示名').fill('虚构甲公司')
    await tpl.getByLabel('模板编号').fill('MOCK_A')
    assert.equal(await block.count(),1) // 无关的模板编辑不能抹掉连接错误
    allowed=true; await run.click()
    await conn.getByRole('status').filter({hasText:'测试不保存配置'}).waitFor()
    assert.equal(requests.filter(x=>x.startsWith('PUT')).length,0)
    await save.click()
    await tpl.getByText('连接与模板配置已保存并重新读取').waitFor()
    assert.deepEqual(requests.slice(-2), ['PUT '+config, 'GET '+config])
    assert.equal(await conn.getByLabel('REST 密码').inputValue(),'')
    await diag.getByRole('button',{name:'测试所选报销模板'}).click()
    await diag.getByRole('alert').filter({hasText:'日期范围'}).waitFor()
    await run.click(); await conn.getByRole('status').filter({hasText:'测试不保存配置'}).waitFor()
    failReadback=true
    await save.click()
    const readback=tpl.getByText('已保存，待核对',{exact:true})
    await readback.waitFor()
    assert.equal(await save.isEnabled(),false)
    await tpl.getByRole('button',{name:'重新读取配置'}).click()
    await tpl.getByLabel('公司显示名').waitFor()
    assert.equal(await readback.count(),0)
    assert.deepEqual(faults,[])
    await ctx.close()
  } finally { await browser.close() }
})
