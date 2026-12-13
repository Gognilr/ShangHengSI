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
const adopted = Array.from({length:8},(_,i)=>i+1).map(n=>({id:id(10+n),seq:n,severity:'low',category:'legal',handling_status:'adopted',
  title:'虚构建议'+n,problem:'核对条款',locs:['F1-P'+(n%2+1)],marks:{},law_refs:[],cite_status:'verified',suggested_text:'虚构新条款',discussed_text:n===1?'虚构讨论稿':null}))
const currentDoc={...doc,storage_mode:'server',sha256:undefined}, variantRun={...round,findings:adopted}
function preview(findings,kind,overrides){
  return findings.map((f,i)=>{
    const rejected=kind==='all'||(kind==='mixed'&&i===0)
    const marks=kind==='manual'&&i===0&&!overrides?.[f.id]
    const absent=kind==='mixed'&&i===1
    const conflict=kind==='mixed'&&(i===2||i===3)
    const reason=rejected?'UNVERIFIED_CITE':absent?'MISSING_CLAUSE':marks?'UNRESOLVED_MARKS':null
    const text_source=overrides?.[f.id]?'override':f.use_discussed?'discussed':'suggested'
    return {finding_id:f.id,title:f.title,handling_status:f.handling_status,loc:f.locs[0],applicable:!reason,
      conflict_with:conflict?[findings[5-i].id]:[],reason_code:reason,warnings:[],editable_for_marks:marks,
      reason_text:rejected?'原文引用未经精确核验，为避免误改已跳过':absent?'缺少条款':marks?'存在未还原文字':null,
      replacement:overrides?.[f.id]||(f.use_discussed?f.discussed_text:f.suggested_text),text_source,
      preview_token:(text_source==='override'?'a':f.use_discussed?'b':String(i+1)).repeat(64)}
  })
}
test('实际路由：意见栏内保存、混合采纳不假报变化、桌面两种路径与旧壳首次切换',async()=>{
  const browser=await chromium.launch({executablePath:process.env.CHROME_BIN,headless:true,args:['--disable-dev-shm-usage','--no-sandbox']})
  try {for(const [desktop,deny] of [[false,false],[true,false],[false,true]]){
    const ctx=await browser.newContext({acceptDownloads:!deny,viewport:{width:deny?1440:1366,height:768},reducedMotion:'reduce',serviceWorkers:'block'})
    try{
      const page=await ctx.newPage(), generations=[],errors=[],unexpected=[]
      page.setDefaultTimeout(7500)
      page.on('pageerror',e=>errors.push(e.message))
      page.on('dialog',async d=>{unexpected.push(d.type());await d.dismiss()})
      let race=false, kind='mixed', noExport=false
      const findings=adopted.map(f=>({...f})),run={...variantRun,findings}
      // 模拟桌面桥在部分轮次仍可处理、预检和另存已返回的意见。
      if(desktop) Object.assign(run,{status:'partial',error_message:'第 2 段审核失败，结果不完整'})
      if(desktop)await page.addInitScript(()=>{
        window.fake={version:'3.9.0',location:'changed',saves:[],settings:[]}
        window.__TAURI_INTERNALS__={invoke:async(cmd,args,options)=>{
          const f=window.fake
          if(cmd==='desktop_get_app_info')return {version:f.version}
          if(cmd==='desktop_binding_preference'){if(args.mode)f.settings.push(args.mode);return {mode:args.mode||'server'}}
          if(cmd==='desktop_binding_action')return {status:args.action==='save-location'?f.location:'ready'}
          if(['desktop_save_beside_original','desktop_save_new_file'].includes(cmd)){
            f.saves.push({cmd,headers:options.headers});return {status:f.cancel?'cancelled':'saved',fileName:'合成新稿.docx'}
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
        if(p==='/auth/me')body={user:{id:owner,username:'fixture',display_name:'验收样例',roles:[],permissions:noExport?['use.review']:['use.review','use.export','use.assistant'],must_change_password:false},alerts:[],csrf_token:'fixture',version:'3.9.1'}
        else if(p==='/auth/announcements/next')body=null
        else if(p==='/assistant/sessions/'+tid)body={...session,files:[currentDoc]}
        else if(p==='/tasks/'+tid)body={...session,status:'reviewed',files:[currentDoc],latest_run:run}
        else if(p.endsWith('/runs/outbound-block'))body=null
        else if(p.endsWith('/runs'))body={items:[run]}
        else if(p==='/runs/'+rid)body=run
        else if(p.endsWith('/nodes'))body={text_available:true,items:lines.map((text,i)=>({loc:'F1-P'+(i+1),kind:'paragraph',part:'body',ord:i+1,text,page:1}))}
        else if(p.endsWith('/redaction'))body={summary:{},suspects:[],items:[]}
        else if(p.startsWith('/findings/')&&r.request().method()==='PATCH'){
          body=Object.assign(findings.find(f=>p.endsWith('/'+f.id)),r.request().postDataJSON())
        }
        else if(p.endsWith('/revisions/preview'))body={run_id:rid,file_seq:1,file_sha256:sha,
          items:preview(findings,kind,r.request().postDataJSON().overrides)}
        else if(p.endsWith('/revisions/generate')){
          generations.push(r.request().postDataJSON())
          if(race)return r.fulfill({status:409,json:{code:'DRAFT_CHANGED',message:'采纳条目已变化，未生成文件'}})
          const partial=kind==='mixed'&&generations.at(-1).skip_blocked_adoptions===true
          return r.fulfill({contentType:'application/octet-stream',headers:{'Content-Disposition':'attachment; filename="test.docx"','X-SI-Applied':partial?'4':'8','X-SI-Skipped':partial?'4':'0'},body:Buffer.from('synthetic')})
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
      const save=bar.getByRole('button',{name:'保存修改版本',exact:true})
      const partial=bar.getByRole('button',{name:'仅保存可写的 4 处'})
      const draft=page.getByRole('dialog',{name:/合同工作稿/})
      const clean=draft.getByRole('button',{name:(desktop?'另存':'下载')+' Word 清稿（8 处）',exact:true})
      const details=bar.getByRole('button',{name:'工作稿详情',exact:true})
      const review=bar.getByRole('button',{name:'4 处需核对'})
      const close=async()=>{await draft.getByRole('button',{name:'关闭',exact:true}).click();await draft.waitFor({state:'hidden'})}
      await bar.getByText('已采纳 8 处 · 待核对').waitFor()
      if(deny){
        kind='clear'
        const [dl]=await Promise.all([page.waitForEvent('download'),save.click()])
        assert.ok(await dl.failure())
        await bar.getByText('待确认',{exact:true}).waitFor()
        assert.equal(await bar.getByText(/已保存到本机/).count(),0)
        await bar.getByText(/已发起下载，请在下载记录中确认/).waitFor()
        noExport=true
        await page.reload()
        await page.getByText('虚构建议1',{exact:true}).first().waitFor()
        assert.equal(await bar.count(),0)
        continue
      }
      await save.click()
      await partial.waitFor()
      assert.equal(generations.length,0,'混合项先告知，不可直接生成')
      await review.click()
      await draft.getByText(/原文引用未经精确核验/).waitFor()
      assert.equal(await draft.locator('article').count(),4)
      const footer=await clean.boundingBox()
      assert.ok(footer && footer.y + footer.height <= page.viewportSize().height,'短屏也应直接看到完整保存与部分输出按钮')
      assert.equal(await clean.isEnabled(),false)
      await draft.getByRole('button',{name:'查看原文位置'}).first().click()
      await draft.waitFor({state:'hidden'})
      if(desktop){
        const beside=bar.getByRole('checkbox',{name:'默认保存至原文件同目录'})
        assert.ok(await beside.isChecked())
        assert.equal(await bar.getByText(/如尚未关联，首次保存/).count(), 0)
        const locationBox = await bar.locator('.el-checkbox').boundingBox()
        const saveBox = await partial.boundingBox()
        assert.ok(locationBox && saveBox && (locationBox.x + locationBox.width <= saveBox.x + 1
          || locationBox.y + locationBox.height <= saveBox.y + 1), '先选保存位置，再到保存按钮')
        if (process.env.SH391_SAVE_SCREEN) await bar.screenshot({path: process.env.SH391_SAVE_SCREEN})
        await partial.click()
        await bar.getByText(/未匹配到这份送审原件/).waitFor()
        assert.equal(generations.length,0)
        await page.evaluate(()=>{window.fake.location='ready'})
        await partial.click()
        await bar.getByText(/写入 4 处，另有 4 处未写入。已保存到本机/).waitFor()
        assert.equal(await page.evaluate(()=>window.fake.saves[0].cmd),'desktop_save_beside_original')
        assert.equal(await page.evaluate(()=>window.fake.saves[0].headers['x-si-sha256']),sha)
        await bar.getByText('默认保存至原文件同目录',{exact:true}).click()
        assert.equal(await beside.isChecked(),false)
        await partial.click()
        await page.waitForFunction(()=>window.fake.saves.length===2)
        assert.equal(await page.evaluate(()=>window.fake.saves[1].cmd),'desktop_save_new_file')
        race=true
        await partial.click()
        await bar.getByText(/采纳条目已变化/).waitFor()
        assert.equal(await page.evaluate(()=>window.fake.saves.length),2)
        await bar.getByRole('button',{name:'重新读取意见'}).click()
        await save.waitFor()
        assert.equal(generations.length,3,'刷新只读，禁止自动生成或再次写盘')
      }else{
        assert.equal(await bar.getByRole('checkbox').count(),0)
        const [dl]=await Promise.all([page.waitForEvent('download'),partial.click()])
        assert.equal(dl.suggestedFilename(),'test.docx')
        assert.equal(await dl.failure(),null)
        await bar.getByText(/写入 4 处，另有 4 处未写入。已发起下载/).waitFor()
        await review.click()
        await clean.waitFor()
        assert.equal(await clean.isEnabled(),false)
        const [part]=await Promise.all([page.waitForEvent('download'),draft.getByRole('button',{name:'仅下载可写的 4 处'}).click()])
        assert.equal(await part.failure(),null)
        await draft.getByText(/写入 4 处，另有 4 处未写入。已发起下载/).waitFor()
        await close()
      }
      assert.equal(generations.length,desktop?3:2)
      for(const req of generations){assert.equal(req.skip_blocked_adoptions,true);assert.deepEqual(req.items.map(i=>i.finding_id),adopted.map(f=>f.id))}
      race=false
      kind='all'
      await (desktop?details:review).click()
      await draft.getByText(/可写入 0 处/).waitFor()
      assert.equal(await clean.isEnabled(),false)
      assert.equal(await draft.getByRole('button',{name:/可写的/}).count(),0)
      await close()
      await bar.getByRole('button',{name:'重新核对'}).click()
      await bar.getByText(/没有可自动写入/).waitFor()
      assert.equal(generations.length,desktop?3:2)
      kind='clear'
      await bar.getByRole('button',{name:'8 处需核对'}).click()
      await draft.getByText(/可写入 8 处/).waitFor()
      assert.ok(await clean.isEnabled())
      if(desktop){
        await page.evaluate(()=>{window.fake.cancel=true})
        await clean.click()
        await draft.getByText(/已取消本机保存/).waitFor()
        await close()
        await bar.getByText('清稿待保存').waitFor()
        await page.evaluate(()=>{window.fake.cancel=false})
        await details.click()
      }
      await draft.getByRole('radio',{name:'保留本次修订痕迹',exact:true}).click()
      const tracked=draft.getByRole('button',{name:(desktop?'另存':'下载')+'带修订痕迹的 Word（8 处）',exact:true})
      if(desktop){
        const before=await page.evaluate(()=>window.fake.saves.length)
        await tracked.click()
        await draft.getByText(/留痕版，写入 8 处。已保存到本机/).waitFor()
        const actual=await page.evaluate(()=>window.fake.saves.at(-1))
        assert.equal(await page.evaluate(()=>window.fake.saves.length),before+1)
        assert.equal(actual.cmd,'desktop_save_new_file')
        assert.equal(actual.headers['x-si-file'],undefined,'详情不使用原件目录绑定')
      }else{
        const [download]=await Promise.all([page.waitForEvent('download'),tracked.click()])
        assert.equal(download.suggestedFilename(),'test.docx')
        await draft.getByText(/留痕版，写入 8 处。已发起下载/).waitFor()
      }
      assert.equal(generations.at(-1).draft_mode,'tracked')
      assert.equal(generations.at(-1).skip_blocked_adoptions,undefined)
      assert.deepEqual(generations.at(-1).items.map(i=>i.finding_id),adopted.map(f=>f.id))
      await close()
      await bar.getByText(/留痕版，写入 8 处/).waitFor()
      if(desktop){
        await bar.getByText('清稿待保存').waitFor()
        await details.click()
        await clean.click()
        await draft.getByText(/清稿，写入 8 处。已保存到本机/).waitFor()
        await close()
        await bar.getByText(/清稿，写入 8 处。已保存到本机/).waitFor()
        assert.equal(await bar.locator('.save-pending').count(),0,'详情保存同步到底栏')
        assert.equal(await page.locator('.export-split .main').innerText(),'导出报告')
        await page.getByText('虚构建议1',{exact:true}).first().click()
        await page.getByRole('radio',{name:'讨论修改稿',exact:true}).first().click()
        await bar.getByText('清稿待保存').waitFor()
        await bar.getByText('已采纳 8 处 · 待核对').waitFor()
        kind='manual'
        await details.click()
        await draft.getByRole('button',{name:'核对未还原文字'}).click()
        await draft.getByRole('textbox',{name:'核对后的条文'}).fill('人工核对后的虚构条款')
        await draft.getByRole('button',{name:'复检条文'}).click()
        await clean.click()
        await draft.getByText(/人工调整清稿，写入 8 处。已保存到本机/).waitFor()
        await close()
        await bar.getByText('清稿待保存').waitFor()
      }else{
        await bar.getByText('待确认',{exact:true}).waitFor()
        assert.equal(await bar.getByText(/已保存到本机/).count(),0)
      }
      assert.deepEqual(unexpected,[]);assert.deepEqual(errors,[])
    }finally{await ctx.close()}
  }}finally{await browser.close()}
})
