// 复用保存专项的合成结果结构。只量接口 JSON 响应体，不读取真实服务或记录正文。
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { chromium } = require('playwright-core')
const BASE = 'https://review-reads.invalid', dist = path.resolve(__dirname, '../dist')
const id = n => '22222222-0000-4000-8000-' + String(n).padStart(12,'0')
const sid=id(1), rid=id(2), fid=id(3), stamp='2026-12-08T03:20:00Z'
const doc={id:fid,seq:1,is_main:true,original_name:'虚构文件.docx',ext:'docx',storage_mode:'server',
  doc_type:'contract',page_count:1,paragraph_count:1,table_count:0,has_revisions:false,
  annotatable:true,warnings:[],parse_state:'done',confirmed_at:stamp}
const round={id:rid,task_id:sid,run_no:1,status:'completed',stance:'purchase',source:'incoming',main_doc_type:'contract',
  model_label:'合成模型',queued_at:stamp,finished_at:stamp,started_at:stamp,chunk_count:1,coverage:{summary:'',notes:[]},
  doc_summary:'',doc_summary_marks:[],restore_stats:{},sanctions:{level:null,reasons:[]},
  requirement_results:[],file_ids:[fid],scope:'full',
  findings:[{id:id(10),seq:1,severity:'low',category:'legal',handling_status:'adopted',title:'样例',problem:'模拟',
    locs:['F1-P1'],marks:{},law_refs:[],cite_status:'verified',suggested_text:'虚构修改'}]}
const session={id:sid,title:'虚构会话',status:'active',stance:'purchase',source:'incoming',policy:'ai',busy:false,
  created_at:stamp,last_activity_at:stamp,files:[doc],participants:[],file_count:1,original_deleted:false,
  generating:false,purpose:'chat',is_review:true,review_running:false,run_count:1,can_send:true,code_count:0,asr_enabled:false}
