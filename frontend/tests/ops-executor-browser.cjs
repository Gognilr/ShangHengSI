// Built shared Vue settings page, isolated synthetic host responses. No real service or credential.
const {chromium}=require('playwright-core'),fs=require('node:fs'),path=require('node:path')
const test=require('node:test'),assert=require('node:assert/strict')
const ORIGIN='https://executor-fixture.invalid',DIST=path.resolve(__dirname,'../dist'),owner='33000000-0000-4000-8000-000000000001'
const jid='7000000000004000b000000000000001',stamp='2026-12-09T01:02:03Z'
const terminal={job_id:jid,target_id:'worker',action:'restart',state:'succeeded',code:'OK'}
const summary={target_id:'worker',sampled_lines:11,errors:1,warnings:2,other:8,truncated:true}
const available={version:'3.9-fixture',observed_at:stamp,uptime_seconds:3600,
 process:{cpu_seconds:21,cpu_percent:null,rss_bytes:4096},memory:{used_bytes:1024,limit_bytes:8192},disks:[],
 queue:{queued:0,running:0},services:[{id:'app',state:'running',evidence:'API_REQUEST'}],models_available:true,models:[],
 host:{state:'available',cpu_percent:25,memory_used_bytes:512,memory_total_bytes:4096,disk_free_bytes:2048,disk_total_bytes:8192},
 host_services:[{id:'worker',state:'running',health:'healthy',actions:['restart']},
                {id:'db',state:'running',health:'healthy',actions:[]},
                {id:'translator',state:'disabled',health:'unknown',actions:[]}],
 diagnostics:{state:'available',reason:'AGENT_SUMMARY'}}
