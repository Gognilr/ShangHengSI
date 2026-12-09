//! 桌面端只维护当前设备的观察和待送检队列。所有财务匹配、授权与核实由公司服务器决定。
use crate::{cred, notify, queue::{self, Queue}, session::{self, FolderEndpoint}, watcher, AppState};
use crate::config::EffectiveConfig;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{sync::Mutex, time::{Duration, SystemTime, UNIX_EPOCH}};
use tauri::{AppHandle, Emitter, Manager, WebviewWindow};
use tauri_plugin_dialog::DialogExt;

#[derive(Clone, Deserialize, PartialEq, Eq)]
struct Scope { owner_id: String, device_id: String, server_instance_id: String }

pub(crate) fn uuid_text(s: &str) -> bool {
    s.len() == 36 && s.bytes().enumerate().all(|(i,c)| if [8,13,18,23].contains(&i) {c==b'-'} else {c.is_ascii_hexdigit()})
}
impl Scope {
    fn valid(&self) -> bool { [&self.owner_id,&self.device_id,&self.server_instance_id].iter().all(|x| uuid_text(x)) }
    fn pack(&self) -> String { format!("{}:{}:{}", self.server_instance_id,self.owner_id,self.device_id) }
    fn unpack(s:&str)->Option<Self>{
        let v:Vec<_>=s.split(':').collect();
        if v.len()!=3{return None}
        let c=Self{server_instance_id:v[0].into(), owner_id:v[1].into(),device_id:v[2].into()};
        c.valid().then_some(c)
    }
}
fn digest(b:impl AsRef<[u8]>)->String {hex::encode(Sha256::digest(b))}
fn profile(c:&EffectiveConfig)->String{digest(format!("{}|{}",c.origin,c.cert_sha256))}
fn now()->i64 {SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs() as i64}
fn stamp(t:i64)->Result<String,String>{
    time::OffsetDateTime::from_unix_timestamp(t).ok().and_then(|v|v.format(&time::format_description::well_known::Rfc3339).ok()).ok_or_else(||"观察时间无效".into())
}
#[derive(Clone, Serialize)]
pub struct Status {pub bound:bool,pub paused:bool,pub recursive:bool,pub pending:usize,pub state:String}
impl Status {
    fn empty(state:&str)->Self { Self{bound:false,paused:true,recursive:true,pending:0,state:state.into()} }
}
#[derive(Default)]
struct Inner {active:Option<(String,Scope,Queue)>,last:String, click:Option<(Scope,String)>}
#[derive(Default)]
pub struct Runtime(Mutex<Inner>);
impl Runtime {
    pub fn clear(&self){if let Ok(mut g)=self.0.lock(){*g=Inner::default()}}
}
struct Auth {cfg:EffectiveConfig, token:String, scope:Scope, online:bool}
fn auth(app:&AppHandle,g:&mut Inner,interactive:bool)->Result<Auth,String>{
    let state=app.state::<AppState>();
    let cfg=state.effective.read().ok().and_then(|x|x.clone()).ok_or("尚未连接公司服务器")?;
    let token=cred::load_device_token(&cfg.origin)?.ok_or_else(||{*g=Inner::default();"请先绑定设备登录".to_owned()})?;
    let key=profile(&cfg);
    let active_key=digest(format!("{key}|{token}"));
    if g.active.as_ref().is_some_and(|(k,_,_)|k!=&active_key){*g=Inner::default();}
    let cached=if let Some((_,s,_))=&g.active { Some(s.clone()) } else {
        queue::remembered_owner(&state.local_data_dir,&key,&token)?.as_deref().and_then(Scope::unpack)
    };
    // 未启用目录监听的安装不因驻托盘发送网络探活。
    if !interactive && cached.is_none(){return Err("尚未启用发票夹".into())}
    let live=session::folder_request(&cfg,&token,FolderEndpoint::Context,None,None,None);
    let (scope,online)=match live {
        Ok((200,b))=>{
            let s:Scope=serde_json::from_slice(&b).map_err(|_|"设备授权响应无效")?;
            if !s.valid(){return Err("设备授权范围无效".into())}
            if cached.as_ref()!=Some(&s){
                *g=Inner::default();
                queue::remember_owner(&state.local_data_dir,&key,&token,&s.pack())?;
            }
            (s,true)
        }
        Err(_)|Ok((500..=599,_))=> (cached.ok_or("公司服务器不可用，尚未建立设备绑定")?,false),
        _=>{
            // 已确认撤权时也清除同一设备凭据的离线授权提示，随后断网不得恢复旧权限。
            queue::remember_owner(&state.local_data_dir,&key,&token,"revoked")?;
            *g=Inner::default();return Err("设备会话或发票夹权限已失效".into())
        }
    };
    if g.active.is_none(){
        let ns=digest(format!("{key}|{}",scope.server_instance_id));
        g.active=Some((active_key,scope.clone(),Queue::open(&state.local_data_dir,&ns,&scope.owner_id)?));
    }
    Ok(Auth{cfg,token,scope,online})
}
fn verify_window(window:&WebviewWindow,cfg:&EffectiveConfig)->Result<(),String>{
    if window.label()!="main" || !crate::config::is_same_origin(window.url().map_err(|_|"无法验证当前来源")?.as_str(),&cfg.origin){
        return Err("不是当前公司服务器主窗口".into())
    }
    Ok(())
}
fn status(g:&Inner,online:bool)->Status{
    let Some((_,_,q))=&g.active else{return Status::empty("unbound")};
    let s=q.state();
    Status{bound:s.root.is_some(),paused:!s.enabled,recursive:s.recursive,pending:s.pending.len(),
        state:if s.root.is_none(){"unbound"}else if !s.enabled{"paused"}else if !online{"offline"}else if !g.last.is_empty(){&g.last}else if !s.baseline_bound{"baseline"}else{"watching"}.into()}
}
fn authorized(app:&AppHandle,window:&WebviewWindow,owner:&str,need_online:bool,g:&mut Inner)->Result<Auth,String>{
    let a=auth(app,g,true)?;
    verify_window(window,&a.cfg)?;
    if !uuid_text(owner)||a.scope.owner_id!=owner{return Err("当前账号与设备会话不一致".into())}
    if need_online && !a.online{return Err("操作需要有效的公司服务器会话".into())}
    Ok(a)
}

