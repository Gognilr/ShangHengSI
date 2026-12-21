//! 桌面端只维护当前设备的观察和待送检队列。所有财务匹配、授权与核实由公司服务器决定。
use crate::{cred, notify, queue::{self, Queue}, session::{self, FolderEndpoint}, watcher, AppState};
use crate::config::EffectiveConfig;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{sync::{Condvar, Mutex}, time::{Duration, Instant, SystemTime, UNIX_EPOCH}};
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
fn stable_profile(c:&EffectiveConfig)->String{digest(&c.origin)}
fn legacy_profile(c:&EffectiveConfig)->String{digest(format!("{}|{}",c.origin,c.cert_sha256))}
fn legacy_empty_ca_profile(c:&EffectiveConfig)->String{digest(format!("{}|",c.origin))}
fn display_root_path(p:&std::path::Path)->String {
    let raw = p.to_string_lossy();
    raw.strip_prefix(r"\\?\").unwrap_or(&raw).to_owned()
}
fn now()->i64 {SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs() as i64}
fn stamp(t:i64)->Result<String,String>{
    time::OffsetDateTime::from_unix_timestamp(t).ok().and_then(|v|v.format(&time::format_description::well_known::Rfc3339).ok()).ok_or_else(||"观察时间无效".into())
}
#[derive(Clone, Serialize)]
pub struct Status {pub bound:bool,pub paused:bool,pub recursive:bool,pub pending:usize,pub state:String,pub root_path:Option<String>}
impl Status {
    fn empty(state:&str)->Self { Self{bound:false,paused:true,recursive:true,pending:0,state:state.into(),root_path:None} }
}
const RECONCILE: Duration = Duration::from_secs(300);
const FALLBACK: Duration = Duration::from_secs(30);
const TICK: Duration = Duration::from_secs(2);
const DRAIN: Duration = Duration::from_millis(250);

#[derive(Default)]
struct Cadence {
    hint:Option<watcher::ChangeHint>, hint_retry:Option<Instant>, last_scan:Option<Instant>,
    next_scan:Option<Instant>, dirty:bool, retry_after:u64, problem:Option<&'static str>,
    next_notice:Option<Instant>, network_after:Option<Instant>,
}
fn due(at:Option<Instant>,now:Instant)->bool {at.map_or(true,|t|now>=t)}
impl Cadence {
    fn observe(&mut self, root:&std::path::Path, recursive:bool, t:Instant){
        if self.hint.is_none() && due(self.hint_retry,t) {
            self.hint=watcher::ChangeHint::open(root,recursive);
            self.hint_retry=Some(t+FALLBACK);
            if self.hint.is_some(){self.dirty=true}
        }
        if let Some(h)=&self.hint {
            match h.changed(){
                Ok(true)=>self.dirty=true, Ok(false)=>{},
                Err(())=>{self.hint=None;self.hint_retry=Some(t+FALLBACK);self.dirty=true;}
            }
        }
    }
    fn scan_due(&self,t:Instant)->bool {
        due(self.next_scan,t) || (self.dirty && self.last_scan.map_or(true,|v|t>=v+Duration::from_secs(1)))
    }
    fn scanned(&mut self,t:Instant,pending:bool,progress:bool,blocked:bool,hinted:bool){
        self.dirty=false;self.last_scan=Some(t);
        self.retry_after=if blocked {30} else if pending {
            if progress || self.retry_after==0 {1}else{(self.retry_after*2).min(30)}
        } else {0};
        self.next_scan=Some(t+if self.retry_after>0 {Duration::from_secs(self.retry_after)}
                              else if hinted {RECONCILE}else{FALLBACK});
    }
}
#[derive(Default)]
struct Inner {
    active:Option<(String,Scope,Queue)>,last:String,click:Option<(Scope,String)>,
    cadence:Cadence, checked:Option<(Instant,bool)>, queue_failed:bool,
}
#[derive(Default)]
pub struct Runtime(Mutex<Inner>,Condvar);
impl Runtime {
    pub fn clear(&self){if let Ok(mut g)=self.0.lock(){*g=Inner::default();self.1.notify_all();}}
    pub(crate) fn checkpoint_for_update<T>(&self, proceed:impl FnOnce()->Result<T,String>)->Result<T,String>{
        let mut g=self.0.try_lock().map_err(|_|"发票夹仍在观察或送检，请稍后再更新")?;
        if g.queue_failed || g.cadence.problem.is_some() || matches!(g.last.as_str(),"scan_error"|"queue_full") {
            return Err("发票夹队列状态待核实，已暂缓更新".into())
        }
        if let Some((_,_,q))=&mut g.active {q.checkpoint_for_update()?;}
        // 持同一写锁直到启动交接结束；成功交接的调用方先设置退出标志，后台须在锁内复查。
        let out=proceed();drop(g);out
    }
}
struct Auth {cfg:EffectiveConfig, token:String, scope:Scope, online:bool}
fn auth(app:&AppHandle,g:&mut Inner,interactive:bool)->Result<Auth,String>{
    let state=app.state::<AppState>();
    let cfg=state.effective.read().ok().and_then(|x|x.clone()).ok_or("尚未连接公司服务器")?;
    let token=cred::load_device_token(&cfg.origin)?.ok_or_else(||{*g=Inner::default();"请先绑定设备登录".to_owned()})?;
    let key=stable_profile(&cfg);
    let legacy_keys=[legacy_profile(&cfg), legacy_empty_ca_profile(&cfg)];
    let active_key=digest(format!("{key}|{token}"));
    if g.active.as_ref().is_some_and(|(k,_,_)|k!=&active_key){*g=Inner::default();}
    let cached=if let Some((_,s,_))=&g.active { Some(s.clone()) } else {
        let mut found=queue::remembered_owner(&state.local_data_dir,&key,&token).map_err(|e|{g.queue_failed=true;e})?;
        if found.is_none() {
            for lk in &legacy_keys {
                if let Ok(Some(v))=queue::remembered_owner(&state.local_data_dir,lk,&token) {
                    found=Some(v);
                    break;
                }
            }
        }
        found.as_deref().and_then(Scope::unpack)
    };
    // 未启用目录监听的安装不因驻托盘发送网络探活。
    if !interactive && cached.is_none(){return Err("尚未启用发票夹".into())}
    // 短时复用当前设备上下文；每次实际请求仍由服务端验权限。主动界面操作总是在线复核。
    if !interactive {
        if let (Some((at,online)),Some(scope))=(g.checked,cached.as_ref()) {
            if g.active.is_some() && at.elapsed()<FALLBACK {
                return Ok(Auth{cfg,token,scope:scope.clone(),online})
            }
        }
    }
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
        let q=if queue::Queue::has_manifest(&state.local_data_dir,&ns,&scope.owner_id) {
            Queue::open(&state.local_data_dir,&ns,&scope.owner_id)
        } else {
            let legacy_ns=legacy_keys.iter()
                .map(|lk| digest(format!("{lk}|{}",scope.server_instance_id)))
                .find(|cand| queue::Queue::has_manifest(&state.local_data_dir,cand,&scope.owner_id));
            match legacy_ns {
                Some(old_ns)=>Queue::migrate_from(&state.local_data_dir,&old_ns,&ns,&scope.owner_id),
                None=>Queue::open(&state.local_data_dir,&ns,&scope.owner_id),
            }
        }.map_err(|e|{g.queue_failed=true;e})?;
        g.active=Some((active_key,scope.clone(),q));g.queue_failed=false;
    }
    g.checked=Some((Instant::now(),online));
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
        root_path:s.root.as_deref().map(display_root_path),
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
/// 页面只能指定当前账号与页偏移；目录摘要、实例和内容哈希绝不交给 WebView。
#[tauri::command]
pub async fn desktop_invoice_ledger(
    app: AppHandle, window: WebviewWindow, owner_id: String, offset: usize,
) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let rt = app.state::<Runtime>();
        let mut g = rt.0.lock().map_err(|_| "发票夹状态不可用")?;
        let a = authorized(&app, &window, &owner_id, true, &mut g)?;
        let state = g.active.as_ref().ok_or("目录未绑定")?.2.state();
        if state.root.is_none() || !state.baseline_bound
            || state.binding_device_id.as_deref() != Some(a.scope.device_id.as_str())
        {
            return Err("请核对设备与目录绑定".into());
        }
        let id = state.binding_id.as_deref().ok_or("目录绑定尚未完成")?;
        let (page, more) = state.watch.receipt_page(offset);
        let entries: Vec<_> = page.into_iter().map(|(instance, hash)| {
            let stable = hash.filter(|sha| !state.pending.iter().any(|p|
                p.instance_id == instance && p.file_sha256.as_str() == *sha));
            json!({"instance_id": instance, "file_sha256": stable})
        }).collect();
        let body = serde_json::to_vec(&json!({
            "root_digest": state.watch.directory_digest(), "entries": entries
        })).map_err(|_| "目录清单不可用")?;
        let mut result = api(&a, FolderEndpoint::Ledger, Some(&body), Some(id), None)
            .map_err(|_| "未能读取当前目录回执")?;
        if !result["items"].is_array() || !result["coverage"].is_object() {
            return Err("目录回执不完整".into());
        }
        result["more"] = json!(more);
        Ok(result)
    }).await.map_err(|_| "读取目录发票失败")?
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
            let switching_bound=q.state().root.as_ref().is_some_and(|p|p!=&root);
            if switching_bound && !q.state().baseline_bound
                && !q.state().pending.is_empty() && q.state().pending.iter().all(|x|x.baseline) {
                use tauri_plugin_dialog::MessageDialogButtons;
                let accepted=app.dialog().message("原目录尚未提交首次历史快照。更换目录将放弃这次未提交的初始快照，不会删除任何原文件。")
                    .title("更换初始发票夹").buttons(MessageDialogButtons::OkCancelCustom("更换目录".into(),"保留原目录".into())).blocking_show();
                if !accepted{return Ok(status(&g,true))}
                q.discard_unbound_baseline()?;
            } else if switching_bound {
                if !q.state().pending.is_empty() {
                    return Err("原发票夹还有待提交文件，请先恢复连接并完成提交，再更换目录".into());
                }
                use tauri_plugin_dialog::MessageDialogButtons;
                let old_display=q.state().root.as_deref().map(display_root_path).unwrap_or_default();
                let new_display=display_root_path(&root);
                let rec_text=if recursive { "包含多级子文件夹" } else { "仅监听当前目录" };
                let msg=format!(
                    "原目录：{old_display}\n新目录：{new_display}（{rec_text}）\n\n变更说明：\n1. 不会删除原目录中的任何本地文件；\n2. 原目录已收录的发票与风险记录会完整保留（可在「本人历史」查看）；\n3. 确认后将停止监听原目录，改为自动监听新目录。"
                );
                let accepted=app.dialog().message(msg)
                    .title("确认变更收票目录").buttons(MessageDialogButtons::OkCancelCustom("确认变更".into(),"取消".into())).blocking_show();
                if !accepted{return Ok(status(&g,true))}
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
            g.last.clear();g.cadence=Cadence::default();rt.1.notify_all();
        }
        Ok(status(&g,true))
    }).await.map_err(|_|"选择发票夹失败")?
}
#[tauri::command]
pub async fn desktop_invoice_pause(app:AppHandle,window:WebviewWindow,owner_id:String,paused:bool)->Result<Status,String>{
    tauri::async_runtime::spawn_blocking(move || {
        let rt=app.state::<Runtime>();let mut g=rt.0.lock().map_err(|_|"发票夹状态不可用")?;
        let a=authorized(&app,&window,&owner_id,!paused,&mut g)?;
        g.active.as_mut().ok_or("设备未绑定")?.2.set_enabled(!paused)?;g.last.clear();g.cadence=Cadence::default();rt.1.notify_all();Ok(status(&g,a.online))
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
    let end=format!("\r\n--{boundary}--\r\n");
    body.reserve_exact(bytes.len()+end.len());
    body.extend_from_slice(&bytes);drop(bytes);body.extend_from_slice(end.as_bytes());
    match api(a,FolderEndpoint::Ingest,Some(&body),Some(id),Some(&boundary)){
        Ok(result) if result["items"].as_array().is_some_and(|v|!v.is_empty())=>q.ack(&p).map_err(|_|"scan_error"),
        Ok(_)=>{q.retry(&p,now()).map_err(|_|"scan_error")?;Err("retrying")},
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
fn cycle(app:&AppHandle,a:&Auth,q:&mut Queue,c:&mut Cadence)->Result<&'static str,&'static str>{
    let s=q.state();let Some(root)=s.root.clone() else{return Ok("unbound")};
    if !s.enabled{return Ok("paused")}
    if s.watch.directory_digest().is_empty(){return Err("scan_error")}
    if s.binding_device_id.as_deref()!=Some(a.scope.device_id.as_str()){return Err("stale_binding")}
    let t=Instant::now();let net=a.online && due(c.network_after,t);
    if net {
        if let Some(id)=s.binding_id.clone(){
            // 任何时刻仅一个投递占用一份原件内存；每个回执后归还运行时锁，暂停/退出可插入。
            send_one(a,q,&id)?;
            if due(c.next_notice,t) {
                c.next_notice=Some(Instant::now()+FALLBACK);
                poll_notices(app,a,q,&id)?;
            }
        }
    }
    if c.scan_due(Instant::now()) {
        let s=q.state();let mut next=s.watch.clone();
        let baseline=!s.baseline_ready&&s.previous_binding_id.is_none();
        let mut items=Vec::new();let mut used=0usize;let mut blocked=false;
        let (entries,room)=q.remaining_capacity();
        // 只在目录变化、稳定重试、恢复或定期对账时克隆索引/访问目录。
        // 先设失败退避；只有索引和密文一起提交成功才更新检查点。
        c.dirty=false;c.next_scan=Some(Instant::now()+FALLBACK);
        c.problem=Some("scan_error");
        let outcome=watcher::scan(&root,s.recursive,baseline,&mut next,|i|{
            if items.len()>=entries || used.saturating_add(i.data.len())>room {blocked=true;return Err("queue_full".into())}
            used+=i.data.len();items.push(i);Ok(())
        }).map_err(|_|"scan_error")?;
        q.commit_scan(next,&items,now()).map_err(|_|"queue_full")?;
        if !q.state().baseline_ready && outcome.baseline_complete && outcome.oversized==0 && outcome.skipped==0 {
            q.finish_baseline_scan().map_err(|_|"scan_error")?;
        }
        c.problem=if blocked{Some("queue_full")}else if outcome.skipped>0||outcome.oversized>0 {Some("scan_error")}else{None};
        c.scanned(Instant::now(),outcome.pending>0,outcome.emitted>0,blocked,c.hint.is_some());
    }
    if net && q.state().baseline_ready && !q.state().baseline_bound {
        let entries:Vec<_>=q.state().pending.iter().filter(|p|p.baseline).map(|p|json!({"instance_id":p.instance_id,
            "file_sha256":p.file_sha256,"directory_digest":p.directory_digest,"path_digest":p.path_digest})).collect();
        let body=serde_json::to_vec(&json!({"root_digest":q.state().watch.directory_digest(),"entries":entries,
            "previous_binding_id":q.state().previous_binding_id})).map_err(|_|"retrying")?;
        let res=api(a,FolderEndpoint::Bind,Some(&body),None,None)?;
        let id=res["binding_id"].as_str().filter(|s|uuid_text(s)).ok_or("retrying")?;
        q.confirm_baseline(id.into()).map_err(|_|"scan_error")?;
    }
    if let Some(problem)=c.problem{return Ok(problem)}
    if !a.online {return Ok("offline")}
    Ok(if q.state().baseline_bound{"watching"}else{"baseline"})
}
fn work_due(g:&mut Inner,t:Instant)->bool {
    let Some((_,_,q))=&g.active else{return true};
    let s=q.state();let Some(root)=&s.root else{return false};
    if !s.enabled{return false}
    g.cadence.observe(root,s.recursive,t);
    let (check,online)=g.checked.map_or((true,false),|(at,on)|(t>=at+FALLBACK,on));
    check || g.cadence.scan_due(t) || (online && due(g.cadence.network_after,t) &&
        ((s.baseline_ready && !s.baseline_bound) ||
         (s.baseline_bound && (due(g.cadence.next_notice,t) || q.next_ready(now()).is_some()))))
}
fn drive(app:&AppHandle,g:&mut Inner)->Duration {
    if !work_due(g,Instant::now()){
        return if g.active.as_ref().is_some_and(|(_,_,q)|q.state().enabled){TICK}else{FALLBACK}
    }
    let Ok(a)=auth(app,g,false) else{return FALLBACK};
    let Some((_,_,q))=g.active.as_mut() else{return FALLBACK};
    if !q.state().enabled || q.state().root.is_none(){return FALLBACK}
    let res=cycle(app,&a,q,&mut g.cadence);
    let state=res.unwrap_or_else(|e|e);
    if res.is_err(){
        g.cadence.network_after=Some(Instant::now()+if state=="retrying"{Duration::from_secs(5)}else{FALLBACK});
        if matches!(state,"restricted"|"stale_binding"){g.checked=None}
    }else if due(g.cadence.network_after,Instant::now()){g.cadence.network_after=None}
    g.last=state.into();
    if a.online && res.is_ok() && due(g.cadence.network_after,Instant::now()) && q.next_ready(now()).is_some(){DRAIN}else{TICK}
}
pub fn start(app:AppHandle){
    std::thread::spawn(move || loop{
        let rt=app.state::<Runtime>();let Ok(mut g)=rt.0.lock() else{break};
        if app.state::<AppState>().explicit_quit.load(std::sync::atomic::Ordering::Acquire){break}
        let delay=drive(&app,&mut g);
        // 等待期间释放锁；绑定、恢复和注销会主动唤醒，积压只缩短下次送检间隔，不触发扫描。
        if rt.1.wait_timeout(g,delay).is_err(){break}
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn idle_hint_reconciles_every_five_minutes_and_a_burst_drains_between_scans(){
        let t=Instant::now();
        let mut c=Cadence::default();let mut scans=0;
        for second in 0..600 {
            let at=t+Duration::from_secs(second);
            if c.scan_due(at){scans+=1;c.scanned(at,false,false,false,true);}
        }
        assert_eq!(scans,2); // 10 分钟模拟空闲：初始+一次兜底，不是原先 120 轮。
        let burst=t+Duration::from_secs(601);
        c.dirty=true;assert!(c.scan_due(burst));
        c.scanned(burst,true,false,false,true);
        assert!(!c.scan_due(burst+DRAIN)); // 下一份队列送检不顺便补扫目录
        assert!(c.scan_due(burst+Duration::from_secs(1)));
        c.scanned(burst+Duration::from_secs(1),true,false,false,true);
        assert!(!c.scan_due(burst+Duration::from_secs(2)));
        c.scanned(burst,true,false,true,true);
        assert!(!c.scan_due(burst+Duration::from_secs(29)));
        c.scanned(burst,false,false,false,false);
        assert!(c.scan_due(burst+FALLBACK)); // 无内核提示时仍能发现变化
    }

    #[test]
    fn installer_checkpoint_defers_an_active_writer_or_unreadable_queue() {
        let runtime=Runtime::default();
        {let _guard=runtime.0.lock().unwrap();
         assert!(runtime.checkpoint_for_update(||->Result<(),String>{panic!("占用时不得启动")}).is_err());}
        runtime.0.lock().unwrap().queue_failed=true;
        assert!(runtime.checkpoint_for_update(||->Result<(),String>{panic!("队列打开失败不得启动")}).is_err());
        runtime.0.lock().unwrap().queue_failed=false;
        assert_eq!(runtime.checkpoint_for_update(||Ok(9)).unwrap(),9);
    }

    #[test]
    fn click_scope_accepts_only_three_original_ids_and_no_untrusted_route() {
        let id="00112233-4455-6677-8899-aabbccddeeff";
        let payload=format!("{id}:{id}:{id}");
        assert_eq!(Scope::unpack(&payload).unwrap().pack(),payload);
        assert!(Scope::unpack(&format!("{payload}:/invoice")).is_none());
        assert!(!uuid_text("../invoice/risks"));
    }
}
