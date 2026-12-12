/* Built shared Vue application. Entire API + package bytes fictional; no request leaves the fixture. */
const {chromium}=require('playwright-core'),test=require('node:test'),assert=require('node:assert/strict')
const crypto=require('node:crypto'),fs=require('node:fs'),path=require('node:path')
const ORIGIN='https://release-fixture.invalid',dist=path.resolve(__dirname,'../dist')
const api='/api/v1/admin/ops',packages=api+'/updates/packages',id='7400000000004000b000000000000001'
const payload=Buffer.from('fictitious offline package bytes, solely for a shared UI fixture'),digest=crypto.createHash('sha256').update(payload).digest('hex')
const expires=new Date(Date.now()+86400000).toISOString(),when='2026-12-09T05:00:00Z'
const status={version:'3.9.0',observed_at:when,uptime_seconds:1,process:{cpu_seconds:0,cpu_percent:null,rss_bytes:48},
 memory:{used_bytes:null,limit_bytes:null},disks:[],queue:{queued:0,running:0},services:[],host:{state:'unavailable'},
 models:[],models_available:false,diagnostics:{state:'unavailable',reason:'NO_EXECUTOR'}}
async function shot(p,mode,name){if(!process.env.O01_SCREENSHOTS)return
 fs.mkdirSync(process.env.O01_SCREENSHOTS,{recursive:true});await p.evaluate(()=>document.fonts.ready);await p.waitForTimeout(450)
 await p.screenshot({path:path.join(process.env.O01_SCREENSHOTS,mode+'-release-'+name+'.png')})}
