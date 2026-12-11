// 同一个构建进入真实设置路由；仅替换公司服务器/桌面宿主，所有请求拦截在虚构源。
const test=require('node:test'), assert=require('node:assert/strict')
const fs=require('node:fs'), path=require('node:path'), {chromium}=require('playwright-core')
const ORIGIN='https://ops-fixture.invalid', dist=path.resolve(__dirname,'../dist'), who='33000000-0000-4000-8000-000000000001'
const status={version:'3.9-fixture',observed_at:'2026-12-09T01:02:03Z',uptime_seconds:1800,
  process:{cpu_seconds:12,cpu_percent:null,rss_bytes:8192},memory:{used_bytes:null,limit_bytes:null},
  disks:[{key:'files',free_bytes:65536,total_bytes:131072}],queue:{queued:3,running:1},
  services:[{id:'app',state:'running',evidence:'API_REQUEST'},{id:'worker',state:'unavailable',evidence:'NO_RECENT_EVIDENCE'}],
  host:{state:'unavailable'},diagnostics:{state:'unavailable',reason:'NO_EXECUTOR'},models_available:false,models:[]}
const cats=['invoice_mem','temp_originals','temp_residue'], tokens=cats.map((_,i)=>(i+1).toString().repeat(64))
const rows=cats.map((category,i)=>({category,count:i?0:1,bytes:i?0:2048,impact:'只处理符合期限的虚构缓存',preview_token:tokens[i]}))
async function snap(page, name){
  if (!process.env.O01_SCREENSHOTS) return
  fs.mkdirSync(process.env.O01_SCREENSHOTS,{recursive:true})
  await page.evaluate(async()=>{await document.fonts.ready;await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))})
  await page.waitForTimeout(550)
  await page.screenshot({path:path.join(process.env.O01_SCREENSHOTS,name+'.png')})
}
test('默认拒绝运维入口；共享界面明确区分不可得、只读预估、二次确认与失效重估',async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROME_BIN,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']})
 try{
  for(const dt of [false,true])for(const dark of [false,true]){
   const ctx=await browser.newContext({viewport:{width:1440,height:960},colorScheme:dark?'dark':'light',
                                       reducedMotion:dark?'reduce':'no-preference',serviceWorkers:'block'})
   const page=await ctx.newPage(),ops=[],outside=[],errors=[]; let allowed=false,stale=true
   const mode=(dt?'desktop-adapter':'web')+(dark?'-dark-xl':'-light')
   await page.addInitScript(({dt,dark})=>{
    localStorage.setItem('si.appearance',JSON.stringify({shell:dark?'night':'light',fx:dark?'off':'full',fs:dark?'xl':'md'}))
    if(dt)window.__TAURI_INTERNALS__={invoke:async()=>null}
   },{dt,dark})
   page.setDefaultTimeout(10_000);page.on('pageerror',err=>errors.push(err.message))
   await ctx.route('**/*',async r=>{
    const u=new URL(r.request().url());if(u.origin!==ORIGIN){outside.push(u.origin);return r.abort()}
    if(!u.pathname.startsWith('/api/v1/')){
      if(r.request().resourceType()==='document')return r.fulfill({path:path.join(dist,'index.html')})
      const file=path.resolve(dist,'.'+u.pathname)
      return file.startsWith(dist+path.sep)&&fs.existsSync(file)?r.fulfill({path:file}):r.fulfill({status:404})
    }
    const p=u.pathname.slice(7),m=r.request().method();let body={items:[]},code=200
    if(p==='/auth/announcements/next')body=null
    else if(p==='/auth/me')body={user:{id:who,username:'fixture',display_name:'虚构运维员',roles:[],
      permissions:allowed?['sys.ops']:['use.review','sys.invoice_oa'],must_change_password:false},alerts:[],csrf_token:'fixture',version:'3.9'}
    else if(p==='/auth/notice')body={ip:null,at:null}
    else if(p.startsWith('/admin/ops/')){
      ops.push({p,m,body:r.request().postDataJSON()})
      if(p.endsWith('/status'))body=status
      else if(p.endsWith('/windows-release'))body={available:false,version:'3.9.0'}
      else if(p.endsWith('/preview'))body={categories:rows,total_bytes:2048}
      else if(p.endsWith('/cleanup') && stale){code=409;body={code:'OPS_CACHE_PREVIEW_STALE',message:'预估已失效，请重新预估。'}}
      else if(p.endsWith('/cleanup'))body={categories:[{category:'invoice_mem',count:1,bytes:2048,impact:'虚构结果'}],total_bytes:2048}
      else return r.fulfill({status:404})
    }
    return r.fulfill({status:code,contentType:'application/json',body:JSON.stringify(body)})
   })
   try{
    await page.goto(ORIGIN+'/settings/ops')
    await page.waitForURL('**/settings/personal')
    assert.equal(await page.getByRole('link',{name:'系统运维',exact:true}).count(),0);assert.equal(ops.length,0)
    allowed=true;await page.goto(ORIGIN+'/settings/ops')
    const estimate=page.getByRole('button',{name:'预估可清理空间',exact:true})
    await estimate.waitFor()
    await page.getByText(/日志摘要未接入/).first().waitFor()
    assert.deepEqual(ops.map(o=>o.p).sort(),['/admin/ops/status','/admin/ops/windows-release'])
    const run=page.getByRole('button',{name:'清理所选缓存',exact:true})
    await snap(page,mode+'-status')
    const choose=async()=>{
      await estimate.click()
      const cb=page.getByRole('checkbox',{name:/过期发票批次/})
      await cb.waitFor();assert.equal(await cb.isChecked(),false);assert.equal(await run.isEnabled(),false)
      await cb.check();await run.click()
      const confirm=page.getByRole('button',{name:'确认清理',exact:true}); await confirm.waitFor()
      return confirm
    }
    const confirm=await choose()
    assert.equal(ops.filter(o=>o.m==='POST').length,0);await snap(page,mode+'-confirmation')
    await confirm.click()
    await page.waitForFunction(()=>!document.body.innerText.includes('确认清理') && document.body.innerText.includes('预估'))
    await page.waitForTimeout(150);assert.equal(ops.filter(o=>o.m==='POST').length,1)
    assert.equal(await page.getByRole('checkbox',{name:/过期发票批次/}).count(),0)
    stale=false;await (await choose()).click()
    await page.getByText(/已记录操作审计/).first().waitFor()
    const submits=ops.filter(o=>o.m==='POST');assert.equal(submits.length,2)
    for(const o of submits)assert.deepEqual(o.body,{categories:['invoice_mem'],confirm:true,preview_tokens:{invoice_mem:tokens[0]}})
    assert.deepEqual(outside,[]);assert.deepEqual(errors,[])
   }finally{await ctx.close()}
  }
 }finally{await browser.close()}
})
