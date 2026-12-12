// 构建后的「设置 → 发票与 OA」实际路由。仅截获本站请求，不连接 OA 或真实商衡。
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs'), path = require('node:path')
const { chromium } = require('playwright-core')
const origin = 'https://settings-fixture.invalid', dist = path.resolve(__dirname, '../dist')
const prefix = '/admin/invoice-oa'
const config = prefix+'/config', testUrl = prefix+'/test-connection', addressUrl = prefix+'/address-status'
const connectionUrl = prefix+'/connection', sourcesUrl = prefix+'/sources', diagnosticUrl = prefix+'/diagnose-workflow'
const initial = {connection:null, templates:[], field_defaults:{}}
test('HTTP 确认、独立保存、只诊断所选来源及回读失败均走真实设置页', async () => {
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
      else if (p === prefix+'/sync') body = {live_allowed:false,templates:[]}
      else if ([config,testUrl,addressUrl,connectionUrl,sourcesUrl,diagnosticUrl].includes(p)) {
        const payload = m === 'GET' ? null : r.request().postDataJSON()
        requests.push({m,p,payload})
        if (p === testUrl) {
          status = allowed ? 200 : 403
          body = allowed ? {ok:true} : {code:'OA_ORIGIN_NOT_ALLOWED', message:'虚构错误'}
        } else if (p === addressUrl) {
          body = {status:allowed ? 'allowed' : 'not_configured', requires_http_confirmation:true}
        } else if (p === connectionUrl) {
          const {base_url,rest_username,login_name,enabled} = payload
          state = {...state,connection:{base_url,rest_username,login_name,enabled,password_set:true}}
          body = state
        } else if (p === sourcesUrl) {
          state = {...state,templates:payload.templates}
          body = state
        } else if (p === diagnosticUrl) {
          const steps = ['network','rest_login','flow_list','flow_detail','mapping','attachments','bound_login','download']
          body = {status:'unverified',steps:steps.map((key,i)=>({
            key,status:i<3?'passed':'unverified',code:i<3?'OK':i===3?'SAMPLE_NOT_SELECTED':'NOT_RUN',
          })),field_verified:false}
        } else if (failReadback) { failReadback=false; status=503 }
        else body = state
      }
      return r.fulfill({status,contentType:'application/json',body:JSON.stringify(body)})
    })
    await page.goto(origin+'/settings/invoice-oa')
    const section = name => page.locator('section.setting-section').filter({has:page.getByRole('heading',{name,exact:true})})
    const conn = section('OA 服务器连接'), tpl = section('发票查重 · OA 来源流程'), diag = section('所选来源诊断')
    const run = conn.getByRole('button',{name:'测试只读连接'}), save = conn.getByRole('button',{name:'保存并验证连接'})
    const address = conn.getByLabel('OA 基础地址'), consent = conn.getByRole('checkbox',{name:'已获准在受控内网使用 HTTP'})
    const saveSources = tpl.getByRole('button',{name:'保存来源流程'}), runDiagnostic = diag.getByRole('button',{name:'诊断所选来源'})
    const fakeAddress = 'http://fixture.internal/seeyon'
    await address.fill(fakeAddress)
    await conn.getByLabel('REST 账号').fill('mock')
    await conn.getByLabel('REST 密码').fill('fixture-only')
    await conn.getByLabel('绑定人员').fill('mock-reader')
    await conn.getByText('商衡服务器尚未配置 OA 允许地址，请联系部署管理员。').waitFor()
    await run.click()
    await conn.getByRole('alert').filter({hasText:'明文传输风险'}).waitFor()
    assert.equal(requests.filter(x=>x.p===testUrl).length,0)
    await conn.getByText('已获准在受控内网使用 HTTP',{exact:true}).click()
    assert.equal(await consent.isChecked(),true)
    await run.click()
    const block = conn.getByRole('alert').filter({hasText:'尚未连接 OA'})
    await block.waitFor()
    assert.match(await block.innerText(), /尚未连接 OA.*部署管理员/)
    assert.equal(await block.evaluate(el => {const r=el.getBoundingClientRect();return r.top>=0 && r.bottom<=innerHeight}), true)
    assert.equal(requests.filter(x=>x.m==='PUT').length,0)
    // 之前的验连失败不妨碍直接保存；服务端只核验本次待保存的连接。
    allowed=true
    await save.click()
    await conn.getByText('OA 连接已验证并保存').waitFor()
    assert.equal(requests.filter(x=>x.p===testUrl).length,1)
    assert.equal(requests.find(x=>x.p===connectionUrl).payload.allow_http,true)
    assert.equal('templates' in requests.find(x=>x.p===connectionUrl).payload,false)
    assert.equal(await conn.getByLabel('REST 密码').inputValue(),'')
    assert.equal(await consent.isChecked(),true)
    await tpl.getByRole('button',{name:'添加来源流程'}).click()
    await tpl.getByLabel('公司显示名').fill('虚构甲公司')
    await tpl.getByLabel('OA 模板编号').fill('MOCK_A')
    await saveSources.click()
    await tpl.getByText('来源流程已保存',{exact:true}).waitFor()
    const sourceRequest = requests.find(x=>x.p===sourcesUrl).payload
    assert.deepEqual(Object.keys(sourceRequest).sort(),['expected_base_url','templates'])
    assert.equal(sourceRequest.templates.length,1)
    assert.equal(requests.filter(x=>x.p===testUrl).length,1)
    await tpl.getByRole('button',{name:'添加来源流程'}).click() // 乙公司草稿未完成
    const start = diag.getByPlaceholder('选择起始日'), end = diag.getByPlaceholder('选择结束日')
    await start.fill('2026-01-01'); await start.press('Tab')
    await end.fill('2026-01-07'); await end.press('Tab')
    await diag.getByLabel('OA 数字流程 ID').fill('MOCK_DOC1')
    await diag.getByText('仅支持 1 至 32 位数字，可带负号；不是报销单号。').waitFor()
    await runDiagnostic.click()
    assert.equal(requests.filter(x=>x.p===diagnosticUrl).length,0)
    await diag.getByLabel('OA 数字流程 ID').fill('')
    await runDiagnostic.click()
    await diag.getByText('未选择获授权的样本。').waitFor()
    const selected = requests.find(x=>x.p===diagnosticUrl).payload
    assert.equal(selected.template.template_code,'MOCK_A')
    assert.equal(selected.allow_http,true)
    assert.equal('templates' in selected || 'password' in selected || 'sample_flow_id' in selected,false)
    await page.getByText('后台同步未启用',{exact:true}).waitFor()
    // 只读回本区，不清除另一块草稿，也不重复提交。
    await tpl.getByRole('button',{name:'移除此草稿'}).click()
    failReadback=true
    await saveSources.click()
    const readback=tpl.getByText('已保存，待核对',{exact:true})
    await readback.waitFor()
    assert.equal(await saveSources.isEnabled(),false)
    await tpl.getByRole('button',{name:'重新读取来源'}).click()
    await tpl.getByText('来源流程已保存',{exact:true}).waitFor()
    assert.equal(requests.filter(x=>x.p===sourcesUrl).length,2)
    assert.equal(await consent.isChecked(),true)
    await address.fill('http://other.internal/seeyon')
    await address.fill(fakeAddress)
    assert.equal(await consent.isChecked(),false)
    assert.deepEqual(faults,[])
    await ctx.close()
  } finally { await browser.close() }
})
