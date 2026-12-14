// 构建后的「设置 → 发票与 OA」实际路由。仅截获本站请求，不连接 OA 或真实商衡。
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs'), path = require('node:path')
const { chromium } = require('playwright-core')
const origin = 'https://settings-fixture.invalid', dist = path.resolve(__dirname, '../dist')
const prefix = '/admin/invoice-oa'
const config = prefix+'/config', testUrl = prefix+'/test-connection', addressUrl = prefix+'/address-status'
const connectionUrl = prefix+'/connection', sourcesUrl = prefix+'/sources', diagnosticUrl = prefix+'/diagnose-workflow'
const initial = {sources_revision:'b'.repeat(64),connection:null, templates:[], field_defaults:{}, http_confirmed:false, http_revision:'a'.repeat(64)}
const fakeAddress = 'http://fixture.internal/seeyon'
test('连接区保存 HTTP 确认后规范化、回读、重开与独立诊断；换地址或撤回不发送', () => exercise(false))
test('后台同步：启用不回填、恢复按公司、暂停后重新读取、两种主题与视口', () => exercise(true))
test('首次配置：第二家公司选单、确认起始日、启用和单独恢复之间不越步', () => exercise(false,true))
async function exercise(syncOnly,firstRun=false) {
  const browser = await chromium.launch({executablePath:process.env.CHROME_BIN, args:['--no-sandbox','--disable-dev-shm-usage']})
  try {
    const ctx = await browser.newContext({viewport:{width:1366,height:768},serviceWorkers:'block'})
    const page = await ctx.newPage(), requests = [], faults = []
    let allowed = false, failReadback = false, state = initial
    let failSync = false
    let sync = {today:'2026-02-14',live_allowed:false,templates:[],blocked_reason:null,revision:'c'.repeat(64)}
    if (syncOnly) {
      allowed = true
      state = {...initial,http_confirmed:true,connection:{base_url:fakeAddress,rest_username:'mock',login_name:'mock-reader',enabled:true,password_set:true}}
      sync.templates = ['虚构北辰新材料股份有限公司','虚构乙'].map((company,i)=>({company,template_id:'mock'+i,enabled:true,paused:true,
        history_start:i===0?'2026-01-01':null,covered_from:null,covered_to:null,last_success_at:null,next_retry_at:null,
        failure_count:0,ocr_start_hour:null,ocr_end_hour:null,tasks:[],issues:[],order_count:0,invoice_count:0}))
      state.templates = sync.templates.map((t,i)=>({company:t.company,template_code:'MOCK_'+i,enabled:true,
        field_map:{},paid_values:['已支付'],unconfirmed_values:['待支付']}))
    }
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
      else if (p === prefix+'/sync') {
        if (failSync) { status=503; body={code:'unavailable'} }
        else body=sync
      }
      else if ([prefix+'/sync/switch',prefix+'/sync/mock0',prefix+'/sync/mock1',prefix+'/revoke-http'].includes(p)) {
        const payload = r.request().postDataJSON()
        requests.push({m,p,payload})
        if (p === prefix+'/revoke-http') {
          state = {...state,http_confirmed:false,http_revision:'e'.repeat(64)}
          body = state
        } else {
          if (payload.revision !== sync.revision) faults.push('过期版本')
          if (p.endsWith('/switch')) {
            if (payload.confirmed !== true) faults.push('未确认')
            sync.live_allowed = payload.enabled
            sync.templates.forEach(t=>{ t.paused = true })
          } else {
            const row = sync.templates[p.endsWith('mock1')?1:0]
            for (const key of ['paused','history_start','ocr_start_hour','ocr_end_hour']) if (key in payload) row[key] = payload[key]
          }
          sync.revision = sync.revision === 'c'.repeat(64) ? 'd'.repeat(64) : 'c'.repeat(64)
          body = sync
        }
      }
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
          if (payload.save_http_revision !== state.http_revision) faults.push('未提交明文确认版本')
          state = {...state,http_confirmed:payload.allow_http,http_revision:'b'.repeat(64),
            connection:{base_url:fakeAddress,rest_username,login_name,enabled,password_set:true}}
          body = state
        } else if (p === sourcesUrl) {
          state = {...state,templates:payload.templates}
          if (firstRun) sync.templates = state.templates.map((t,i)=>({template_id:'mock'+i,company:t.company,
            enabled:t.enabled,paused:true,history_start:null,covered_from:null,covered_to:null,failure_count:0,
            next_retry_at:null,ocr_start_hour:null,ocr_end_hour:null,tasks:[],issues:[],order_count:0,invoice_count:0}))
          body = state
        } else if (p === diagnosticUrl) {
          const steps = ['network','rest_login','flow_list','flow_detail','mapping','attachments','bound_login','download']
          body = {status:'unverified',steps:steps.map((key,i)=>({
            key,status:i<3?'passed':'unverified',code:i<3?'OK':i===3?'SAMPLE_NOT_SELECTED':'NOT_RUN',
          })),field_verified:false}
          if (payload.picker && 'offset' in payload.picker) {
            const more = payload.picker.offset === 2
            body.samples = {revision:'e'.repeat(64),total:3,skipped:0,next_offset:more?3:2,
              items: (more ? [2] : [0,1]).map(index=>({index,order_number:'MOCK-00'+index,proof:String(index).repeat(64)}))}
          } else if (payload.picker?.index === 0) {
            body.steps[3].code = 'SAMPLE_LIST_CHANGED'
          } else if (payload.picker) {
            body = {status:'passed',steps:steps.map(key=>({key,status:'passed',code:'OK'})),field_verified:false}
          }
        } else if (failReadback) { failReadback=false; status=503 }
        else body = state
      }
      return r.fulfill({status,contentType:'application/json',body:JSON.stringify(body)})
    })
    await page.goto(origin+'/settings/invoice-oa')
    const nav = name => page.getByRole('navigation',{name:'OA 设置步骤'}).getByRole('button',{name,exact:true}).click()
    const section = name => page.locator('section.setting-section').filter({has:page.getByRole('heading',{name,exact:true})})
    const conn = section('OA 服务器连接'), tpl = section('发票查重 · OA 来源流程'), diag = section('所选来源诊断')
    const run = conn.getByRole('button',{name:'测试只读连接'}), save = conn.getByRole('button',{name:'保存并验证连接'})
    const address = conn.getByLabel('OA 基础地址'), consent = conn.getByRole('checkbox',{name:'已获准在受控内网使用 HTTP'})
    const saveSources = tpl.getByRole('button',{name:'保存来源流程'}), runDiagnostic = diag.getByRole('button',{name:'诊断所选来源'})
    if (syncOnly) {
      const area = section('后台同步与历史覆盖')
      const enable = area.getByRole('button',{name:'启用后台同步'})
      const pause = area.getByRole('button',{name:'暂停后台同步'})
      const resumes = area.getByRole('button',{name:'恢复同步'})
      const dialog = page.getByRole('dialog')
      await enable.waitFor()
      assert.equal(await resumes.first().isEnabled(),false)
      await enable.focus()
      await page.keyboard.press('Enter')
      await dialog.getByRole('button',{name:'取消'}).click()
      await dialog.waitFor({state:'hidden'})
      assert.equal(requests.filter(x=>x.m==='PUT').length,0)
      await enable.click()
      await dialog.getByRole('button',{name:'确认启用'}).click()
      await dialog.waitFor({state:'hidden'})
      await pause.waitFor()
      assert.equal(requests.filter(x=>x.m==='PUT').length,1)
      assert.ok(sync.templates.every(t=>t.paused))
      assert.equal(await resumes.first().isEnabled(),true)
      assert.equal(await resumes.last().isEnabled(),false)
      for (const width of [1366,1440]) for (const theme of ['light','dark']) {
        await page.setViewportSize({width,height:820})
        await page.evaluate(t=>{document.documentElement.dataset.shell=t==='dark'?'night':'light'},theme)
        await area.locator('[data-oa-switch]').scrollIntoViewIfNeeded()
        assert.ok(await area.evaluate(el=>el.scrollWidth<=el.clientWidth+1))
        if (process.env.LEDGER_SHOTS) await area.screenshot({path:path.join(process.env.LEDGER_SHOTS,`oa-switch-${width}-${theme}.png`)})
        await resumes.first().click()
        await dialog.getByText(sync.templates[0].company,{exact:true}).waitFor()
        await dialog.getByText(sync.templates[0].history_start,{exact:true}).waitFor()
        if (process.env.LEDGER_SHOTS) await dialog.screenshot({path:path.join(process.env.LEDGER_SHOTS,`oa-resume-${width}-${theme}.png`),animations:'disabled'})
        if (theme === 'light') await dialog.getByRole('button',{name:'取消'}).click()
        else await page.keyboard.press('Escape')
        await dialog.waitFor({state:'hidden'})
        assert.equal(requests.filter(x=>x.m==='PUT').length,1)
      }
      await resumes.first().click()
      await dialog.getByRole('button',{name:'恢复同步'}).click()
      await dialog.waitFor({state:'hidden'})
      await area.getByRole('button',{name:'暂停同步',exact:true}).waitFor()
      assert.deepEqual(sync.templates.map(t=>t.paused),[false,true])
      const first = area.locator('article').first()
      const second = area.locator('article').last()
      const refetch = () => page.evaluate(()=>window.dispatchEvent(new Event('focus')))
      Object.assign(sync.templates[0],{covered_from:'2026-01-01',covered_to:'2026-01-07',order_count:18,invoice_count:22,
        history_receipt:{start:'2026-01-01',end:'2026-01-07',returned:18,at:'2026-02-13T23:30:00Z',review:false},
        incremental_receipt:{start:'2026-02-12',end:'2026-02-14',returned:0,at:'2026-02-14T00:55:00Z',review:false},
        last_success_at:'2026-02-14T00:55:00Z',tasks:[{mode:'history',status:'running'},{mode:'unpaid',status:'queued'}]})
      Object.assign(sync.templates[1],{paused:false,history_start:'2026-01-03',covered_from:'2026-01-03',covered_to:'2026-01-11',
        order_count:3,invoice_count:2,tasks:[{mode:'incremental',status:'queued'}]})
      await refetch()
      await first.getByText(/历史回溯执行中.*待支付复查排队中/).waitFor()
      await first.getByText('2026-01-01 至 2026-01-07',{exact:true}).waitFor()
      await first.getByText('2026-02-12 至 2026-02-14 · 返回 0 单',{exact:true}).waitFor()
      await first.getByText('报销单 18 · 去重发票 22').waitFor()
      await second.getByText('近期扫描排队中').waitFor()
      assert.ok(!(await second.innerText()).includes('返回 0 单'))
      if (process.env.LEDGER_SHOTS) {
        for (const width of [1366,1440]) for (const theme of ['light','night']) {
          await page.setViewportSize({width,height:768})
          await page.evaluate(t=>{document.documentElement.dataset.shell=t},theme)
          await page.locator('.oa .entry-title').scrollIntoViewIfNeeded()
          await page.screenshot({path:path.join(process.env.LEDGER_SHOTS,'oa-overview-'+width+'-'+theme+'.png'),animations:'disabled'})
          assert.ok(await area.evaluate(el=>el.scrollWidth<=el.clientWidth+1))
        }
      }
      await first.getByRole('button',{name:'查看记录'}).click()
      await first.getByText(/上次历史回溯.*返回 18 单/).waitFor()
      await first.getByRole('button',{name:'编辑策略'}).click()
      await first.locator('.el-switch__core').click()
      Object.assign(sync.templates[1],{tasks:[{mode:'incremental',status:'stale'}],failure_count:1,
        issues:[{mode:'history',reason:'ocr'}],next_retry_at:'2026-02-14T01:30:00Z',
        history_slice:{start:'2026-01-11',end:'2026-01-17',processed:3,total:6},
        gap_from:'2026-01-12',discovered_to:'2026-01-19'})
      await refetch()
      await second.getByText(/心跳超时/).waitFor()
      await second.getByText(/已处理 3 \/ 6 单/).waitFor()
      await second.getByText(/不计入连续覆盖/).waitFor()
      await second.getByText(/等待文字识别资源/).waitFor()
      assert.ok(await first.getByRole('switch',{name:'限制历史图片文字识别时段'}).isChecked())
      await first.getByRole('button',{name:'保存策略'}).click()
      await first.getByText(/选择不同的起止整点/).waitFor()
      await first.getByRole('button',{name:'取消编辑'}).click()
      await second.getByRole('button',{name:'选单验证'}).click()
      await diag.getByText('虚构乙',{exact:true}).first().waitFor()
      await nav('服务器连接')
      await conn.getByText(/地址已放行。此处仅核对访问许可/).waitFor()
      await conn.getByLabel('REST 账号').fill('edited-test-user')
      failSync = true
      await refetch()
      await area.getByText(/不能确认当前状态/).waitFor()
      assert.equal(await pause.isEnabled(),false)
      assert.equal(await conn.getByLabel('REST 账号').inputValue(),'edited-test-user')
      failSync = false
      await refetch()
      await area.getByText(/不能确认当前状态/).waitFor({state:'hidden'})
      assert.equal(await conn.getByLabel('REST 账号').inputValue(),'edited-test-user')
      assert.equal(requests.filter(x=>x.m==='PUT').length,2)
      assert.equal(requests.filter(x=>[diagnosticUrl,testUrl].includes(x.p)).length,0)
      await nav('同步进度')
      await pause.click()
      await dialog.getByRole('button',{name:'确认暂停'}).click()
      await enable.waitFor()
      await page.reload()
      await enable.waitFor()
      assert.ok(sync.templates.every(t=>t.paused))
      assert.equal(requests.filter(x=>x.m==='PUT').length,3)
      assert.deepEqual(faults,[])
      await ctx.close()
      return
    }
    await address.fill(fakeAddress+'/')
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
    if (firstRun) await conn.locator('.el-switch__core').click()
    await save.click()
    await conn.getByText('OA 连接已验证并保存').waitFor()
    assert.equal(requests.filter(x=>x.p===testUrl).length,1)
    assert.equal(requests.find(x=>x.p===connectionUrl).payload.allow_http,true)
    assert.equal(requests.find(x=>x.p===connectionUrl).payload.base_url,fakeAddress+'/')
    assert.equal(await address.inputValue(),fakeAddress)
    assert.equal('templates' in requests.find(x=>x.p===connectionUrl).payload,false)
    assert.equal(await conn.getByLabel('REST 密码').inputValue(),'')
    assert.equal(await consent.isChecked(),true)
    await conn.getByRole('button',{name:'下一步：设置来源'}).click()
    await tpl.getByRole('button',{name:'添加来源流程'}).click()
    await tpl.getByLabel('公司显示名').fill('虚构甲公司')
    await tpl.getByLabel('OA 模板编号').fill('MOCK_A')
    if (firstRun) {
      await tpl.locator('.el-switch__core').first().click()
      await tpl.getByRole('button',{name:'添加来源流程'}).click()
      await tpl.getByLabel('公司显示名').last().fill('虚构乙公司')
      await tpl.getByLabel('OA 模板编号').last().fill('MOCK_B')
      await tpl.locator('.el-switch__core').last().click()
      await saveSources.click()
      await tpl.getByText('来源流程已保存',{exact:true}).waitFor()
      await tpl.getByRole('button',{name:'下一步：选单验证'}).click()
      for (const [label,value] of [['选择起始日','2026-01-01'],['选择结束日','2026-01-07']]) {
        const input = diag.getByPlaceholder(label)
        await input.fill(value)
        await input.press('Tab')
      }
      await diag.getByRole('button',{name:'查询已结束报销单'}).click()
      await diag.getByRole('radio',{name:/MOCK-001/}).check()
      await diag.getByRole('button',{name:'验证详情和附件'}).click()
      await diag.getByRole('button',{name:'下一步：查看同步策略'}).click()
      const area = section('后台同步与历史覆盖'), second = area.locator('article').last()
      const date = second.getByPlaceholder('选择已确认日期')
      await date.waitFor()
      assert.equal(await date.inputValue(),'')
      assert.ok(requests.filter(x=>x.p===diagnosticUrl).every(x=>x.payload.template.template_code==='MOCK_B'))
      const writes=()=>requests.filter(x=>x.p.startsWith(prefix+'/sync/') && x.m==='PUT')
      assert.equal(writes().length,0)
      await date.fill('2025-12-01'); await date.press('Tab')
      await second.getByRole('button',{name:'保存策略'}).click()
      await second.getByText(/同步策略已保存/).waitFor()
      assert.equal(writes()[0].payload.history_start,'2025-12-01')
      assert.equal('paused' in writes()[0].payload,false)
      assert.equal(sync.live_allowed,false)
      await area.getByRole('button',{name:'启用后台同步'}).click()
      const dialog=page.getByRole('dialog')
      await dialog.getByRole('button',{name:'确认启用'}).click()
      await dialog.waitFor({state:'hidden'})
      assert.ok(sync.templates.every(t=>t.paused))
      await second.getByRole('button',{name:'恢复同步'}).click()
      await dialog.getByText('虚构乙公司').waitFor()
      await dialog.getByText('2025-12-01').waitFor()
      await dialog.getByRole('button',{name:'恢复同步'}).click()
      await second.getByText('等待下一轮').waitFor()
      assert.deepEqual(sync.templates.map(t=>t.paused),[true,false])
      assert.deepEqual(writes().map(x=>x.p.split('/').at(-1)),['mock1','switch','mock1'])
      assert.deepEqual(faults,[])
      await ctx.close()
      return
    }
    await saveSources.click()
    await tpl.getByText('来源流程已保存',{exact:true}).waitFor()
    const sourceRequest = requests.find(x=>x.p===sourcesUrl).payload
    assert.deepEqual(Object.keys(sourceRequest).sort(),['expected_base_url','sources_revision','templates'])
    assert.equal(sourceRequest.sources_revision,initial.sources_revision)
    assert.equal(sourceRequest.templates.length,1)
    assert.equal(requests.filter(x=>x.p===testUrl).length,1)
    await page.reload()
    await nav('服务器连接'); await consent.waitFor({state:'attached'})
    assert.equal(await consent.isChecked(),true)
    await conn.getByRole('button',{name:'下一步：设置来源'}).click()
    await tpl.getByRole('button',{name:'添加来源流程'}).click() // 乙公司草稿未完成
    await tpl.getByRole('button',{name:'下一步：选单验证'}).click()
    const start = diag.getByPlaceholder('选择起始日'), end = diag.getByPlaceholder('选择结束日')
    await start.fill('2026-01-01'); await start.press('Tab')
    await end.fill('2026-01-07'); await end.press('Tab')
    const query = diag.getByRole('button',{name:'查询已结束报销单'})
    const verify = diag.getByRole('button',{name:'验证详情和附件'})
    const filter = diag.getByRole('textbox',{name:'筛选报销单号'})
    const diagnosticRequests = () => requests.filter(x=>x.p===diagnosticUrl)
    await query.click()
    await filter.waitFor()
    assert.equal(await verify.isEnabled(),false)
    assert.deepEqual(diagnosticRequests()[0].payload.picker,{offset:0})
    assert.equal(diagnosticRequests()[0].payload.template.template_code,'MOCK_A')
    assert.equal(diagnosticRequests()[0].payload.allow_http,true)
    await filter.fill('mock-002')
    await diag.getByText(/已读取的单号中没有匹配项/).waitFor()
    await diag.getByRole('button',{name:'继续读取'}).click()
    const radio = diag.getByRole('radio',{name:/MOCK-002/})
    await radio.waitFor()
    assert.deepEqual(diagnosticRequests()[1].payload.picker,{offset:2,revision:'e'.repeat(64)})
    await radio.focus()
    await page.keyboard.press('Space')
    assert.equal(await verify.isEnabled(),true)
    assert.equal(diagnosticRequests().length,2)
    for (const width of [1366,1440]) for (const theme of ['light','night']) {
      await page.setViewportSize({width,height:820})
      await page.evaluate(t=>{document.documentElement.dataset.shell=t},theme)
      await verify.scrollIntoViewIfNeeded()
      assert.ok(await diag.evaluate(el=>el.scrollWidth<=el.clientWidth+1))
      if (process.env.LEDGER_SHOTS) {
        await page.setViewportSize({width,height:1240})
        await diag.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}))
        await diag.screenshot({path:path.join(process.env.LEDGER_SHOTS,`oa-sample-${width}-${theme}.png`),animations:'disabled'})
      }
    }
    await verify.click()
    await diag.locator('ol li').last().getByText('已验证').waitFor()
    assert.deepEqual(diagnosticRequests()[2].payload.picker,{index:2,revision:'e'.repeat(64),proof:'2'.repeat(64)})
    assert.ok(!JSON.stringify(diagnosticRequests()).includes('MOCK-002'))
    assert.ok(await page.evaluate(()=>![location.href,JSON.stringify(localStorage),JSON.stringify(sessionStorage)].join('').includes('MOCK-002')))
    await filter.fill('MOCK-000')
    assert.equal(await verify.isEnabled(),false)
    assert.equal(await diag.getByText('已验证',{exact:true}).count(),3) // 只保留列表阶段回执
    assert.equal(await diag.locator('ol li').last().getByText('已验证').count(),0)
    await diag.getByRole('radio',{name:/MOCK-000/}).check()
    await verify.click()
    await diag.locator('[data-oa-feedback="diagnose"]').getByText(/列表或本次查询条件已变化/).waitFor()
    await filter.waitFor({state:'hidden'})
    await query.click()
    await filter.waitFor()
    await end.fill('2026-01-08'); await end.press('Tab')
    await filter.waitFor({state:'hidden'})
    await diag.getByRole('button',{name:'仅查列表或手填流程 ID'}).click()
    await diag.getByLabel('OA 数字流程 ID').fill('MOCK_DOC1')
    await diag.getByText('仅支持 1 至 32 位数字，可带负号；不是报销单号。').waitFor()
    await runDiagnostic.click()
    assert.equal(diagnosticRequests().length,5)
    await diag.getByLabel('OA 数字流程 ID').fill('')
    await runDiagnostic.click()
    await diag.getByText('未选择获授权的样本。').waitFor()
    const selected = diagnosticRequests()[5].payload
    assert.equal(selected.template.template_code,'MOCK_A')
    assert.equal(selected.allow_http,true)
    assert.equal('templates' in selected || 'password' in selected || 'sample_flow_id' in selected,false)
    await page.getByText('后台同步未启用',{exact:true}).waitFor()
    // 只读回本区，不清除另一块草稿，也不重复提交。
    await nav('公司来源')
    await tpl.getByRole('button',{name:'移除此草稿'}).click()
    failReadback=true
    await saveSources.click()
    const readback=tpl.getByText('已保存，待核对',{exact:true})
    await readback.waitFor()
    assert.equal(await saveSources.isEnabled(),false)
    await tpl.getByRole('button',{name:'重新读取来源'}).click()
    await tpl.getByText('来源流程已保存',{exact:true}).waitFor()
    assert.equal(requests.filter(x=>x.p===sourcesUrl).length,2)
    await nav('服务器连接')
    assert.equal(await consent.isChecked(),true)
    if (process.env.LEDGER_SHOTS) await conn.screenshot({path:path.join(process.env.LEDGER_SHOTS,'oa-http-grant.png')})
    await nav('选单验证')
    await diag.getByRole('button',{name:'返回按报销单号选取'}).click()
    for (const other of ['http://other.internal/seeyon','http://fixture.internal:8080/seeyon','https://fixture.internal/seeyon']) {
      await nav('服务器连接')
      await address.fill(other)
      await nav('选单验证')
      await query.click()
      await nav('服务器连接')
      await address.fill(fakeAddress)
      assert.equal(await consent.isChecked(),false)
      await page.reload()
      await nav('服务器连接'); await consent.waitFor({state:'attached'})
      assert.equal(await consent.isChecked(),true)
    }
    await conn.getByText('已获准在受控内网使用 HTTP',{exact:true}).click()
    await conn.getByRole('button',{name:'撤回并暂停同步'}).click()
    await page.locator('.el-popconfirm').getByRole('button',{name:'确认撤回'}).click()
    await conn.getByText('已撤回 HTTP 确认并暂停后台同步。').waitFor()
    assert.deepEqual(Object.keys(requests.find(x=>x.p===prefix+'/revoke-http').payload).sort(),['expected_base_url','http_revision'])
    await page.reload()
    await nav('服务器连接'); await consent.waitFor({state:'attached'})
    assert.equal(await consent.isChecked(),false)
    await conn.getByText('已获准在受控内网使用 HTTP',{exact:true}).click()
    await nav('选单验证')
    await query.click()
    await diag.getByText('请先在连接区保存此地址的内网 HTTP 传输确认。').waitFor()
    assert.equal(diagnosticRequests().length,6)
    assert.equal(requests.filter(x=>x.p===connectionUrl).length,1)
    assert.deepEqual(faults,[])
    await ctx.close()
  } finally { await browser.close() }
}
