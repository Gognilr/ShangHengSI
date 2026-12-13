/* Real built shared app + Chromium. No live network, real microphone, native updater or installer. */
const { chromium } = require('playwright-core')
const test = require('node:test'), assert = require('node:assert/strict')
const path = require('node:path'), fs = require('node:fs')
const dist = path.resolve(__dirname, '../dist'), origin = 'https://update-guard-fixture.invalid'
test('an update lease cannot interrupt microphone permission, recording, drafts or a deferred retry', async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_BIN,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']})
  try {
    const ctx = await browser.newContext({serviceWorkers:'block'})
    await ctx.route('**/*', async route => {
      const req=route.request(), u=new URL(req.url())
      assert.equal(u.origin, origin)
      if (!u.pathname.startsWith('/api/')) {
        if(req.resourceType()==='document')return route.fulfill({path:path.join(dist,'index.html')})
        const f=path.resolve(dist,'.'+u.pathname)
        return f.startsWith(dist+path.sep)&&fs.existsSync(f)?route.fulfill({path:f}):route.fulfill({status:404})
      }
      assert.equal(req.method(), 'GET')
      // 无全员公告时服务端返回 null，不能用通用列表占位触发无内容的遮挡弹窗。
      if (u.pathname === '/api/v1/auth/announcements/next') return route.fulfill({contentType:'application/json', body:'null'})
      const data = u.pathname==='/api/v1/auth/me' ? {user:{id:'33000000-0000-4000-8000-000000000001',username:'fixture',
        display_name:'测试',roles:[],permissions:['use.meeting'],must_change_password:false},alerts:[],csrf_token:'fixture',version:'3.9.0'}
        : {items:[],asr_enabled:true}
      return route.fulfill({json:data})
    })
    const p=await ctx.newPage(),errors=[]
    p.on('pageerror', e=>errors.push(e.message))
    await p.addInitScript(() => {
      const f=window.fixture={acks:[],guards:[],count:0,received:new Map(),refuse:false,mics:0}
      const cbs=new Map()
      window.__TAURI_INTERNALS__={
        transformCallback(cb){const id=++f.count;cbs.set(id,cb);return id},
        async invoke(cmd,args){
          if(cmd==='plugin:event|listen'){f.received.set(args.event,cbs.get(args.handler));return args.handler}
          if(cmd==='desktop_update_ack'){f.acks.push(args);if(f.refuse)throw Error('expired');return}
          if(cmd==='desktop_set_busy_guard'){f.guards.push(args);return new Promise(()=>{})} // native mirror deliberately never ACKs
          return null
        },
      }
      Object.defineProperty(navigator.mediaDevices,'getUserMedia',{value:()=>new Promise((ok,no)=>{
        f.mics++
        f.deny=()=>no(new DOMException('fixture','NotAllowedError'))
        f.grant=()=>{const audio=new AudioContext(),out=audio.createMediaStreamDestination(),o=audio.createOscillator()
          o.connect(out);o.start();f.audio=audio;ok(out.stream)}
      })})
    })
    await p.goto(origin+'/meeting')
    await p.bringToFront()
    const rec=p.getByRole('button',{name:'开始现场录音',exact:true})
    await rec.waitFor();await p.waitForFunction(()=>!document.querySelector('.vb-rec')?.disabled && window.fixture.received.has('desktop:update-quiesce'))
    const event=(name,n)=>p.evaluate(([name,n])=>window.fixture.received.get(name)({payload:n}),['desktop:update-'+name,n])
    const inert=()=>p.evaluate(()=>document.body.inert)
    const nonce=i=>i.toString(16).padStart(32,'0')
    const ask=async(i,ready)=>{const n=nonce(i);await event('quiesce',n)
      assert.deepEqual(await p.evaluate(()=>window.fixture.acks.at(-1)),{nonce:n,ready})}
    const answerCount=()=>p.evaluate(()=>window.fixture.acks.length)
    await event('quiesce','invalid');assert.equal(await answerCount(),0)
    await rec.click();await p.waitForFunction(()=>window.fixture.mics===1)
    await ask(1,false);assert.equal(await inert(),false)
    await p.evaluate(()=>window.fixture.deny());await p.getByText(/麦克风权限被拒绝/).waitFor()
    await ask(2,true);assert.equal(await inert(),true)
    await event('resume',nonce(100));await event('quiesce',nonce(2));assert.equal(await inert(),true);assert.equal(await answerCount(),2)
    // Even programmatic clicks on a teleported control are stopped during the lease.
    await p.evaluate(()=>{const b=document.createElement('button');b.onclick=()=>window.fixture.leaked=true;document.body.append(b);b.click();b.remove()})
    assert.equal(await p.evaluate(()=>!!window.fixture.leaked),false)
    await event('resume',nonce(2));assert.equal(await inert(),false)
    await event('quiesce',nonce(2));assert.equal(await answerCount(),2)
    await rec.click();await p.waitForFunction(()=>window.fixture.mics===2)
    await p.evaluate(()=>window.fixture.grant());await p.getByRole('button',{name:'暂停',exact:true}).click()
    await ask(3,false);assert.equal(await inert(),false)
    await p.getByRole('button',{name:'放弃',exact:true}).click()
    await p.getByRole('dialog').getByRole('button',{name:'放弃',exact:true}).click()
    await rec.waitFor();await p.waitForFunction(()=>window.fixture.guards.filter(x=>x.kind==='recording'&&!x.active).length===2)
    // Native updates also cannot win a race with an unsubmitted text field outside #app.
    await p.evaluate(()=>{const el=document.createElement('textarea');el.id='fixture-draft';document.body.append(el)})
    const draft=p.locator('#fixture-draft');await draft.fill('虚构草稿')
    await ask(4,false);assert.equal(await draft.inputValue(),'虚构草稿')
    await draft.fill('');await p.evaluate(()=>window.fixture.refuse=true)
    await ask(5,true);await p.waitForFunction(()=>!document.body.inert)
    assert.deepEqual(errors,[])
  } finally {await browser.close()}
})
