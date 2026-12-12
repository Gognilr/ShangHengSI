/* Built shared Vue application. Entire API + package bytes fictional; no request leaves the fixture. */
const {chromium}=require('playwright-core'),test=require('node:test'),assert=require('node:assert/strict')
const crypto=require('node:crypto'),fs=require('node:fs'),path=require('node:path')
const ORIGIN='https://release-fixture.invalid',dist=path.resolve(__dirname,'../dist')
const api='/api/v1/admin/ops',packages=api+'/updates/packages',id='7400000000004000b000000000000001'
const payload=Buffer.from('fictitious offline package bytes, solely for a shared UI fixture'),digest=crypto.createHash('sha256').update(payload).digest('hex')
const sig=JSON.stringify({schema:'shanghengsi-server-release-v1',sha256:digest,size_bytes:payload.length,signature:Buffer.alloc(64).toString('base64')})
const expires=new Date(Date.now()+86400000).toISOString(),when='2026-12-09T05:00:00Z'
const status={version:'3.9.0',observed_at:when,uptime_seconds:1,process:{cpu_seconds:0,cpu_percent:null,rss_bytes:48},
 memory:{used_bytes:null,limit_bytes:null},disks:[],queue:{queued:0,running:0},services:[],host:{state:'unavailable'},
 models:[],models_available:false,diagnostics:{state:'unavailable',reason:'NO_EXECUTOR'}}
async function shot(p,mode,name){if(!process.env.O01_SCREENSHOTS)return
 fs.mkdirSync(process.env.O01_SCREENSHOTS,{recursive:true});await p.evaluate(()=>document.fonts.ready);await p.waitForTimeout(450)
 await p.screenshot({path:path.join(process.env.O01_SCREENSHOTS,mode+'-release-'+name+'.png')})}
