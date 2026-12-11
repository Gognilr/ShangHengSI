// 临时验收分支：锁定真实 Tauri 可执行文件和 Vue 编译产物。仅模拟合成服务，不替换桌面 IPC。
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const https = require('node:https')
const { createHash } = require('node:crypto')
const { spawn } = require('node:child_process')
assert.equal(process.platform,'win32')
assert.equal(process.env.RUNNER_ENVIRONMENT,'github-hosted')
assert.equal(process.env.SHSI_WIN_FIXTURE,'1')
const [source, fixture, evidence] = process.argv.slice(2)
for (const dirname of [fixture,evidence]) assert.ok(path.resolve(dirname).startsWith(path.resolve(process.env.RUNNER_TEMP)+path.sep))
const dist=path.resolve(source,'frontend/dist'), scripts=__dirname, appFile=path.resolve(source,'desktop/src-tauri/target/debug/shangheng-si-desktop.exe')
const originalDir=path.join(fixture,'original'), newDir=path.join(fixture,'separate')
for (const dirname of [originalDir,newDir]) fs.mkdirSync(dirname)
const original=path.join(originalDir,'ORIGINAL.docx'), alternate=path.join(newDir,'SAVED.docx')
const input=fs.readFileSync(path.join(source,'backend/tests/fixtures/drafts/设备采购合同_第1稿.docx'))
const output=fs.readFileSync(path.join(source,'backend/tests/fixtures/drafts/设备采购合同_第2稿.docx'))
assert.notDeepEqual(input,output)
fs.writeFileSync(original,input)
const sha=createHash('sha256').update(input).digest('hex')
const id=n=>'22222222-0000-4000-8000-'+String(n).padStart(12,'0')
const tid=id(1),rid=id(2),fid=id(3),owner=id(9),stamp='2026-12-08T03:20:00Z'
const name='ORIGINAL.docx', lines=['设备采购合同','设备到货后应在七日内验收。']
const doc={id:fid,seq:1,is_main:true,original_name:name,ext:'docx',size_bytes:input.length,storage_mode:'server',
  temp_available:false,temp_last_used_at:stamp,temp_expires_at:stamp,temp_deleted_at:stamp,
  doc_type:'contract',doc_type_source:'user',page_count:1,paragraph_count:2,table_count:0,has_revisions:false,
  annotatable:true,warnings:[],parse_state:'done',parse_error:null,original_deleted_at:null,confirmed_at:stamp,prev_file_id:null}
const finding={id:id(11),seq:1,severity:'low',category:'legal',handling_status:'adopted',
  title:'虚构建议',problem:'核对条款',locs:['F1-P2'],marks:{},law_refs:[],cite_status:'verified',suggested_text:'虚构新条款'}
const preview={finding_id:finding.id,handling_status:'adopted',applicable:true,conflict_with:[],
  reason_code:null,preview_token:'1'.repeat(64)}
const round={id:rid,task_id:tid,run_no:1,status:'completed',stance:'purchase',source:'incoming',main_doc_type:'contract',
  model_label:'合成模型',queued_at:stamp,finished_at:stamp,queue_position:null,prompt_version:null,builtin_req_version:'3.9',
  company_req_version:null,started_at:stamp,chunk_count:1,progress:null,coverage:{summary:'已读取合成合同。',notes:[]},
  doc_summary:'本合同约定了设备验收期限。',doc_summary_marks:[],receipt:null,restore_stats:{},sanctions:{level:null,reasons:[]},
  requirement_results:[],findings:[finding],file_ids:[fid],scope:'full',template:null,user_note:null}
const session={id:tid,title:name,status:'active',stance:'purchase',source:'incoming',policy:'ai',busy:false,
  created_at:stamp,last_activity_at:stamp,files:[doc],participants:[],messages:[],file_count:1,original_deleted:false,
  generating:false,purpose:'chat',is_review:true,review_running:false,run_count:1,material_version:1,can_send:true,
  code_count:0,asr_enabled:false,mt_enabled:false,parse_progress:null,error_message:null,send_reason:null}