test('授权明确、丢回执只查询、Caddy人工继续与恢复证据',async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROME_BIN,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']})
 try{for(const desktop of [false,true]){
 const ctx=await browser.newContext({viewport:{width:1440,height:960},colorScheme:desktop?'dark':'light',
   reducedMotion:desktop?'reduce':'no-preference',serviceWorkers:'block'})
 const p=await ctx.newPage(),outside=[],errors=[],unknown=[],mode=desktop?'desktop-dark-xl':'web-light'
 const jobId='1000000000004000b000000000000007',target=desktop?'3.9.1-rc2':'3.9.1',asserted={snapshot_confirmed:true,window_confirmed:true,backup_confirmed:true,recovery_confirmed:true}
 let gate=false,job=null,prepared=0,executed=0,continued=0,reprepared=0,queries=0
 const identity={job_id:jobId,package_id:id,sha256:digest,to_version:target,from_version:'3.9.0'}
 const prep=()=>({...identity,preview_token:'synthetic-token',expires_at:new Date(Date.now()+60000).toISOString(),caddy_review:true})
 const item={id,sha256:digest,expected_bytes:payload.length,received_bytes:payload.length,state:'staged',expires_at:expires};let preflight=0,read=0
 p.setDefaultTimeout(12000);p.on('pageerror',e=>errors.push(e.message))
 await p.addInitScript(d=>{localStorage.setItem('si.appearance',JSON.stringify({shell:d?'night':'light',fx:d?'off':'full',fs:d?'xl':'md'}))
   if(d)window.__TAURI_INTERNALS__={invoke:async()=>null}},desktop)
 await ctx.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url()),q=u.pathname,method=req.method()
   if(u.origin!==ORIGIN){outside.push(u.origin);return route.abort()}
   if(!q.startsWith('/api/')){
     if(req.resourceType()==='document')return route.fulfill({path:path.join(dist,'index.html')})
     const f=path.resolve(dist,'.'+q);return f.startsWith(dist+path.sep)&&fs.existsSync(f)?route.fulfill({path:f}):route.fulfill({status:404})
   }
   if(method==='POST')assert.equal(req.headers()['x-csrf-token'],'fixture-csrf')
   let body={items:[]}
   if(q==='/api/v1/auth/me')body={user:{id:'33000000-0000-4000-8000-000000000001',username:'operator',display_name:'虚构运维员',
      roles:[],permissions:['sys.ops'],must_change_password:false},alerts:[],csrf_token:'fixture-csrf',version:'3.9'}
   else if(q==='/api/v1/auth/announcements/next')return route.fulfill({contentType:'application/json',body:'null'})
   else if(q==='/api/v1/auth/notice')body={at:null,ip:null}
   else if(q==='/api/v1/auth/release-notes')body={user_id:'33000000-0000-4000-8000-000000000001',server_version:'3.9.0',items:[],pending_version:null}
   else if(q===api+'/windows-release'&&method==='GET')body={available:false,version:null}
   else if(q===api+'/status')body=status
   else if(q===packages&&method==='GET'){read++;body={items:item?[item]:[],chunk_bytes:32*1024**2,max_bytes:12*1024**3}}
   else if(q===packages+'/'+id+'/preflight'&&method==='POST'){preflight++;const blocked=desktop
     const checks=['signature','archive','version','base_images','disk','backup','caddy','pve_snapshot','maintenance_window','recovery'].map((key,i)=>({
       id:key,state:i>=7?'manual':(blocked&&key==='caddy'?'blocked':'pass'),code:key==='caddy'&&blocked?'CADDY_REVIEW_REQUIRED':['SIGNATURE_VERIFIED','ARCHIVE_VERIFIED','VERSION_NEWER','BASE_IMAGES_VERIFIED','DISK_SUFFICIENT','BACKUP_VERIFIED','CADDY_UNCHANGED','PVE_SNAPSHOT_REQUIRED','WINDOW_CONFIRMATION_REQUIRED','SSH_RECOVERY_GUIDE'][i]}))
     body={package_id:id,version:target,base_version:'3.9.0',installed_version:'3.9.0',announcement:'本版合成公告',sha256:digest,state:blocked?'blocked':'manual_review',remote_execution:false,checks,checked_at:when}}
   else if(q===api+'/updates/capability'&&method==='GET')body={available:gate}
   else if(q===api+'/updates/jobs'&&method==='GET')body={items:job?[job]:[]}
   else if(q===packages+'/'+id+'/prepare'&&method==='POST'){assert.deepEqual(req.postDataJSON(),asserted);prepared++;body=prep()}
   else if(q===packages+'/'+id+'/execute'&&method==='POST'){assert.deepEqual(req.postDataJSON(),{confirm:true,version:target,preview_token:'synthetic-token'});executed++;job={...identity,state:'manual_caddy',code:'MANUAL_CADDY'};return route.abort('failed')}
   else if(q===api+'/updates/jobs/'+jobId&&method==='GET'){queries++;body=job}
   else if(q===api+'/updates/jobs/'+jobId+'/resume/prepare'&&method==='POST'){reprepared++;assert.deepEqual(req.postDataJSON(),{...asserted,caddy_reviewed:true});body=prep()}
   else if(q===api+'/updates/jobs/'+jobId+'/resume'&&method==='POST'){continued++;assert.deepEqual(req.postDataJSON(),{confirm:true,version:target,preview_token:'synthetic-token'});job={...identity,state:'succeeded',code:'OK'};body=job}
   else if([api+'/logs/app',api+'/logs/web'].includes(q)&&method==='GET')body={target_id:q.split('/').at(-1),sampled_lines:4,errors:1,warnings:1,other:2,truncated:false}
   else if(q.startsWith(api+'/')&&q!==api+'/jobs'){unknown.push([method,q]);return route.abort()}
   return route.fulfill({json:body})
 })
 try{
   const button=(name)=>p.getByRole('button',{name,exact:true})
   await p.goto(ORIGIN+'/settings/ops')
   await button('管理离线更新包').waitFor();assert.equal(read+preflight+executed+continued,0)
   await button('管理离线更新包').click()
   await p.getByText(desktop?'Caddy 配置待核对，不能直接启动服务':'技术预检已返回，仍须现场核对',{exact:true}).waitFor()
   await p.getByText('本版合成公告',{exact:true}).waitFor()
   assert.equal(preflight,1);assert.equal(prepared+executed,0)
   await p.getByText(/此实例未启用受控升级/).waitFor();assert.equal(await button('准备受控升级').count(),0)
   gate=true;await button('刷新升级能力与记录').click();await p.getByText(/逐项核对现场条件后/).waitFor();assert.equal(prepared,0)
   for(const box of await p.locator('.preflight input[type=checkbox]').all())await box.check()
   await p.getByRole('dialog').waitFor();assert.equal(prepared,1);await shot(p,mode,'typed-approval')
   await p.getByRole('textbox',{name:'目标版本号'}).fill('3.9.9');assert.equal(await button('确认提交升级').isEnabled(),false)
   await button('取消').click();await p.getByRole('dialog').waitFor({state:'hidden'});assert.equal(executed,0)
   await button('重新准备确认').click();await p.getByRole('textbox',{name:'目标版本号'}).fill(target);await button('确认提交升级').click()
   await p.getByText('人工核对 Caddy 配置后，继续原任务',{exact:true}).waitFor();assert.equal(executed,1);assert.ok(queries>=1)
   await p.reload();await p.getByText('人工核对 Caddy 配置后，继续原任务',{exact:true}).waitFor()
   assert.equal(executed,1);assert.equal(continued,0);assert.equal(reprepared,0)
   assert.equal(await button('准备继续原任务').isEnabled(),false);await p.locator('.review').scrollIntoViewIfNeeded();await shot(p,mode,'manual-caddy')
   const review=p.locator('.release-execution .review input[type=checkbox]');assert.equal(await review.count(),5)
   for(const box of await review.all())await box.check()
   await button('准备继续原任务').click();await p.getByRole('textbox',{name:'目标版本号'}).fill(target);assert.equal(reprepared,1)
   await button('确认继续原任务').click();await p.getByText(/最新回执：升级、版本回读与健康检查通过/).waitFor()
   assert.equal(continued,1);assert.equal(executed,1);await button('查看当前服务日志摘要').click()
   await p.getByText(/当前服务近期采样，不是本任务的完整日志/).waitFor()
   assert.equal(await p.getByText(/采样 4 行，错误 1，警告 1/).count(),2)
   await p.locator('.release-execution .evidence').scrollIntoViewIfNeeded();await shot(p,mode,'health-evidence')
   assert.deepEqual(errors,[]);assert.deepEqual(unknown,[]);assert.deepEqual(outside,[])
 }finally{await ctx.close()}
 }}finally{await browser.close()}
})
