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
const out = process.env.D02_SCREENSHOTS
async function capture(page,n) {
  if (!out) return
  fs.mkdirSync(out,{recursive:true})
  await page.evaluate(async()=>{
    await document.fonts.ready
    const intro=document.getAnimations().filter(a=>a.playState==='running' && Number.isFinite(a.effect?.getComputedTiming().endTime))
    await Promise.race([Promise.allSettled(intro.map(a=>a.finished)), new Promise(r=>setTimeout(r,1800))])
    await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))
  })
  await page.waitForTimeout(550) // 给既有工作台首屏进入动效留下完成时间；不修改页面样式。
  await page.screenshot({path:path.join(out,n+'.png'),animations:'allow'})
}

test('合成文件：双端保留方式、原件到期和改稿提示不会改变外发策略或覆盖历史',async()=>{
  const b=await chromium.launch({executablePath:process.env.CHROME_BIN,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']})
  try {
    for (const desktop of [false,true]) {
      for (const dark of [false,true]) {
        const combo=(desktop?'desktop-adapter':'web')+'-'+(dark?'dark-xl-reduced':'light-default')
        const ctx=await b.newContext({viewport:{width:1440,height:960},deviceScaleFactor:1,serviceWorkers:'block',
          colorScheme:dark?'dark':'light',reducedMotion:dark?'reduce':'no-preference'})
        const page=await ctx.newPage(), api=[], errors=[], outside=[]
        page.setDefaultTimeout(15_000)
        page.on('pageerror',e=>errors.push(e.message))
        await page.addInitScript(({desktop,dark})=>{
          localStorage.setItem('si.appearance', JSON.stringify({shell:dark?'night':'light',fx:dark?'off':'full',fs:dark?'xl':'md'}))
          if(!desktop) return
          window.__bindings=[]; window.__fixtureState=dark?'unavailable':'missing'
          window.__TAURI_INTERNALS__={invoke:async(cmd,args)=>{
            window.__bindings.push({cmd,args})
            if(cmd==='desktop_get_app_info')return {version:'3.9.1'}
            if(cmd==='desktop_binding_preference'){
              if(args.mode) sessionStorage.setItem('fixtureMode',args.mode)
              return {mode:sessionStorage.getItem('fixtureMode')||'server'}
            }
            if(cmd==='desktop_binding_upload')return {status:'cancelled'}
            if(cmd==='desktop_binding_action'){if(args.action==='rebind')window.__fixtureState='changed';return {status:window.__fixtureState}}
            return null
          }}
        },{desktop,dark})
        let current={...doc}
        await ctx.route('**/*',async r=>{
          const url=new URL(r.request().url())
          if(url.origin!==BASE){outside.push(url.origin);return r.abort()}
          if(!url.pathname.startsWith('/api/v1/')){
            if(r.request().resourceType()==='document')return r.fulfill({path:path.join(dist,'index.html')})
            const file=path.resolve(dist,'.'+url.pathname)
            return file.startsWith(dist+path.sep)&&fs.existsSync(file) ? r.fulfill({path:file}) : r.fulfill({status:404})
          }
          const p=url.pathname.slice(7),method=r.request().method()
          api.push([p,method])
          let body={items:[],total:0,page:1,page_size:20}, status=200
          if(p==='/auth/me')body={user:{id:owner,username:'fixture',display_name:'验收样例',roles:[],permissions:['use.review','use.assistant','use.export'],must_change_password:false},alerts:[],csrf_token:'fixture',version:'3.9'}
          else if(p==='/auth/notice')body={ip:null,at:null}
          else if(p==='/auth/announcements/next')body=null
          else if(p==='/auth/release-notes')body={user_id:owner,server_version:'3.9.1',items:[],pending_version:null}
          else if(p==='/assistant/sessions/'+tid)body={...session,files:[current]}
          else if(p==='/runs/'+rid)body=round
          else if(p.endsWith('/runs/outbound-block'))body=null
          else if(p.endsWith('/runs'))body={items:[round]}
          else if(p.endsWith('/nodes'))body={text_available:true,items:lines.map((text,i)=>({loc:'F1-P'+(i+1),kind:'paragraph',part:'body',ord:i+1,text,page:1}))}
          else if(p.endsWith('/redaction'))body={summary:{},suspects:[],items:[]}
          else if(p.endsWith('/stats'))body={masked:0,blocked:0,calls:0}
          else if(p.endsWith('/reassociate')) {
            status=409;body={code:'FILE_SHA256_MISMATCH',message:'选择的文件不是本次审核的原稿。'}
          }
          return r.fulfill({status,contentType:'application/json',body:JSON.stringify(body)})
        })
        try {
          await page.goto(BASE+'/review')
          const mode=page.getByRole('group',{name:'原件保留方式'})
          const drop=page.getByRole('button',{name:'选择要审核的文件'})
          await drop.waitFor()
          if(desktop){
            const server=mode.getByRole('button',{name:'服务器保留'})
            await server.waitFor()
            assert.equal(await server.getAttribute('aria-pressed'),'true')
            const local=mode.getByRole('button',{name:'本地保留'})
            await local.click()
            await page.getByRole('dialog',{name:'选择原件保留方式'}).getByRole('button',{name:'确认保留方式'}).click()
            await page.waitForFunction(()=>document.querySelector('.mode-button[aria-pressed="true"]')?.textContent.includes('本地保留'))
            assert.ok(await page.evaluate(who=>window.__bindings.some(c=>c.cmd==='desktop_binding_preference'&&c.args.ownerId===who&&c.args.mode==='local'),owner))
          }else assert.equal(await mode.count(),0)
          await capture(page,combo+'-entry')
          if(desktop){
            await mode.getByRole('button',{name:'服务器保留'}).click()
            await page.getByRole('dialog',{name:'选择原件保留方式'}).getByRole('button',{name:'确认保留方式'}).click()
            await page.waitForFunction(()=>sessionStorage.getItem('fixtureMode')==='server')
          }
          await page.goto(BASE+'/assistant/'+tid+'?mode=review')
          const notice=page.locator('.original-notice').first()
          await notice.waitFor()
          if(desktop){
            await page.locator('.original-notice[data-state="'+(dark?'unavailable':'missing')+'"]').first().waitFor()
            await capture(page,combo+(dark?'-unavailable':'-missing'))
            if(dark)await page.evaluate(()=>{window.__fixtureState='changed'})
            await notice.getByRole('button',{name:dark?'重试':'重新关联文件'}).click()
            await page.getByRole('button',{name:'作为新稿复审'}).first().waitFor()
            assert.ok(await page.evaluate(({fid,sha})=>window.__bindings.some(c=>c.cmd==='desktop_binding_action'&&c.args.action==='status'&&c.args.fileId===fid&&c.args.expectedSha256===sha),{fid,sha}))
          }else{
            const match=page.getByRole('button',{name:'临时提供匹配原件'}).first()
            await match.waitFor()
            await capture(page,combo+'-missing')
            const chooser=page.waitForEvent('filechooser')
            await match.click()
            await (await chooser).setFiles({name:'changed.docx',mimeType:'application/octet-stream',buffer:Buffer.from('synthetic changed file')})
            await page.getByRole('button',{name:'作为新稿复审'}).first().waitFor()
            assert.ok(api.some(([p,m])=>p.endsWith('/reassociate')&&m==='POST'))
          }
          // The active filename and marker must stay side by side; wide toolbars must not hide context.
          const header=await page.locator('.chat-head').evaluate(el=>{
            const rect=q=>el.querySelector(q).getBoundingClientRect(), head=el.getBoundingClientRect();
            const file=rect('.file-heading .title'),badge=rect('.original-badge'),meta=rect('#ws-head-sub');
            return {fileWidth:file.width,axis:Math.abs((file.top+file.height/2)-(badge.top+badge.height/2)),
                    metadataVisible:meta.bottom<=head.bottom+1,overflow:el.scrollWidth-el.clientWidth}
          })
          assert.ok(header.fileWidth>80 && header.axis<8 && header.metadataVisible && header.overflow<=1,
                    combo+': clipped active-file header '+JSON.stringify(header))
          await capture(page,combo+'-conflict')
          assert.ok(!api.some(([p,m])=>p.endsWith('/revisions/generate') || p.endsWith('/new-local-draft') || m==='PATCH'))
          if(desktop){
            // Historical all-local context remains authoritative when NEW tasks now default to server.
            await page.getByRole('button',{name:'文件 1',exact:true}).click()
            await page.getByRole('button',{name:'加入文件',exact:true}).click()
            await page.waitForFunction(()=>window.__bindings.some(v=>v.cmd==='desktop_binding_upload'))
            const bound=await page.evaluate(()=>({mode:sessionStorage.getItem('fixtureMode'),calls:window.__bindings.filter(v=>v.cmd==='desktop_binding_upload')}))
            assert.equal(bound.mode,'server');assert.equal(bound.calls.length,1)
            assert.equal(bound.calls[0].args.conversationId,tid);assert.equal(bound.calls[0].args.ownerId,owner)
            assert.ok(!bound.calls[0].args.prevFileId)
            assert.ok(!api.some(([p,m])=>p.endsWith('/files') && m==='POST'))
          }
          assert.deepEqual(errors,[]);assert.deepEqual(outside,[])
        } finally{await ctx.close()}
      }
    }
  } finally{await b.close()}
})