#[tauri::command]
pub async fn desktop_invoice_status(app:AppHandle,window:WebviewWindow,owner_id:String)->Result<Status,String>{
    tauri::async_runtime::spawn_blocking(move || {
        let rt=app.state::<Runtime>();let mut g=rt.0.lock().map_err(|_|"发票夹状态不可用")?;
        let a=authorized(&app,&window,&owner_id,false,&mut g)?;Ok(status(&g,a.online))
    }).await.map_err(|_|"读取发票夹状态失败")?
}
#[tauri::command]
pub async fn desktop_invoice_bind(app:AppHandle,window:WebviewWindow,owner_id:String,recursive:bool)->Result<Status,String>{
    tauri::async_runtime::spawn_blocking(move || {
        let rt=app.state::<Runtime>();
        let before={let mut g=rt.0.lock().map_err(|_|"发票夹状态不可用")?;authorized(&app,&window,&owner_id,true,&mut g)?.scope};
        let choice=app.dialog().file().set_title("选择当前电脑的发票目录（文件将送公司服务器查重）").blocking_pick_folder();
        let mut g=rt.0.lock().map_err(|_|"发票夹状态不可用")?;
        let a=authorized(&app,&window,&owner_id,true,&mut g)?;
        if a.scope!=before{return Err("选择期间设备会话已切换".into())}
        if let Some(p)=choice {
            let root=watcher::validate_root(&p.into_path().map_err(|_|"不支持该目录")?)?;
            let app_dir=app.state::<AppState>().local_data_dir.canonicalize().map_err(|_|"无法验证应用数据目录")?;
            if root.starts_with(&app_dir)||app_dir.starts_with(&root){return Err("不可选择应用数据目录或其上级目录".into())}
            let q=&mut g.active.as_mut().ok_or("设备未绑定")?.2;
            if q.state().root.as_ref().is_some_and(|p|p!=&root) && !q.state().baseline_bound
                && !q.state().pending.is_empty() && q.state().pending.iter().all(|x|x.baseline) {
                use tauri_plugin_dialog::MessageDialogButtons;
                let accepted=app.dialog().message("原目录尚未提交首次历史快照。更换目录将放弃这次未提交的初始快照，不会删除任何原文件。")
                    .title("更换初始发票夹").buttons(MessageDialogButtons::OkCancelCustom("更换目录".into(),"保留原目录".into())).blocking_show();
                if !accepted{return Ok(status(&g,true))}
                q.discard_unbound_baseline()?;
            }
            if q.state().binding_device_id.as_deref().is_some_and(|d|d!=a.scope.device_id){
                use tauri_plugin_dialog::MessageDialogButtons;
                let accepted=app.dialog().message("设备登录已更新。是否用当前已验证的同一账号继续提交原发票夹积压的文件？原观察时刻会保留，不会沿用旧的历史基线授权。")
                    .title("重新授权发票夹").buttons(MessageDialogButtons::OkCancelCustom("继续提交".into(),"暂停".into())).blocking_show();
                if !accepted{return Ok(status(&g,true))}
            }
            let prime=if q.state().root.as_ref()!=Some(&root)||q.state().recursive!=recursive || q.state().watch.directory_digest().is_empty() {
                let mut idx=watcher::WatchIndex::default();
                // 当场冻结目录中已存在的观察集合，失败不建立绑定；稍后新复制的文件永远不是首次基线。
                watcher::scan(&root,recursive,!q.state().baseline_bound&&q.state().previous_binding_id.is_none(),&mut idx,|_|Err("watch_retry_inventory".into()))?;
                Some(idx)
            }else{None};
            q.bind(root,recursive)?;
            if let Some(idx)=prime{q.commit_scan(idx,&[],now())?}
            q.bind_device_for_submission(&a.scope.device_id)?;
            g.last.clear();
        }
        Ok(status(&g,true))
    }).await.map_err(|_|"选择发票夹失败")?
}
#[tauri::command]
pub async fn desktop_invoice_pause(app:AppHandle,window:WebviewWindow,owner_id:String,paused:bool)->Result<Status,String>{
    tauri::async_runtime::spawn_blocking(move || {
        let rt=app.state::<Runtime>();let mut g=rt.0.lock().map_err(|_|"发票夹状态不可用")?;
        let a=authorized(&app,&window,&owner_id,!paused,&mut g)?;
        g.active.as_mut().ok_or("设备未绑定")?.2.set_enabled(!paused)?;g.last.clear();Ok(status(&g,a.online))
    }).await.map_err(|_|"设置监听状态失败")?
}
#[tauri::command]
pub async fn desktop_invoice_take_notification(app:AppHandle,window:WebviewWindow,owner_id:String)->Result<Option<String>,String>{
    tauri::async_runtime::spawn_blocking(move || {
        let rt=app.state::<Runtime>();let mut g=rt.0.lock().map_err(|_|"发票夹状态不可用")?;
        let a=authorized(&app,&window,&owner_id,true,&mut g)?;
        Ok(g.click.take().and_then(|(s,r)|(s==a.scope).then_some(r)))
    }).await.map_err(|_|"打开风险提醒失败")?
}
fn api(a:&Auth, endpoint:FolderEndpoint,body:Option<&[u8]>,bind:Option<&str>,boundary:Option<&str>)->Result<Value,&'static str>{
    match session::folder_request(&a.cfg,&a.token,endpoint,body,bind,boundary){
        Ok((200..=299,buf))=>if buf.is_empty(){Ok(Value::Null)}else{serde_json::from_slice(&buf).map_err(|_|"retrying")},
        Ok((401|403,_))=>Err("restricted"),Ok((409,_))=>Err("stale_binding"),_=>Err("retrying")
    }
}
fn safe_extension(s:&str)->bool {matches!(s,"pdf"|"ofd"|"xml"|"jpg"|"jpeg"|"png"|"zip")}
fn send_one(a:&Auth,q:&mut Queue,id:&str)->Result<(),&'static str>{
    let Some(p)=q.next_ready(now()) else {return Ok(())};
    let bytes=q.bytes(&p).map_err(|_|"scan_error")?;
    if !safe_extension(&p.extension)||!uuid_text(&p.instance_id){return Err("scan_error")}
    let manifest=json!({"device_id":a.scope.device_id,"files":[{"instance_id":p.instance_id,"file_sha256":p.file_sha256,
        "directory_digest":p.directory_digest,"path_digest":p.path_digest,"observed_at":stamp(p.observed_at).map_err(|_|"scan_error")?}]});
    let mut boundary=format!("SI{}", &p.file_sha256[..48]);
    while bytes.windows(boundary.len()).any(|w|w==boundary.as_bytes()){boundary.push('x'); if boundary.len()>66{return Err("scan_error")}}
    let mut body=format!("--{boundary}\r\nContent-Disposition: form-data; name=\"manifest\"\r\n\r\n{manifest}\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"input.{}\"\r\nContent-Type: application/octet-stream\r\n\r\n",p.extension).into_bytes();
    body.extend_from_slice(&bytes);drop(bytes);body.extend_from_slice(format!("\r\n--{boundary}--\r\n").as_bytes());
    match api(a,FolderEndpoint::Ingest,Some(&body),Some(id),Some(&boundary)){
        Ok(result) if result["items"].as_array().is_some_and(|v|!v.is_empty())=>q.ack(&p).map_err(|_|"scan_error"),
        Ok(_)=>Err("retrying"),
        Err(e)=>{q.retry(&p,now()).map_err(|_|"scan_error")?;Err(e)}
    }
}
fn poll_notices(app:&AppHandle,a:&Auth,q:&mut Queue,id:&str)->Result<(),&'static str>{
    let r=api(a,FolderEndpoint::Notifications,None,Some(id),None)?;
    let rows=r["items"].as_array().ok_or("retrying")?;
    if rows.len()>100{return Err("retrying")}
    let ids=rows.iter().map(|x|x["id"].as_str().filter(|s|uuid_text(s)).ok_or("retrying")).collect::<Result<Vec<_>,_>>()?;
    if ids.is_empty(){return Ok(())}
    let marker=digest(ids.join("|"));
    if q.state().notify_cursor.as_deref()!=Some(marker.as_str()){
        let route=if ids.len()==1{format!("/invoice/folder?risk={}",ids[0])}else{"/invoice/folder".into()};
        let cb_app=app.clone();let scope=a.scope.clone();
        notify::invoice_toast(move || {
            let app=cb_app.clone();let s=scope.clone();let r=route.clone();
            std::thread::spawn(move || {
                let rt=app.state::<Runtime>();let Ok(mut g)=rt.0.lock() else{return};
                if auth(&app,&mut g,true).is_ok_and(|live|live.online&&live.scope==s){
                    g.click=Some((s,r));drop(g);crate::tray::show_main_window(&app);
                    let _=app.emit_to("main","desktop:invoice-wake",());
                }
            });
        }).map_err(|_|"retrying")?;
        q.set_notify_cursor(Some(marker)).map_err(|_|"scan_error")?;
    }
    let body=serde_json::to_vec(&json!({"ids":ids})).map_err(|_|"retrying")?;
    api(a,FolderEndpoint::Ack,Some(&body),Some(id),None)?;Ok(())
}
fn cycle(app:&AppHandle,a:&Auth,q:&mut Queue)->Result<&'static str,&'static str>{
    let s=q.state();let Some(root)=s.root.clone() else{return Ok("unbound")};
    if !s.enabled{return Ok("paused")}
    if s.watch.directory_digest().is_empty(){return Ok("scan_error")}
    if s.binding_device_id.as_deref()!=Some(a.scope.device_id.as_str()){return Ok("stale_binding")}
    let mut next=s.watch.clone();let rec=s.recursive;
    let baseline=!s.baseline_ready&&s.previous_binding_id.is_none();
    let mut retrying=false;
    if a.online {
        if let Some(id)=s.binding_id.clone(){
            match send_one(a,q,&id){Err("retrying")=>retrying=true,Err(e)=>return Err(e),Ok(())=>{}}
            match poll_notices(app,a,q,&id){Err("retrying")=>retrying=true,Err(e)=>return Err(e),Ok(())=>{}}
        }
    }
    let mut items=Vec::new();let mut used=0usize;let mut capacity_blocked=false;
    let (entries,room)=q.remaining_capacity();
    let outcome=watcher::scan(&root,rec,baseline,&mut next,|i|{
        if items.len()>=entries || used.saturating_add(i.data.len())>room {capacity_blocked=true;return Err("queue_full".into())}
        used+=i.data.len();items.push(i);Ok(())
    }).map_err(|_|"scan_error")?;
    q.commit_scan(next,&items,now()).map_err(|_|"queue_full")?;
    if !q.state().baseline_ready && outcome.baseline_complete && outcome.oversized==0 && outcome.skipped==0 {
        q.finish_baseline_scan().map_err(|_|"scan_error")?;
    }
    if a.online && q.state().baseline_ready && !q.state().baseline_bound {
        let entries:Vec<_>=q.state().pending.iter().filter(|p|p.baseline).map(|p|json!({"instance_id":p.instance_id,
            "file_sha256":p.file_sha256,"directory_digest":p.directory_digest,"path_digest":p.path_digest})).collect();
        let body=serde_json::to_vec(&json!({"root_digest":q.state().watch.directory_digest(),"entries":entries,
            "previous_binding_id":q.state().previous_binding_id})).map_err(|_|"retrying")?;
        let res=api(a,FolderEndpoint::Bind,Some(&body),None,None)?;
        let id=res["binding_id"].as_str().filter(|s|uuid_text(s)).ok_or("retrying")?;
        q.confirm_baseline(id.into()).map_err(|_|"scan_error")?;
    }
    if !a.online {return Ok("offline")}
    if retrying {return Ok("retrying")}
    if outcome.skipped>0||outcome.oversized>0{return Ok("scan_error")}
    if capacity_blocked{return Ok("queue_full")}
    Ok(if q.state().baseline_bound{"watching"}else{"baseline"})
}
pub fn start(app:AppHandle){
    std::thread::spawn(move || loop{
        std::thread::sleep(Duration::from_secs(5));
        if app.state::<AppState>().explicit_quit.load(std::sync::atomic::Ordering::Acquire){break}
        let rt=app.state::<Runtime>();let Ok(mut g)=rt.0.lock() else{break};
        let Ok(a)=auth(&app,&mut g,false) else{continue};
        let Some((_,_,q))=g.active.as_mut() else{continue};
        g.last=cycle(&app,&a,q).unwrap_or_else(|e|e).into();
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn click_scope_accepts_only_three_original_ids_and_no_untrusted_route() {
        let id="00112233-4455-6677-8899-aabbccddeeff";
        let payload=format!("{id}:{id}:{id}");
        assert_eq!(Scope::unpack(&payload).unwrap().pack(),payload);
        assert!(Scope::unpack(&format!("{payload}:/invoice")).is_none());
        assert!(!uuid_text("../invoice/risks"));
    }
}
