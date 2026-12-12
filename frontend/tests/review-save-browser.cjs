// 构建后的同一 Vue 应用；模拟收发数据和原生选择器，不模拟业务组件，不访问任何真服务器。
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { chromium } = require('playwright-core')
const BASE = 'https://review-fixture.invalid', dist = path.resolve(__dirname,'../dist')
const id = n => '22222222-0000-4000-8000-' + String(n).padStart(12,'0')
const tid=id(1),rid=id(2),fid=id(3),owner=id(9),stamp='2026-12-08T03:20:00Z',sha='f'.repeat(64)
const name='合成采购合同.docx', lines=['设备采购合同','设备到货后应在七日内验收。']
const doc={id:fid,seq:1,is_main:true,original_name:name,ext:'docx',size_bytes:256,sha256:sha,storage_mode:'local',
  temp_available:false,temp_last_used_at:stamp,temp_expires_at:stamp,temp_deleted_at:stamp,
  doc_type:'contract',doc_type_source:'user',page_count:1,paragraph_count:2,table_count:0,has_revisions:false,
  annotatable:true,warnings:[],parse_state:'done',parse_error:null,original_deleted_at:null,confirmed_at:stamp,prev_file_id:null}
const round={id:rid,task_id:tid,run_no:1,status:'completed',stance:'purchase',source:'incoming',main_doc_type:'contract',
  model_label:'合成模型',queued_at:stamp,finished_at:stamp,queue_position:null,prompt_version:null,builtin_req_version:'3.9',
  company_req_version:null,started_at:stamp,chunk_count:1,progress:null,coverage:{summary:'已读取合成合同。',notes:[]},
  doc_summary:'本合同约定了设备验收期限。',doc_summary_marks:[],receipt:null,restore_stats:{},sanctions:{level:null,reasons:[]},
  requirement_results:[],findings:[],file_ids:[fid],scope:'full',template:null,user_note:null}
const session={id:tid,title:name,status:'active',stance:'purchase',source:'incoming',policy:'ai',busy:false,
  created_at:stamp,last_activity_at:stamp,files:[doc],participants:[],messages:[],file_count:1,original_deleted:false,
  generating:false,purpose:'chat',is_review:true,review_running:false,run_count:1,material_version:1,can_send:true,
  code_count:0,asr_enabled:false,mt_enabled:false,parse_progress:null,error_message:null,send_reason:null}
const adopted = [1,2].map(n=>({id:id(10+n),seq:n,severity:'low',category:'legal',handling_status:'adopted',
  title:'虚构建议'+n,problem:'核对条款',locs:['F1-P'+n],marks:{},law_refs:[],cite_status:'verified',suggested_text:'虚构新条款'}))
const currentDoc={...doc,storage_mode:'server',sha256:undefined}, variantRun={...round,findings:adopted}
const responses=adopted.map((f,i)=>({finding_id:f.id,handling_status:'adopted',applicable:i===0,conflict_with:[],
  reason_code:i===0?null:'UNVERIFIED_CITE',warnings:[],preview_token:String(i+1).repeat(64)}))