const user={id:owner,username:'synthetic',display_name:'虚构验收员',roles:[],permissions:['use.review','use.export','use.assistant'],
  must_change_password:false}
const token='only-for-loopback-v391-'+require('node:crypto').randomBytes(32).toString('hex')
const origin='https://127.0.0.1:48231'
let loggedIn=false, binding=0, context=0, generated=0, originalUpload=0, invalidGenerate=false
const server=https.createServer({key:fs.readFileSync(path.join(fixture,'leaf.key')),
  cert:fs.readFileSync(path.join(fixture,'leaf.pem'))},async(req,res)=>{
  const url=new URL(req.url,origin), send=(code,body)=>{res.writeHead(code,{'Content-Type':'application/json'});res.end(JSON.stringify(body))}
  if(!url.pathname.startsWith('/api/v1/')){
    const selected=path.resolve(dist,'.'+url.pathname)
    if(selected.startsWith(dist+path.sep)&&fs.existsSync(selected)&&fs.statSync(selected).isFile()){
      const mime={'.js':'text/javascript','.css':'text/css','.svg':'image/svg+xml','.woff2':'font/woff2'}
      res.writeHead(200,{'Content-Type':mime[path.extname(selected)]||'application/octet-stream'});fs.createReadStream(selected).pipe(res);return
    }
    if(path.extname(url.pathname)){res.writeHead(404).end();return}
    res.writeHead(200,{'Content-Type':'text/html; charset=utf-8'});fs.createReadStream(path.join(dist,'index.html')).pipe(res);return
  }
  const p=url.pathname.slice(7)
  let body={items:[],total:0}
  if(p==='/auth/login'&&req.method==='POST'){loggedIn=true;body={user,csrf_token:'synthetic'}}
  else if(p==='/auth/me'){if(!loggedIn)return send(401,{code:'UNAUTHORIZED',message:'synthetic sign-in needed'});body={user,alerts:[],csrf_token:'synthetic',version:'3.9.1'}}
  else if(p==='/auth/device/bind-code')body={bind_code:'synthetic-bind-code',expires_in:60}
  else if(p==='/auth/device/bind'){binding++;body={device_token:token}}
  else if(p==='/local-original/device/context'){
    if(req.headers.authorization!==`Bearer ${token}`)return send(401,{message:'fixture context not authenticated'})
    context++;body={owner_id:owner,device_id:id(90),server_instance_id:id(91)}
  }
  else if(p.startsWith('/local-original/device/')){originalUpload++;return send(500,{message:'unexpected origin transfer'})}
  else if(p==='/auth/announcements/next')body=null
  else if(p==='/assistant/sessions/'+tid)body=session
  else if(p==='/tasks/'+tid)body={...session,status:'reviewed',latest_run:round}
  else if(p.endsWith('/runs/outbound-block'))body=null
  else if(p.endsWith('/runs'))body={items:[round]}
  else if(p==='/runs/'+rid)body=round
  else if(p.endsWith('/nodes'))body={text_available:true,items:lines.map((text,i)=>({loc:'F1-P'+(i+1),kind:'paragraph',part:'body',ord:i+1,text,page:1}))}
  else if(p.endsWith('/redaction'))body={summary:{},suspects:[],items:[]}
  else if(p.endsWith('/revisions/preview'))body={run_id:rid,file_seq:1,file_sha256:sha,items:[preview]}
  else if(p.endsWith('/revisions/generate')){
    try{
      const data=[];for await(const chunk of req)data.push(chunk)
      const actual=JSON.parse(Buffer.concat(data))
      assert.equal(actual.file_sha256,sha)
      assert.equal(actual.skip_blocked_adoptions,true)
      assert.deepEqual(actual.items,[{finding_id:finding.id,preview_token:preview.preview_token}])
    }catch{invalidGenerate=true;return send(400,{message:'unexpected synthetic revision request'})}
    generated++
    // 首先故意采用与原件同名，实测新文件策略；另存为时同样由真正的原生对话框接收。
    res.writeHead(200,{'Content-Type':'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
      'Content-Disposition':'attachment; filename="ORIGINAL.docx"','X-SI-Applied':'1','X-SI-Skipped':'0'})
    return res.end(output)
  }
  send(200,body)
})
const delay=ms=>new Promise(r=>setTimeout(r,ms))
async function until(fn, label, timeout=18000){
  const limit=Date.now()+timeout; let last
  do {try{const result=await fn();if(result)return result}catch(e){last=e}
    await delay(175)
  }while(Date.now()<limit)
  throw new Error(label+(last?' / '+last.message:''))
}
function runUi(mode,pid,value=''){
  return new Promise((resolve,reject)=>{
    const pp=spawn('pwsh',['-NoLogo','-NoProfile','-NonInteractive','-File',path.join(scripts,'hosted_v391_native_ui.ps1'),
      '-Mode',mode,'-AppPid',String(pid),'-Value',value||'-','-Evidence',evidence],{stdio:['ignore','pipe','inherit']})
    let stdout='';pp.stdout.on('data',d=>stdout+=d)
    pp.on('error',reject); pp.on('exit',code=>code===0?resolve(stdout.trim()):reject(Error(`Win32 ${mode} exited ${code}: ${stdout.trim()}`)))
  })
}
async function connect(){
  const target=await until(async()=>{
    const r=await fetch('http://127.0.0.1:48232/json/list',{signal:AbortSignal.timeout(900)})
    return (await r.json()).find(t=>t.type==='page' && t.url.startsWith(origin))
  },'真实 WebView2 未打开回环 HTTPS',45000)
  const ws=new WebSocket(target.webSocketDebuggerUrl)
  await new Promise((resolve,reject)=>{ws.addEventListener('open',resolve,{once:true});ws.addEventListener('error',reject,{once:true})})
  const pending=new Map();let seq=0
  ws.addEventListener('message',e=>{
    const data=JSON.parse(e.data); const found=pending.get(data.id);if(!found)return
    pending.delete(data.id);clearTimeout(found.timeout)
    if(data.error)found.reject(new Error(data.error.message));else found.resolve(data.result)
  })
  const call=(method,params={})=>new Promise((resolve,reject)=>{
    const id=++seq
    const timeout=setTimeout(()=>{pending.delete(id);reject(Error('CDP timeout: '+method))},9000)
    pending.set(id,{resolve,reject,timeout}); ws.send(JSON.stringify({id,method,params}))
  })
  const ev=async expression=>{
    const res=await call('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true})
    if(res.exceptionDetails)throw Error(res.exceptionDetails.exception?.description||res.exceptionDetails.text)
    return res.result.value
  }
  return {call,ev,close:()=>ws.close()}
}
const buttons=(s,t)=>`Array.from(document.querySelectorAll(${JSON.stringify(s)})).find(b=>b.getClientRects().length && b.innerText.trim()===${JSON.stringify(t)})`
async function click(c,s,t){const e=buttons(s,t);await until(()=>c.ev(`!!(${e}) && !(${e}).disabled`),'未找到可用按钮 '+t);await c.ev(`Boolean((${e}).click()||true)`)}
const notice=(c,s)=>until(()=>c.ev(`document.querySelector('.save-feedback')?.textContent.includes(${JSON.stringify(s)})`),'未显示 '+s)
const location=(c,p)=>c.call('Page.navigate',{url:origin+p})
function fileReady(expected){return fs.existsSync(expected)&&fs.readFileSync(expected).equals(output)}
async function flow(app){
  const c=await connect()
  try{
    await until(()=>c.ev(`typeof window.__TAURI_INTERNALS__?.invoke==='function' && !!document.querySelector('input[autocomplete=username]')`),'未出现桌面登录页')
    await c.ev(`for(const [q,v] of [['username','synthetic'],['current-password','Fixture123']]){const e=document.querySelector('input[autocomplete='+q+']');e.value=v;e.dispatchEvent(new Event('input',{bubbles:true}))}`)
    const noKeep=await c.ev(`(()=>{const e=[...document.querySelectorAll('.remember-row .el-checkbox')].find(x=>x.innerText.includes('保持登录'));if(!e)return false;e.click();return true})()`)
    assert.equal(noKeep,true,'必须在虚构会话中关闭持久登录，不在 CI 写入账户凭据')
    await click(c,'button','登录')
    await until(()=>binding===1,'真实设备绑定请求未发生')
    await location(c,'/review')
    await click(c,'button','本地保留')
    await click(c,'[role=dialog] button','确认保留方式')
    await until(()=>c.ev(`![...document.querySelectorAll('[role=dialog]')].some(d=>d.getClientRects().length&&d.innerText.includes('确认保留方式'))`),
      '首次切换未完成或发生额外原生确认')
    assert.equal(await runUi('None',app.pid),'no-native-dialog')
    assert.ok(context>=1)
    console.log('native retention switch: completed in WebView2, authenticated IPC, no extra native modal')
    await location(c,'/assistant/'+tid+'?mode=review')
    const bar='aside.rail > section[aria-label="保存已采纳的工作稿"]'
    const checked=()=>c.ev(`document.querySelector(${JSON.stringify(bar+' input[type=checkbox]')})?.checked`)
    await until(checked,'同目录保存未默认勾选')
    const save=()=>click(c,bar+' button','保存修改版本（1）')
    await save()
    assert.equal(await runUi('Pick',app.pid,original),'native-file-dialog')
    await notice(c,'已保存到本机')
    assert.equal(await runUi('None',app.pid),'no-native-dialog')
    assert.deepEqual(fs.readFileSync(original),input,'原件不得覆盖')
    assert.equal(fs.readdirSync(originalDir).filter(n=>fileReady(path.join(originalDir,n))).length,1)
    assert.equal(fs.existsSync(alternate),false)
    console.log('native first save: selected original for local fingerprint verification; new sibling file, original unchanged')
    await save()
    await until(()=>fs.readdirSync(originalDir).filter(n=>fileReady(path.join(originalDir,n))).length===2,'再存未生成不同名的新文件')
    await notice(c,'已保存到本机')
    assert.equal(await runUi('None',app.pid),'no-native-dialog')
    console.log('native repeat save: remembered verified original, no chooser; no-clobber sibling created')
    await c.ev(`document.querySelector(${JSON.stringify(bar+' .el-checkbox')}).click()`)
    assert.equal(await checked(),false)
    await save()
    assert.equal(await runUi('Save',app.pid,alternate),'native-file-dialog')
    await until(()=>fileReady(alternate),'真实另存为目标不存在或内容不符')
    await notice(c,'已保存到本机')
    assert.equal(generated,3)
    assert.equal(invalidGenerate,false)
    assert.equal(originalUpload,0)
    assert.deepEqual(fs.readFileSync(original),input,'三个出口均不得改动原件')
    const {data}=await c.call('Page.captureScreenshot',{format:'png'})
    fs.writeFileSync(path.join(evidence,'native-review-save.png'),Buffer.from(data,'base64'))
    console.log('native alternate save: unchecked opens actual Windows save dialog and writes requested new DOCX only')
  }finally{c.close()}
}
async function main(){
  await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(48231,'127.0.0.1',resolve)})
  const p=spawn(appFile,[],{env:{...process.env,WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS:'--remote-debugging-port=48232 --remote-debugging-address=127.0.0.1'},
    stdio:['ignore','ignore','pipe']})
  p.stderr.on('data',b=>fs.appendFileSync(path.join(evidence,'client-stderr.log'),b))
  p.on('error',e=>console.error(e.message))
  let failed=false
  try{
    for(const [name,fn] of [['native-flow',()=>flow(p)],['native-tray',async()=>{console.log(await runUi('Tray',p.pid))}]]){
      let rc=0
      try{await fn()}catch(err){console.error(name,err.stack);failed=true;rc=1}
      fs.writeFileSync(path.join(evidence,name+'.exit'),rc+'\n')
    }
  }finally{
    p.kill();server.closeAllConnections();server.close()
  }
  process.exitCode=failed?1:0
}
main().catch(e=>{console.error(e.stack);process.exitCode=1;server.closeAllConnections();server.close()})