const url=BASE+'/assistant/'+sid+'?mode=review'
test('同一会话两类首读各一次，换稿、失败重试、主动刷新与切换用户隔离', async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_BIN,headless:true,args:['--disable-dev-shm-usage','--no-sandbox']})
  try {
    const ctx = await browser.newContext({serviceWorkers:'block',reducedMotion:'reduce',viewport:{width:1440,height:900}})
    const page = await ctx.newPage(), errors=[], messages=[], local=[]
    page.setDefaultTimeout(7000)
    page.on('pageerror',e=>errors.push(e.name))
    let user=1, version=1, fail=false, waitForLocal=null, entered
    await ctx.route('**/*', async route=>{
      const u=new URL(route.request().url()), p=u.pathname.slice(7)
      if(u.origin!==BASE) { errors.push('外部请求'); return route.abort() }
      if(!u.pathname.startsWith('/api/v1/')){
        if(route.request().resourceType()==='document') return route.fulfill({path:path.join(dist,'index.html')})
        const file=path.resolve(dist,'.'+u.pathname)
        return file.startsWith(dist+path.sep)&&fs.existsSync(file)?route.fulfill({path:file}):route.fulfill({status:404})
      }
      let json={items:[],total:0}
      if(p==='/auth/me'||p==='/auth/login') json={user:{id:id(30+user),username:'fixture',display_name:'测试员'+user,
        roles:[],permissions:['use.review','use.export','use.assistant'],must_change_password:false},alerts:[],csrf_token:'fixture',version:'3.9.4'}
      else if(p==='/auth/announcements/next'||p.endsWith('/runs/outbound-block')) json=null
      else if(p==='/assistant/sessions/'+sid) json={...session,material_version:version}
      else if(p.endsWith('/runs')) json={items:[round]}
      else if(p==='/runs/'+rid) json=round
      else if(p.endsWith('/nodes')) json={text_available:true,items:[{loc:'F1-P1',kind:'paragraph',part:'body',ord:1,text:'虚构',page:1}]}
      else if(p.endsWith('/redaction')) json={summary:{},suspects:[],items:[]}
      else if(p.endsWith('/revisions/preview')) return route.fulfill({status:409,json:{code:'DRAFT_CHANGED',message:'模拟换稿'}})
      else if(p==='/models') json={items:[{id:1,display_name:'默认',is_default:true},{id:2,display_name:'上次',is_default:false}]}
      else if(p.endsWith('/messages')){
        assert.equal(u.searchParams.get('after_id'),'0')
        json={items:[{id:1,role:'assistant',model_id:user===1?2:1,model_label:'虚构',content:'样例'.repeat(200),marks:[],calcs:[],
          status:'done',params:{},created_at:stamp,extras:{},template:null}]}
        messages.push(Buffer.byteLength(JSON.stringify(json)))
      } else if(p.endsWith('/local-findings')){
        json={items:[{id:1,check_code:'L-21',severity:'low',locs:['F1-P1'],file_id:fid,file_name:doc.original_name,
          location:'首段',detail:'样例'+user+'-'+version+'：'+'数据'.repeat(60)}]}
        local.push(Buffer.byteLength(JSON.stringify(json)))
        if(fail) { fail=false; return route.fulfill({status:503,json:{code:'UNAVAILABLE',message:'模拟失败'}}) }
        if(waitForLocal) { entered(); await waitForLocal }
      }
      return route.fulfill({json})
    })
    const badge=page.locator('.dock .ai-pick .ai-name')
    const finding=page.locator('.rail .local-check-list .detail')
    const counts=()=>[messages.length,local.length]
    const ready=async marker=>{
      await finding.filter({hasText:marker}).waitFor({state:'attached'})
      await badge.filter({hasText:user===1?'上次':'默认'}).waitFor({state:'attached'})
    }
    await page.goto(url)
    await ready('样例1-1')
    await page.waitForLoadState('networkidle')
    console.log('首读 JSON 字节（消息、本机校验）',messages,local)
    assert.deepEqual(counts(),[1,1])
    // 反复展开不重读；两处查看与挂起中的请求也来自同一个会话读取。
    const toggle=page.locator('.rail .z-btn[aria-expanded]').first()
    await toggle.click()
    await finding.waitFor()
    await toggle.click()
    await finding.waitFor({state:'hidden'})
    assert.deepEqual(counts(),[1,1])

    const visibility=()=>page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')))
    const nextRead=()=>new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>reject(new Error('缺少本地校验请求')),7000)
      entered=()=>{clearTimeout(timer);resolve()}
    })
    async function refresh(){
      await page.locator('.revision-save .pilot-primary').click()
      await page.getByRole('button',{name:'重新读取意见'}).click()
    }
    // 文件 ID 不变而稿次变化；在请求尚未返回时打开文件抽屉。
    let release
    waitForLocal=new Promise(resolve=>{release=resolve})
    version=2
    await Promise.all([nextRead(),visibility()])
    await page.locator('.chat-tools .files-label').click()
    await page.locator('.files .file-heading').waitFor()
    release()
    waitForLocal=null
    await ready('样例1-2')
    await page.locator('.files .session-settings').getByRole('button',{name:'查看',exact:true}).waitFor()
    await page.keyboard.press('Escape')
    await page.locator('.files .file-heading').waitFor({state:'hidden'})
    assert.deepEqual(counts(),[1,2])

    // 同版主动重取；一次失败不复用上次成功，也不锁住下次重试。
    fail=true
    await refresh()
    await page.locator('.rail .local-check-list').getByText(/模拟失败/).waitFor({state:'attached'})
    assert.equal(await finding.count(),0)
    await refresh()
    await ready('样例1-2')
    assert.deepEqual(counts(),[1,4])

    // 上一版的慢响应不能回填新材料。
    waitForLocal=new Promise(resolve=>{release=resolve})
    version=3
    await Promise.all([nextRead(),visibility()])
    waitForLocal=null
    version=4
    await visibility()
    await ready('样例1-4')
    const late=page.waitForResponse(r=>r.url().endsWith('/local-findings'))
    release()
    await late
    await page.waitForLoadState('networkidle')
    await ready('样例1-4')
    assert.deepEqual(counts(),[1,6])

    // 模拟旧账号请求尚未返回时退出、切到另一个虚构账号的同 ID、同版本会话。
    waitForLocal=new Promise(resolve=>{release=resolve})
    await Promise.all([nextRead(),refresh()])
    await page.locator('button.user').click()
    await page.getByRole('button',{name:'退出',exact:true}).click()
    await page.getByLabel('用户名',{exact:true}).first().fill('fixture')
    await page.locator('input[type=password]').fill('synthetic-fixture')
    user=2
    waitForLocal=null
    await page.getByRole('button',{name:'登录',exact:true}).click()
    await page.waitForURL(BASE+'/assistant')
    // 同页路由切换，不用整页重载来清掉旧的异步状态。
    await page.evaluate(to=>{
      history.pushState({},'',to)
      dispatchEvent(new PopStateEvent('popstate'))
    },url)
    await ready('样例2-4')
    const previous=page.waitForResponse(r=>r.url().endsWith('/local-findings'))
    release()
    await previous
    await page.waitForLoadState('networkidle')
    await ready('样例2-4')
    assert.equal(await finding.count(),1)
    assert.deepEqual(counts(),[2,8])

    // 首次进入即失败时也不把空结果当成功；展开文件抽屉重取一次，两处同步恢复。
    fail=true
    await page.reload()
    await page.locator('.rail .local-check-list').getByText(/模拟失败/).waitFor({state:'attached'})
    assert.equal(await finding.count(),0)
    assert.deepEqual(counts(),[3,9])
    await page.locator('.chat-tools .files-label').click()
    await page.locator('.files .session-settings').getByRole('button',{name:'查看',exact:true}).click()
    await page.locator('.el-drawer .local-check-list .detail').filter({hasText:'样例2-4'}).waitFor()
    await ready('样例2-4')
    assert.deepEqual(counts(),[3,10])
    // 模拟桌面桥。换稿时仅重读本地校验，不能重建问题栏或重置底栏勾选。
    await page.addInitScript(()=>{
      window.__TAURI_INTERNALS__={invoke:async cmd=>cmd==='desktop_get_app_info'?{version:'3.9.4'}:null}
    })
    await page.reload()
    await ready('样例2-4')
    const low=page.getByRole('radiogroup',{name:'按等级筛选'}).getByRole('radio',{name:'低 1'})
    await low.click()
    const beside=page.locator('.revision-save .el-checkbox input')
    assert.equal(await beside.isChecked(),true)
    await page.locator('.revision-save .el-checkbox').click()
    assert.equal(await beside.isChecked(),false)
    version=5
    await visibility()
    await ready('样例2-5')
    assert.equal(await low.getAttribute('aria-checked'),'true')
    assert.equal(await beside.isChecked(),false)
    assert.deepEqual(counts(),[4,12])
    assert.deepEqual(errors,[])
  } finally { await browser.close() }
})