test('实际路由：意见栏内保存、混合采纳不假报变化、桌面两种路径与旧壳首次切换',async()=>{
  const browser=await chromium.launch({executablePath:process.env.CHROME_BIN,headless:true,args:['--disable-dev-shm-usage','--no-sandbox']})
  try {for(const desktop of [false,true]){
    const ctx=await browser.newContext({viewport:{width:1366,height:900},reducedMotion:'reduce',serviceWorkers:'block'})
    try{
      const page=await ctx.newPage(), generations=[],errors=[],unexpected=[]
      page.setDefaultTimeout(7500)
      page.on('pageerror',e=>errors.push(e.message))
      page.on('dialog',async d=>{unexpected.push(d.type());await d.dismiss()})
      let race=false, blockedSecond=true
      if(desktop)await page.addInitScript(()=>{
        window.fake={version:'3.9.0',location:'changed',saves:[],settings:[]}
        window.__TAURI_INTERNALS__={invoke:async(cmd,args,options)=>{
          const f=window.fake
          if(cmd==='desktop_get_app_info')return {version:f.version}
          if(cmd==='desktop_binding_preference'){if(args.mode)f.settings.push(args.mode);return {mode:args.mode||'server'}}
          if(cmd==='desktop_binding_action')return {status:args.action==='save-location'?f.location:'ready'}
          if(['desktop_save_beside_original','desktop_save_new_file'].includes(cmd)){
            f.saves.push({cmd,headers:options.headers});return {status:'saved',fileName:'合成新稿.docx'}
          }
          return null
        }}
      })
      await ctx.route('**/*',async r=>{
        const url=new URL(r.request().url()),p=url.pathname.slice(7)
        if(url.origin!==BASE){unexpected.push(url.origin);return r.abort()}
        if(!url.pathname.startsWith('/api/v1/')){
          if(r.request().resourceType()==='document')return r.fulfill({path:path.join(dist,'index.html')})
          const file=path.resolve(dist,'.'+url.pathname)
          return file.startsWith(dist+path.sep)&&fs.existsSync(file)?r.fulfill({path:file}):r.fulfill({status:404})
        }
        let body={items:[],total:0}
        if(p==='/auth/me')body={user:{id:owner,username:'fixture',display_name:'验收样例',roles:[],permissions:['use.review','use.export','use.assistant'],must_change_password:false},alerts:[],csrf_token:'fixture',version:'3.9.1'}
        else if(p==='/auth/announcements/next')body=null
        else if(p==='/assistant/sessions/'+tid)body={...session,files:[currentDoc]}
        else if(p==='/tasks/'+tid)body={...session,status:'reviewed',files:[currentDoc],latest_run:variantRun}
        else if(p.endsWith('/runs/outbound-block'))body=null
        else if(p.endsWith('/runs'))body={items:[variantRun]}
        else if(p==='/runs/'+rid)body=variantRun
        else if(p.endsWith('/nodes'))body={text_available:true,items:lines.map((text,i)=>({loc:'F1-P'+(i+1),kind:'paragraph',part:'body',ord:i+1,text,page:1}))}
        else if(p.endsWith('/redaction'))body={summary:{},suspects:[],items:[]}
        else if(p.endsWith('/revisions/preview'))body={run_id:rid,file_seq:1,file_sha256:sha,items:blockedSecond?responses:responses.map(item=>({...item,applicable:true,reason_code:null}))}
        else if(p.endsWith('/revisions/generate')){
          generations.push(r.request().postDataJSON())
          if(race)return r.fulfill({status:409,json:{code:'DRAFT_CHANGED',message:'采纳条目已变化，未生成文件'}})
          const quick=generations.at(-1).skip_blocked_adoptions===true
          return r.fulfill({contentType:'application/octet-stream',headers:{'Content-Disposition':'attachment; filename="test.docx"','X-SI-Applied':quick?'1':'2','X-SI-Skipped':quick?'1':'0'},body:Buffer.from('synthetic')})
        }
        return r.fulfill({json:body})
      })
      if(desktop){
        await page.goto(BASE+'/review')
        await page.getByRole('button',{name:'本地保留',exact:true}).click()
        const dialog=page.getByRole('dialog',{name:'选择原件保留方式'})
        await dialog.getByRole('button',{name:'确认保留方式'}).click()
        await dialog.getByText(/更新至 3.9.1/).waitFor()
        assert.deepEqual(await page.evaluate(()=>window.fake.settings),[])
        await page.evaluate(()=>{window.fake.version='3.9.1'})
        await dialog.getByRole('button',{name:'确认保留方式'}).click()
        await dialog.waitFor({state:'hidden'})
        assert.deepEqual(await page.evaluate(()=>window.fake.settings),['local'])
      }
      await page.goto(BASE+(desktop?'/assistant/'+tid+'?mode=review':'/review/'+tid))
      const bar=page.locator('aside.rail > section[aria-label="保存已采纳的工作稿"]')
      const save=bar.getByRole('button',{name:'保存修改版本（2）'})
      await save.waitFor()
      if(desktop){
        const beside=bar.getByRole('checkbox',{name:'默认保存至原文件同目录'})
        assert.ok(await beside.isChecked())
        assert.equal(await bar.getByText(/如尚未关联，首次保存/).count(), 0)
        const locationBox = await bar.locator('.el-checkbox').boundingBox()
        const saveBox = await save.boundingBox()
        assert.ok(locationBox && saveBox && (locationBox.x + locationBox.width <= saveBox.x + 1
          || locationBox.y + locationBox.height <= saveBox.y + 1), '先选保存位置，再到保存按钮')
        if (process.env.SH391_SAVE_SCREEN) await bar.screenshot({path: process.env.SH391_SAVE_SCREEN})
        await save.click()
        await bar.getByText(/未匹配到这份送审原件/).waitFor()
        assert.equal(generations.length,0)
        await page.evaluate(()=>{window.fake.location='ready'})
        await save.click()
        await bar.getByText(/已保存到本机，共写入 1 处。另有 1 处/).waitFor()
        assert.equal(await page.evaluate(()=>window.fake.saves[0].cmd),'desktop_save_beside_original')
        assert.equal(await page.evaluate(()=>window.fake.saves[0].headers['x-si-sha256']),sha)
        await bar.getByText('默认保存至原文件同目录',{exact:true}).click()
        assert.equal(await beside.isChecked(),false)
        await save.click()
        await page.waitForFunction(()=>window.fake.saves.length===2)
        assert.equal(await page.evaluate(()=>window.fake.saves[1].cmd),'desktop_save_new_file')
        race=true
        await save.click()
        await bar.getByText(/采纳条目已变化/).waitFor()
        assert.equal(await page.evaluate(()=>window.fake.saves.length),2)
        await bar.getByRole('button',{name:'重新读取意见'}).click()
        await save.waitFor()
        assert.equal(generations.length,3,'刷新只读，禁止自动生成或再次写盘')
      }else{
        assert.equal(await bar.getByRole('checkbox').count(),0)
        const dl=page.waitForEvent('download',{timeout:5000}).catch(()=>null)
        await save.click({timeout:3000}).catch(async e=>{throw Error('click '+e.message+' body='+await page.locator('body').innerText())})
        const actual=await dl
        assert.ok(actual,await page.locator('body').innerText()+'; requests='+JSON.stringify(generations)+'; errors='+errors.join(','))
        assert.equal(actual.suggestedFilename(),'test.docx')
        await bar.getByText(/已开始下载，共写入 1 处。另有 1 处/).waitFor()
      }
      assert.equal(generations.length,desktop?3:1)
      for(const req of generations){assert.equal(req.skip_blocked_adoptions,true);assert.deepEqual(req.items.map(i=>i.finding_id),adopted.map(f=>f.id))}
      // 「详情」的严格输出和快速清稿是两条不同路径；普通下载不能声称已落盘。
      const details=bar.getByRole('button',{name:'工作稿详情',exact:true})
      await details.click()
      const draft=page.getByRole('dialog',{name:/合同工作稿/})
      const clean=draft.getByRole('button',{name:(desktop?'另存':'下载')+' Word 清稿（2 处）',exact:true})
      await clean.waitFor()
      assert.equal(await clean.isEnabled(),false,'仍有不可应用的已采纳条目，详情不得部分输出')
      await draft.getByRole('button',{name:'关闭',exact:true}).click()
      await draft.waitFor({state:'hidden'})
      race=false
      blockedSecond=false
      await details.click()
      await clean.waitFor({state:'visible'})
      assert.ok(await clean.isEnabled())
      await draft.getByRole('radio',{name:'保留本次修订痕迹',exact:true}).click()
      const tracked=draft.getByRole('button',{name:(desktop?'另存':'下载')+'带修订痕迹的 Word（2 处）',exact:true})
      if(desktop){
        const before=await page.evaluate(()=>window.fake.saves.length)
        await tracked.click()
        await draft.getByText('已保存到本机 · 2 处修改；送审原件未变。',{exact:true}).waitFor()
        const actual=await page.evaluate(()=>window.fake.saves.at(-1))
        assert.equal(await page.evaluate(()=>window.fake.saves.length),before+1)
        assert.equal(actual.cmd,'desktop_save_new_file')
        assert.equal(actual.headers['x-si-file'],undefined,'详情不使用原件目录绑定')
      }else{
        const [download]=await Promise.all([page.waitForEvent('download'),tracked.click()])
        assert.equal(download.suggestedFilename(),'test.docx')
        await draft.getByText(/已开始下载新稿/).waitFor()
      }
      assert.equal(generations.at(-1).draft_mode,'tracked')
      assert.equal(generations.at(-1).skip_blocked_adoptions,undefined)
      assert.deepEqual(generations.at(-1).items.map(i=>i.finding_id),adopted.map(f=>f.id))
      assert.deepEqual(unexpected,[]);assert.deepEqual(errors,[])
    }finally{await ctx.close()}
  }}finally{await browser.close()}
})