async function shot(page,name){
 const dir=process.env.O01_SCREENSHOTS;if(!dir)return
 fs.mkdirSync(dir,{recursive:true});await page.evaluate(()=>document.fonts.ready);await page.waitForTimeout(550)
 await page.screenshot({path:path.join(dir,name+'.png')})
}
test('合成宿主：不提供数据库重启，繁忙须停下，收据不确定时仅回读既有作业',async()=>{
 const b=await chromium.launch({executablePath:process.env.CHROME_BIN,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']})
 try{for(const desktop of [false,true]){
  const ctx=await b.newContext({viewport:{width:1440,height:960},colorScheme:desktop?'dark':'light',
    reducedMotion:desktop?'reduce':'no-preference',serviceWorkers:'block'})
  const p=await ctx.newPage();p.setDefaultTimeout(12000)
  let speech=false, speechOps=0
  const speechId = "8000000000004000b000000000000002"
  let busy=true,submitted=false,polled=0,execs=0,previews=0,logs=0
  const outside=[],errors=[]
  p.on('pageerror',e=>errors.push(e.message))
  await p.addInitScript(d=>{localStorage.setItem('si.appearance',JSON.stringify({shell:d?'night':'light',fx:d?'off':'full',fs:d?'xl':'md'}))
    if(d)window.__TAURI_INTERNALS__={invoke:async()=>null}},desktop)
  await ctx.route('**/*',async r=>{
    const u=new URL(r.request().url());if(u.origin!==ORIGIN){outside.push(u.origin);return r.abort()}
    if(!u.pathname.startsWith('/api/v1/')){
      if(r.request().resourceType()==='document')return r.fulfill({path:path.join(DIST,'index.html')})
      const f=path.resolve(DIST,'.'+u.pathname)
      return f.startsWith(DIST+path.sep)&&fs.existsSync(f)?r.fulfill({path:f}):r.fulfill({status:404})
    }
    const ep=u.pathname.slice(7),payload=r.request().postDataJSON(),method=r.request().method()
    let body={items:[]},code=200
    if(ep==='/auth/announcements/next')body=null
    else if(ep==='/auth/me')body={user:{id:owner,username:'operator',display_name:'虚构运维员',roles:[],permissions:['sys.ops'],must_change_password:false},alerts:[],csrf_token:'fixture',version:'3.9'}
    else if(ep==='/admin/ops/windows-release')body={available:false,version:null}
    else if(ep==='/admin/ops/status')body={...available,host_services:[...available.host_services,{
      id:'transcriber',state:speech?'running':'stopped',health:'unknown',actions:speech?['stop']:['start']}]}
    else if(ep==='/admin/ops/services/preview' && payload?.target_id==='transcriber'){
      assert.equal(payload.action,speech?'stop':'start')
      body={...payload,job_id:speechId,preview_token:'speech-'+payload.action,expires_at:new Date(Date.now()+120000).toISOString(),disconnect_expected:false}
    }else if(ep==='/admin/ops/services/execute' && payload?.target_id==='transcriber'){
      const a=speech?'stop':'start';assert.deepEqual(payload,{action:a,target_id:'transcriber',confirm:true,preview_token:'speech-'+a})
      speech=!speech;speechOps++;body={job_id:speechId,target_id:'transcriber',action:a,state:'succeeded',code:'OK'}
    }
    else if(ep==='/admin/ops/jobs')body={items:submitted?[terminal]:[]}
    else if(ep==='/admin/ops/logs/worker'){logs++;body=summary}
    else if(ep==='/admin/ops/services/preview'){
      assert.deepEqual(payload,{action:'restart',target_id:'worker'});previews++
      if(busy){code=409;body={code:'OPS_BUSY',message:'任务繁忙，未执行变更。'}}
      else body={...payload,job_id:jid,preview_token:'synthetic-preview-only',expires_at:new Date(Date.now()+120000).toISOString(),disconnect_expected:false}
    }else if(ep==='/admin/ops/services/execute'){
      assert.deepEqual(payload,{action:'restart',target_id:'worker',confirm:true,preview_token:'synthetic-preview-only'})
      submitted=true;execs++;code=202;body={...terminal,state:'unconfirmed',code:'PENDING_CONFIRMATION'}
    }else if(ep==='/admin/ops/jobs/'+jid){polled++;body=terminal}
    else if(ep.startsWith('/admin/ops/'))throw Error('unexpected privileged request '+ep)
    if(['/admin/ops/services/preview','/admin/ops/services/execute'].includes(ep))assert.equal(method,'POST')
    return r.fulfill({status:code,contentType:'application/json',body:JSON.stringify(body)})
  })
  try{
    await p.goto(ORIGIN+'/settings/ops')
    const choose=p.getByRole('button',{name:'重启后台任务',exact:true}),confirm=p.getByRole('button',{name:'确认执行',exact:true})
    await choose.waitFor()
    assert.equal(await p.getByRole('button',{name:/重启数据库|启动翻译服务/}).count(),0)
    assert.equal(previews+execs+logs,0)
    await p.getByRole('button',{name:'查看后台任务日志摘要',exact:true}).click()
    await p.waitForFunction(()=>document.body.innerText.includes('11'));assert.equal(logs,1)
    await choose.click();await p.waitForFunction(()=>document.body.innerText.includes('本次操作未获准'))
    assert.equal(execs,0);assert.equal(await confirm.isVisible(),false)
    busy=false;await choose.click();await confirm.waitFor();assert.equal(execs,0)
    await shot(p,(desktop?'desktop-dark-xl':'web-light')+'-executor-confirm')
    await confirm.click()
    for(let i=0;i<40&&!submitted;i++)await p.waitForTimeout(50)
    assert.equal(execs,1)
    await p.reload();await choose.waitFor()
    for(let i=0;i<40&&!polled;i++)await p.waitForTimeout(100)
    assert.ok(polled>=1);assert.equal(execs,1);assert.equal(previews,2)
    await p.getByText(/已完成|执行成功|已成功/).first().waitFor()
    await shot(p,(desktop?'desktop-dark-xl':'web-light')+'-executor-recovered')
    for(const [action,next,n] of [['启动','停止',0],['停止','启动',1]]){
      const toggle=p.getByRole('button',{name:action+'语音转写',exact:true})
      await toggle.click();await confirm.waitFor();assert.equal(speechOps,n)
      await confirm.click()
      await p.getByRole('button',{name:next+'语音转写',exact:true}).waitFor()
      assert.equal(speechOps,n+1)
    }
    assert.deepEqual(outside,[]);assert.deepEqual(errors,[])
  }finally{await ctx.close()}
 }}finally{await b.close()}
})
