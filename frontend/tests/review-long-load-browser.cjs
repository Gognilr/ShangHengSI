// 同一份生产构建、同一合成样本。P03_MEASURE=1 跑 5 次冷登录及两个并行真实 60 秒窗口。
// 只记录资源体积、计数、耗时。拦截全部请求，不访问实际服务。
const assert = require('node:assert/strict')
const test = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
const {chromium} = require('playwright-core')
const base='https://long-read.invalid', dist=path.resolve(__dirname,'../dist')
const measure=process.env.P03_MEASURE==='1', duration=measure?60000:3200
const id=n=>'33333333-0000-4000-8000-'+String(n).padStart(12,'0')
const sid=id(1), fid=id(2), stamp='2026-12-12T00:00:00Z', route='/assistant/sessions/'+sid
const auth={user:{id:id(3),username:'fixture',display_name:'测试',roles:[],permissions:['use.assistant','use.review','use.meeting','use.translate'],must_change_password:false},alerts:[],csrf_token:'fixture',version:'3.9.4'}
const file={id:fid,seq:1,original_name:'合成文件.docx',ext:'docx',parse_state:'done',storage_mode:'server',confirmed_at:stamp,speakers:{}}
const segment=i=>'段'+i+'𠮷'+'合成样本文段。'.repeat(12)
const range=n=>Array.from({length:n},(_,i)=>i+1)
function rows(meeting,n,status){
  const make=(mid,len,state)=>{
    const parts=range(len).map(segment)
    return {id:mid,role:'assistant',created_at:stamp,template:meeting?'minutes':'translate',params:{file_ids:[fid],engine:'cloud'},
      model_id:2,model_label:'合成',status:state,content:parts.join(''),marks:[],calcs:[],extras:meeting?{}:{segments_total:180,segments_done:len},
      translation:meeting?undefined:Object.fromEntries(parts.map((s,i)=>['F1-P'+(i+1),s]))}
  }
  return [make(2,180,'done'),make(4,n,status)]
}
async function open(browser,purpose){
  const ctx=await browser.newContext({serviceWorkers:'block',viewport:{width:1440,height:900},reducedMotion:'reduce'})
  const page=await ctx.newPage(), meeting=purpose==='meeting'
  const state={n:60,status:'streaming',loggedIn:!!purpose,reads:[],files:[],errors:[],stops:0,fail:false}
  page.setDefaultTimeout(7000)
  page.on('pageerror',e=>state.errors.push(e.name))
  await ctx.route('**/*',async r=>{
    const u=new URL(r.request().url()), p=u.pathname.slice(7)
    if(u.origin!==base){state.errors.push('异域');return r.abort()}
    if(!u.pathname.startsWith('/api/v1/')){
      if(r.request().resourceType()==='document') return r.fulfill({path:path.join(dist,'index.html')})
      const f=path.resolve(dist,'.'+u.pathname)
      if(!f.startsWith(dist+path.sep)||!fs.existsSync(f))return r.fulfill({status:404})
      if(/\.(css|js|woff2?)$/.test(f)) state.files.push(fs.statSync(f).size)
      return r.fulfill({path:f})
    }
    let json={items:[],total:0,page:1,page_size:20},kind=''
    if(p==='/auth/me'&&!state.loggedIn)return r.fulfill({status:401,json:{code:'NOT_LOGGED_IN'}})
    if(p==='/auth/me'||p==='/auth/login'){state.loggedIn=true;json=auth}
    else if(p==='/auth/announcements/next')json=null
    else if(p==='/models')json={items:[{id:2,display_name:'合成',is_default:true}]}
    else if(p===route){
      kind='detail'
      const media={stage:'done',duration_ms:7200000,marks:[]}
      json={id:sid,title:'合成会话',purpose,files:[meeting?{...file,ext:'mp3',media}:file],file_count:1,participants:[],
        status:'active',policy:'ai',last_activity_at:stamp,created_at:stamp,material_version:1,asr_enabled:true,mt_enabled:true,
        generating:state.status==='streaming',translation_engine:meeting?null:'cloud'}
    } else if(p.endsWith('/nodes'))json={items:range(180).map(i=>({kind:meeting?'utterance':'paragraph',part:'body',
      loc:'F1-P'+i,text:segment(i),ord:i,speaker:1,t_start_ms:i*40000,t_end_ms:(i+1)*40000}))}
    else if(p===route+'/messages/4/stop'){state.stops++;state.status='stopped';json=rows(meeting,state.n,state.status)[1]}
    else if(p===route+'/messages'||p===route+'/messages/4'){
      if(state.fail){state.fail=false;return r.abort('failed')}
      if(state.status==='streaming')state.n++
      const data=rows(meeting,state.n,state.status)
      if(p.endsWith('/4')){
        kind='delta'
        const points=Array.from(data[1].content),offset=Number(u.searchParams.get('offset'))
        if(offset>points.length)return r.fulfill({status:422,json:{code:'VALIDATION_ERROR'}})
        json={status:state.status,text_from_offset:points.slice(offset).join(''),offset:points.length,error:null}
      }else{
        const after=Number(u.searchParams.get('after_id'))
        kind=after?'tail':'full'
        json={items:data.filter(m=>m.id>after)}
      }
      if(state.invalid&&kind!=='full'){
        state.invalid=false
        if(kind==='delta')json.offset++
        else json.items=[]
      }
    }else if(r.request().method()!=='GET')state.errors.push('意外写入')
    if(kind)state.reads.push({kind,bytes:Buffer.byteLength(JSON.stringify(json)),at:performance.now()})
    return r.fulfill({json})
  })
  return {ctx,page,state}
}
async function cold(browser){
  const {ctx,page,state}=await open(browser)
  try{
    let start=performance.now()
    await page.goto(base+'/login',{waitUntil:'commit'})
    await page.locator('input[autocomplete="username"]').first().fill('fixture')
    const login=Math.round(performance.now()-start)
    await page.locator('input[type=password]').fill('only-for-fixture')
    await page.waitForLoadState('networkidle')
    const assetCount=state.files.length,assetBytes=state.files.reduce((a,b)=>a+b,0)
    start=performance.now()
    await page.getByRole('button',{name:'登录',exact:true}).click()
    await page.locator('textarea[aria-label="问题或来函"]').first().waitFor()
    const home=Math.round(performance.now()-start)
    start=performance.now()
    await page.locator('a[href="/review"]').first().click()
    await page.getByRole('button',{name:'选择要审核的文件'}).waitFor()
    const review=Math.round(performance.now()-start)
    assert.deepEqual(state.errors,[])
    return {login,home,review,assetCount,assetBytes}
  }finally{await ctx.close()}
}
async function profile(browser,purpose){
  const {ctx,page,state}=await open(browser,purpose)
  try{
    await page.goto(base+'/'+purpose+'/'+sid)
    if(purpose==='meeting') await page.getByRole('radio',{name:/纪要/}).click()
    const latest=page.locator('article.reply').first()
    await latest.getByRole('button',{name:'停止'}).waitFor()
    await latest.getByText(/段61𠮷/).first().waitFor()
    const t=performance.now()
    await new Promise(resolve=>setTimeout(resolve,duration))
    const steady=state.reads.filter(r=>r.at>=t&&r.at<t+duration)
    const bytes=steady.reduce((sum,r)=>sum+r.bytes,0)
    console.log(purpose,{duration,requests:steady.length,bytes,byKind:Object.fromEntries(['detail','full','tail','delta'].map(k=>[k,steady.filter(r=>r.kind===k).length]))})
    assert.ok(steady.length>=4)
    const meeting=purpose==='meeting'
    const incremental=meeting?'delta':'tail'
    assert.equal(steady.filter(r=>r.kind==='full').length,0)
    assert.ok(steady.filter(r=>r.kind===incremental).length>=2)

    // 只比较布尔值，不在失败日志中输出正文；补充字符区用于验证服务端字符偏移。
    async function verify(){
      const expected=range(state.n).map(segment)
      if(meeting) {
        assert.equal(await latest.locator('.markdown').textContent()===expected.join(''),true)
      } else {
        const shown=await latest.locator('.tk-done p:nth-child(2)').allTextContents()
        assert.equal(shown.length,expected.length)
        assert.equal(shown.every((s,i)=>s===expected[i]),true)
        assert.equal((await latest.locator('.prog').textContent()).includes(state.n+'/180'),true)
      }
      assert.equal(await page.locator('article.reply').count(),2)
    }
    const full=()=>page.waitForResponse(r=>r.url().endsWith('/messages?after_id=0'))
    async function rendered(){
      await latest.getByText('段'+state.n+'𠮷',{exact:false}).first().waitFor()
      await verify()
    }
    const visible=show=>page.evaluate(value=>{
      Object.defineProperty(document,'hidden',{configurable:true,value:!value})
      document.dispatchEvent(new Event('visibilitychange'))
    },show)
    await rendered()
    // 离屏、服务端继续生成、切回，必须全量对齐。
    await visible(false)
    const count=state.reads.length
    await new Promise(resolve=>setTimeout(resolve,1250))
    assert.equal(state.reads.length,count)
    state.n+=5
    await Promise.all([full(),visible(true)])
    await rendered()

    // 一次断线及异常增量后都应恢复，且不重复提交。
    const failed=page.waitForEvent('requestfailed',r=>r.url().includes('/messages'))
    state.fail=true
    await failed
    state.n+=2
    await full()
    await rendered()
    state.invalid=true
    await full()
    assert.equal(state.invalid,false)
    await rendered()

    // 停止动作只有一次，停止后的最终消息由全量校准。
    const stop=latest.getByRole('button',{name:'停止'})
    await Promise.all([full(),stop.click()])
    await stop.waitFor({state:'hidden'})
    assert.equal(state.stops,1)
    await verify()
    const stopped=state.reads.length
    await new Promise(resolve=>setTimeout(resolve,1200))
    assert.equal(state.reads.length,stopped)

    // 自然结束时服务端末段可不同于前缀；不得只依靠最后的增量。
    state.status='streaming'
    await page.reload()
    if(meeting) await page.getByRole('radio',{name:/纪要/}).click()
    await stop.waitFor()
    state.n+=3
    state.status='done'
    await full()
    await stop.waitFor({state:'hidden'})
    await rendered()
    assert.equal(state.stops,1)
    assert.deepEqual(state.errors,[])
  }finally{await ctx.close()}
}

test('会话页生产构建：冷登录、工作台、审核入口、长任务轮询与恢复', async()=>{
  const browser=await chromium.launch({executablePath:process.env.CHROME_BIN,headless:true,args:['--disable-dev-shm-usage','--no-sandbox']})
  try{
    console.log('Chromium',browser.version())
    for(let i=0;i<(measure?5:1);i++)console.log('冷启动',await cold(browser))
    await Promise.all(['meeting','translate'].map(p=>profile(browser,p)))
  }finally{await browser.close()}
})