test('暂存、预检和 SSH 人工处理严格分开，不触发部署',async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROME_BIN,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']})
 try{for(const desktop of [false,true]){
 const ctx=await browser.newContext({viewport:{width:1440,height:960},colorScheme:desktop?'dark':'light',
   reducedMotion:desktop?'reduce':'no-preference',serviceWorkers:'block'})
 const p=await ctx.newPage(),outside=[],errors=[],unknown=[],mode=desktop?'desktop-dark-xl':'web-light'
 let item=null,post=0,parts=0,preflight=0,deleted=0,read=0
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
   let body={items:[]},http=200
   if(q==='/api/v1/auth/me')body={user:{id:'33000000-0000-4000-8000-000000000001',username:'operator',display_name:'虚构运维员',
      roles:[],permissions:['sys.ops'],must_change_password:false},alerts:[],csrf_token:'fixture-csrf',version:'3.9'}
   else if(q===api+'/updates/capability')body={available:false}
   else if(q===api+'/updates/jobs')body={items:[]}
   else if(q==='/api/v1/auth/announcements/next')return route.fulfill({contentType:'application/json',body:'null'})
   else if(q==='/api/v1/auth/notice')body={at:null,ip:null}
   else if(q==='/api/v1/auth/release-notes')body={user_id:'33000000-0000-4000-8000-000000000001',server_version:'3.9.0',items:[],pending_version:null}
   else if(q===api+'/windows-release'&&method==='GET')body={available:false,version:null}
   else if(q===api+'/status')body=status
   else if(q===packages&&method==='GET'){read++;body={items:item?[item]:[],chunk_bytes:32*1024**2,max_bytes:12*1024**3}}
   else if(q===packages&&method==='POST'){post++;assert.deepEqual(req.postDataJSON(),{signature:sig})
     item={id,sha256:digest,expected_bytes:payload.length,received_bytes:0,state:'uploading',expires_at:expires};body=item}
   else if(q===packages+'/'+id+'/content'&&method==='PUT'){parts++;assert.equal(req.headers()['x-upload-offset'],'0')
     assert.ok(req.headers()['x-csrf-token']);assert.deepEqual(req.postDataBuffer(),payload)
     item={...item,state:'staged',received_bytes:payload.length};body=item}
   else if(q===packages+'/'+id+'/preflight'&&method==='POST'){preflight++;const blocked=preflight===1
     const checks=['signature','archive','version','base_images','disk','backup','caddy','pve_snapshot','maintenance_window','recovery'].map((key,i)=>({
       id:key,state:i>=7?'manual':(blocked&&key==='disk'?'blocked':'pass'),code:key==='disk'&&blocked?'DISK_INSUFFICIENT':['SIGNATURE_VERIFIED','ARCHIVE_VERIFIED','VERSION_NEWER','BASE_IMAGES_VERIFIED','DISK_SUFFICIENT','BACKUP_VERIFIED','CADDY_UNCHANGED','PVE_SNAPSHOT_REQUIRED','WINDOW_CONFIRMATION_REQUIRED','SSH_RECOVERY_GUIDE'][i]}))
     body={package_id:id,version:'3.9.1',base_version:'3.9.0',installed_version:'3.9.0',sha256:digest,state:blocked?'blocked':'manual_review',remote_execution:false,checks,checked_at:when}}
   else if(q===packages+'/'+id&&method==='DELETE'){assert.deepEqual(req.postDataJSON(),{confirm:true});deleted++;item=null;http=204}
   else if(q.startsWith(api+'/')&&q!==api+'/jobs'){unknown.push([method,q]);return route.abort()}
   return http===204?route.fulfill({status:204}):route.fulfill({status:http,contentType:'application/json',body:JSON.stringify(body)})
 })
 try{
   const button=(name)=>p.getByRole('button',{name,exact:true})
   await p.goto(ORIGIN+'/settings/ops')
   await button('管理离线更新包').waitFor();assert.equal(read+post+preflight,0)
   await button('管理离线更新包').click()
   const inputs=p.locator('input[type=file]'),archive=inputs.nth(0),signature=inputs.nth(1)
   await signature.waitFor({state:'attached'});assert.ok(read>0)
   await archive.setInputFiles({name:'fictional-release.tar.gz',mimeType:'application/gzip',buffer:payload})
   await signature.setInputFiles({name:'fictional-release.tar.gz.sig',mimeType:'text/plain',buffer:Buffer.from(sig)})
   assert.equal(post+parts+preflight,0);await button('暂存更新包').click()
   // 同一包收全后自动预检，不提交执行。
   const report=p.getByText('预检有阻塞，不能进入部署',{exact:true});await report.waitFor();await report.scrollIntoViewIfNeeded();await shot(p,mode,'blocked')
   assert.equal(preflight,1);assert.equal(post,1);assert.equal(parts,1)
   await button('运行预检').click()
   for(let i=0;i<60&&preflight<2;i++)await p.waitForTimeout(50)
   const manual=p.getByText('技术预检已返回，仍须现场核对',{exact:true});await manual.waitFor();await manual.scrollIntoViewIfNeeded();await shot(p,mode,'manual-review')
   const onsite=p.locator('.preflight input[type=checkbox]');assert.ok(await onsite.count()>=3)
   for(const checkbox of await onsite.all()) {assert.equal(await checkbox.isChecked(),false);await checkbox.check()}
   await p.getByText(/本页清单已勾选，尚未执行升级/).waitFor()
   assert.equal(preflight,2);assert.equal(await p.getByRole('button',{name:/执行升级|开始升级|立即部署/}).count(),0)
   await button('移除暂存包').click();await button('确认移除').waitFor();assert.equal(deleted,0);await button('确认移除').click()
   for(let i=0;i<60&&!deleted;i++)await p.waitForTimeout(50)
   assert.equal(deleted,1);assert.deepEqual(unknown,[]);assert.deepEqual(errors,[]);assert.deepEqual(outside,[])
 }finally{await ctx.close()}
 }}finally{await browser.close()}
})
