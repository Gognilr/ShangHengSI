/* Synthetic relay page for an actual disposable Windows client; no app-side changes. */
const ipc=window.__TAURI_INTERNALS__
const send=(kind,data={})=>new Promise(resolve=>{
  const u=new URL('/fixture/report',location.origin)
  u.searchParams.set('event',JSON.stringify({kind,...data}))
  const img=new Image()
  const done=()=>resolve()
  img.onload=done;img.onerror=done
  img.src=u.href
  setTimeout(done,750)
})
const sleep=(ms)=>new Promise(r=>setTimeout(r,ms))
let consent=false
async function watch(event,handler){
  const cb=ipc.transformCallback((e)=>handler(e.payload))
  await ipc.invoke('plugin:event|listen',{event,target:{kind:'Any'},handler:cb})
}
async function main(){
  await ipc.invoke('desktop_frontend_ready')
  await send('frontend-ready-ack')
  const info=await ipc.invoke('desktop_get_app_info')
  for(let i=0;i<60&&document.visibilityState!=='visible';i++) await sleep(100)
  if(document.visibilityState!=='visible')throw Error('fixture page was not visible')
  await send('client-ready',{version:info.version})
  if(info.version==='3.9.901') return
  const c=await ipc.invoke('desktop_check_update')
  if(c.status!=='available'||c.currentVersion!=='3.9.1'||c.latestVersion!=='3.9.901')throw Error('missing signed synthetic update')
  await send('discovery',{current:c.currentVersion,latest:c.latestVersion})
  await watch('desktop:update-resume',()=>{void send('resume')})
  await watch('desktop:update-quiesce',async (nonce)=>{
    if(!/^[a-f0-9]{32}$/.test(nonce))throw Error('invalid challenge');
    // No challenge/token or credential leaves the fixture page.
    await send('challenge',{ready:consent})
    await ipc.invoke('desktop_update_ack',{nonce,ready:consent})
  })
  const guard={token:'fixture-no-real-recording',kind:'recording'}
  const count=await ipc.invoke('desktop_set_busy_guard',{...guard,active:true})
  if(count!==1)throw Error('busy guard not accepted')
  async function mustDefer(stage){
    try { await ipc.invoke('desktop_install_update') }
    catch (e) {
      if(!String(e).includes('\u5df2\u63a8\u8fdf\u66f4\u65b0'))throw Error(stage+': unexpected rejection')
      await send(stage)
      return
    }
    throw Error(stage+': update executed while guarded')
  }
  await mustDefer('busy-blocked')
  await ipc.invoke('desktop_set_busy_guard',{...guard,active:false})
  await mustDefer('page-denied')
  consent=true
  await send('accept-for-install')
  try { await ipc.invoke('desktop_install_update') }
  catch(e) { await send('install-error',{message:String(e).slice(0,200)}) }
}
send('js-start',{bridge:typeof ipc?.invoke==='function'}).then(main).catch(e=>{void send('driver-error',{message:String(e).slice(0,200)})})
