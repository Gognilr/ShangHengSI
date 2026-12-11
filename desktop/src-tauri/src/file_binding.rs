//! 合同原件只由系统文件选择器产生。远端页面不接收或传入本机路径、令牌及文件内容。
use crate::{config::EffectiveConfig, cred, invoice_folder::uuid_text, queue, session, AppState};
use serde::{de::DeserializeOwned, Deserialize, Serialize};
use sha2::{Digest,Sha256};
use std::{fs::{self, File, OpenOptions}, io::{Read, Seek, SeekFrom}, path::{Path, PathBuf},
          sync::Mutex, time::{SystemTime,UNIX_EPOCH}};
use tauri::{AppHandle, Manager, WebviewWindow};
use tauri_plugin_dialog::{DialogExt,MessageDialogButtons};

#[derive(Default)]
pub struct BindingRuntime(Mutex<()>);
impl BindingRuntime {
    pub(crate) fn while_update_idle<T>(&self,proceed:impl FnOnce()->Result<T,String>)->Result<T,String>{
        let guard=self.0.try_lock().map_err(|_|crate::update_gate::QUEUE)?;
        let out=proceed();drop(guard);out
    }
}
const EXTS:&[&str]=&["docx","doc","wps","rtf","pdf","xlsx","xls","et","jpg","jpeg","png"];
const UNAVAILABLE:&str="unavailable";
pub(crate) fn valid_sha(s:&str)->bool{s.len()==64 && s.bytes().all(|b|b.is_ascii_digit() || (b'a'..=b'f').contains(&b))}
pub(crate) enum Target<'a>{ New{name:&'a str,previous:Option<&'a str>}, Existing(&'a str) }
pub(crate) fn header_name(s:&str)->Result<String,String>{
    if s.is_empty()||s.len()>512 || s.starts_with('.')||s.ends_with(['.',' '])||
        s.chars().any(|c|c.is_control()||matches!(c,'/'|'\\'|':'|'|'|'?'|'*'|'<'|'>'|'"'))||
        !EXTS.contains(&s.rsplit('.').next().unwrap_or("").to_ascii_lowercase().as_str()) {
        return Err("文件名称或格式不支持".into())
    }
    Ok(s.bytes().map(|b|if b.is_ascii_alphanumeric()||b"._-".contains(&b){(b as char).to_string()}
                            else{format!("%{b:02X}")}).collect::<Vec<_>>().concat())
}
#[derive(Deserialize)]
struct Device {owner_id:String, device_id:String, server_instance_id:String}
struct Auth {cfg:EffectiveConfig,token:String,scope:String,dir:PathBuf}
fn scope_id(cfg:&EffectiveConfig,server:&str,owner:&str)->String{
    hex::encode(Sha256::digest(format!("original-v1|{}|{}|{server}|{owner}",cfg.origin,cfg.cert_sha256)))
}
fn auth(app:&AppHandle,win:&WebviewWindow,owner:&str)->Result<Auth,String>{
    let st=app.state::<AppState>();
    let cfg=st.effective.read().ok().and_then(|v|v.clone()).ok_or("公司服务器未配置")?;
    if win.label()!="main" || !crate::config::is_same_origin(win.url().map_err(|_|"无法校验当前页面")?.as_str(),&cfg.origin)
        || !uuid_text(owner){return Err("当前页面或账号不能操作本机原件".into())}
    let token=cred::load_device_token(&cfg.origin)?.ok_or("请先完成设备登录")?;
    let d:Device=serde_json::from_slice(&session::original_context(&cfg,&token)?).map_err(|_|"设备授权响应无效")?;
    if d.owner_id!=owner || !uuid_text(&d.device_id)||!uuid_text(&d.server_instance_id){return Err("账号或服务器实例发生变化".into())}
    let scope=scope_id(&cfg,&d.server_instance_id,owner);
    let dir=st.local_data_dir.join("original-bindings").join(&scope);
    Ok(Auth{cfg,token,scope,dir})
}
fn renew(app:&AppHandle,w:&WebviewWindow,owner:&str,prior:&Auth)->Result<Auth,String>{
    let a=auth(app,w,owner)?;
    if a.scope!=prior.scope||a.token!=prior.token{return Err("设备会话已改变，请重新操作".into())}
    Ok(a)
}
fn record_tag(scope:&str,slot:&str)->String{hex::encode(Sha256::digest(format!("local-original/{scope}/{slot}")))}
fn store<T:Serialize>(a:&Auth,slot:&str,obj:&T)->Result<(),String>{
    fs::create_dir_all(&a.dir).map_err(|_|"无法创建本机绑定目录")?;
    let bytes=serde_json::to_vec(obj).map_err(|_|"无法编码本机记录")?;
    queue::atomic_cipher(&a.dir.join(format!("{slot}.bin")),&queue::seal(&record_tag(&a.scope,slot),&bytes)?)
}
fn load<T:DeserializeOwned>(a:&Auth,slot:&str)->Result<Option<T>,String>{
    let p=a.dir.join(format!("{slot}.bin"));
    match fs::metadata(&p){Err(e) if e.kind()==std::io::ErrorKind::NotFound=>return Ok(None),
        Ok(m) if m.is_file()&&m.len()<=256*1024=>{}, _=>return Err("本机绑定不可读取".into())}
    let bytes=queue::open_sealed(&record_tag(&a.scope,slot),&queue::bounded(&p,256*1024)?)?;
    serde_json::from_slice(&bytes).map(Some).map_err(|_|"本机绑定已损坏".into())
}
#[derive(Serialize,Deserialize)]
struct Record{file_id:String,session_id:String,path:PathBuf,sha256:String,size_bytes:u64,last_verified_at:u64}
#[derive(Serialize,Deserialize,Default)]
struct Preference{local:bool}
#[derive(Serialize)]
pub struct PrefOut{mode:&'static str}
#[derive(Serialize,Default)]
#[serde(rename_all="camelCase")]
pub struct Outcome{status:&'static str,file_id:Option<String>,sha256:Option<String>,name:Option<String>,size_bytes:Option<u64>}
impl Outcome{
    fn state(s:&'static str)->Self{Self{status:s,..Self::default()}}
    fn ready(r:&Record)->Self{Self{status:"ready",file_id:Some(r.file_id.clone()),sha256:Some(r.sha256.clone()),
        name:r.path.file_name().and_then(|v|v.to_str()).map(str::to_owned),size_bytes:Some(r.size_bytes)}}
}
fn checked_path(p:&Path)->bool{
    use std::path::Component;
    if !p.is_absolute() || p.components().any(|c|matches!(c,Component::ParentDir)) {return false}
    #[cfg(windows)]
    {
        use std::path::Prefix;
        if !matches!(p.components().next(),Some(Component::Prefix(x)) if matches!(x.kind(),
                Prefix::Disk(_)|Prefix::VerbatimDisk(_)|Prefix::UNC(..)|Prefix::VerbatimUNC(..))){return false}
        if p.components().any(|c|matches!(c,Component::Normal(n) if n.to_string_lossy().contains(':'))){return false}
    }
    p.file_name().and_then(|n|n.to_str()).is_some_and(|n|header_name(n).is_ok())
}
fn unavailable_or_missing(p:&Path,e:&std::io::Error)->&'static str{
    // 根卷/共享本身不可达不是“文件已删除”；不清除本地绑定。
    if e.kind()==std::io::ErrorKind::NotFound && p.ancestors().last().is_some_and(|r|r.is_dir()){"missing"}else{UNAVAILABLE}
}
fn inspect(p:&Path)->Result<(File,String,u64),&'static str>{
    if !checked_path(p){return Err(UNAVAILABLE)}
    let mut options=OpenOptions::new();options.read(true);
    #[cfg(windows)]{use std::os::windows::fs::OpenOptionsExt;options.share_mode(1);} // 校验至上传/打开期间禁止写和删除
    let mut f=options.open(p).map_err(|e|unavailable_or_missing(p,&e))?;
    let meta=f.metadata().map_err(|_|UNAVAILABLE)?;
    if !meta.is_file() || meta.len()==0 || meta.len()>u32::MAX as u64 {return Err(UNAVAILABLE)}
    let mut h=Sha256::new();let mut total=0u64;let mut buf=[0u8;65536];
    loop{let n=f.read(&mut buf).map_err(|_|UNAVAILABLE)?;if n==0{break}h.update(&buf[..n]);total+=n as u64}
    if total!=meta.len(){return Err("changed")}
    f.seek(SeekFrom::Start(0)).map_err(|_|UNAVAILABLE)?;
    Ok((f,hex::encode(h.finalize()),total))
}
fn pick(app:&AppHandle)->Result<Option<PathBuf>,String>{
    app.dialog().file().set_title("选择原件（文件名及内容将临时发送至公司服务器，不上传本机路径）")
        .add_filter("合同与审核材料",EXTS).blocking_pick_file().map(|f|f.into_path().map_err(|_|"无法读取所选文件".into())).transpose()
}
#[cfg(windows)]
fn held_path(file:&File,_original:&Path)->Result<PathBuf,String>{
    use std::{ffi::OsString, os::windows::{ffi::OsStringExt,io::AsRawHandle}};
    #[link(name="kernel32")] extern "system" {fn GetFinalPathNameByHandleW(h:*mut std::ffi::c_void,out:*mut u16,len:u32,flags:u32)->u32;}
    let mut buf=vec![0u16;512];
    loop {
        let size=unsafe{GetFinalPathNameByHandleW(file.as_raw_handle(),buf.as_mut_ptr(),buf.len() as u32,0)} as usize;
        if size==0||size>32768{return Err("无法确认本机原件所在位置".into())}
        if size<buf.len(){let p=PathBuf::from(OsString::from_wide(&buf[..size]));return if checked_path(&p){Ok(p)}else{Err("拒绝打开非文档目标".into())}}
        buf.resize(size+1,0);
    }
}
#[cfg(not(windows))]
fn held_path(_:&File,p:&Path)->Result<PathBuf,String>{fs::canonicalize(p).map_err(|_|"文件不可用".into())}

#[cfg(windows)]
fn open_local(p:&Path)->Result<(),String>{
    use std::os::windows::ffi::OsStrExt;
    use windows::core::{w,PCWSTR};
    use windows::Win32::{UI::Shell::ShellExecuteW, UI::WindowsAndMessaging::SW_SHOWNORMAL};
    let wpath:Vec<_>=p.as_os_str().encode_wide().chain(Some(0)).collect();
    let result=unsafe{ShellExecuteW(None,w!("open"),PCWSTR(wpath.as_ptr()),PCWSTR::null(),PCWSTR::null(),SW_SHOWNORMAL)};
    if (result.0 as isize)<=32{return Err("未能打开已校验的本机文件或目录".into())}
    Ok(())
}
#[cfg(not(windows))]
fn open_local(_:&Path)->Result<(),String>{Err("仅正式 Windows 客户端支持".into())}
fn clock()->u64{SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs()}
#[derive(Deserialize)] struct Ack{file_id:String,sha256:String,size_bytes:u64,storage_mode:String}
fn upload(a:&Auth,session:&str,sha:&str,target:Target<'_>,file:&mut File,size:u64)->Result<Option<Ack>,String>{
    let fid=if let Target::Existing(id)=&target{Some((*id).to_owned())}else{None};
    let (status,buf)=session::original_stream(&a.cfg,&a.token,session,sha,target,file,u32::try_from(size).map_err(|_|"文件过大")?)?;
    if status==409 {
        let err:serde_json::Value=serde_json::from_slice(&buf).unwrap_or_default();
        if err["code"]=="FILE_SHA256_MISMATCH"||err["error"]["code"]=="FILE_SHA256_MISMATCH"{return Ok(None)}
    }
    if !(200..300).contains(&status){return Err(format!("公司服务器未确认原件（HTTP {status}）"))}
    let ack:Ack=serde_json::from_slice(&buf).map_err(|_|"公司服务器原件回执无效")?;
    if ack.storage_mode!="local"||!uuid_text(&ack.file_id)||fid.as_ref().is_some_and(|id|id!=&ack.file_id)||ack.sha256!=sha||ack.size_bytes!=size{
        return Err("公司服务器未确认匹配的临时原件".into())
    }
    Ok(Some(ack))
}
#[tauri::command]
pub async fn desktop_binding_preference(app:AppHandle,window:WebviewWindow,owner_id:String,mode:Option<String>)->Result<PrefOut,String>{
    tauri::async_runtime::spawn_blocking(move||{
        let rt=app.state::<BindingRuntime>();let _guard=rt.0.lock().map_err(|_|"本机绑定不可用")?;
        let a=auth(&app,&window,&owner_id)?;
        let mut pref:Preference=load(&a,"preference")?.unwrap_or_default();
        if let Some(mode)=mode {
            match mode.as_str(){
                "server"=>pref.local=false,
                "local"=>pref.local=true,
                _=>return Err("不支持的保留方式".into())
            }
            renew(&app,&window,&owner_id,&a)?;store(&a,"preference",&pref)?;
        }
        Ok(PrefOut{mode:if pref.local{"local"}else{"server"}})
    }).await.map_err(|_|"本机偏好操作失败")?
}
#[tauri::command]
pub async fn desktop_binding_upload(app:AppHandle,window:WebviewWindow,owner_id:String,conversation_id:String,prev_file_id:Option<String>)->Result<Outcome,String>{
    tauri::async_runtime::spawn_blocking(move||{
        if !uuid_text(&conversation_id)||prev_file_id.as_deref().is_some_and(|s|!uuid_text(s)){return Err("会话标识无效".into())}
        let rt=app.state::<BindingRuntime>();let _guard=rt.0.lock().map_err(|_|"本机绑定不可用")?;
        let a=auth(&app,&window,&owner_id)?;
        // 偏好只决定新任务默认项，不是当前任务的授权。历史本地任务既可改稿，也可补材料。
        // 默认已改回服务器时先就本次本地保留取得同意；不改偏好，不退回永久上传。
        if prev_file_id.is_none()&&!load::<Preference>(&a,"preference")?.is_some_and(|p|p.local){
            let ok=app.dialog().message("本次补充的原件由当前电脑保管，公司服务器仅临时加密处理。以后新建任务仍默认由服务器保留。")
                .title("本次按本地保留添加材料")
                .buttons(MessageDialogButtons::OkCancelCustom("选择本机文件".into(),"取消".into())).blocking_show();
            if !ok{return Ok(Outcome::state("cancelled"))}
        }
        let Some(path)=pick(&app)? else{return Ok(Outcome::state("cancelled"))};
        let (mut f,sha,size)=match inspect(&path){Ok(data)=>data,Err(s)=>return Ok(Outcome::state(s))};
        let a=renew(&app,&window,&owner_id,&a)?;
        let name=path.file_name().and_then(|n|n.to_str()).ok_or("文件名不支持")?;
        let Some(ack)=upload(&a,&conversation_id,&sha,Target::New{name,previous:prev_file_id.as_deref()},&mut f,size)? else{return Ok(Outcome::state("changed"))};
        let r=Record{file_id:ack.file_id,session_id:conversation_id,path,sha256:sha,size_bytes:size,last_verified_at:clock()};
        store(&a,&r.file_id,&r).map_err(|_|"公司服务器已接收临时原件，但本机未能保存绑定，请在已有记录中重新关联")?;
        Ok(Outcome::ready(&r))
    }).await.map_err(|_|"本机原件操作失败")?
}
#[tauri::command]
pub async fn desktop_binding_action(app:AppHandle,window:WebviewWindow,owner_id:String,conversation_id:String,file_id:String,expected_sha256:String,action:String)->Result<Outcome,String>{
    tauri::async_runtime::spawn_blocking(move||{
        if !uuid_text(&conversation_id)||!uuid_text(&file_id)||!valid_sha(&expected_sha256){return Err("原件参数无效".into())}
        // 仅点击“保存到原件同目录”时调用。独立于保留策略：只在本机验证文件，
        // 不向服务器重传，不把仅用于选目录的绑定升级为可打开/恢复的原件绑定。
        if action=="save-location" {
            let rt=app.state::<BindingRuntime>();let _guard=rt.0.lock().map_err(|_|"本机绑定不可用")?;
            let a=auth(&app,&window,&owner_id)?;
            let slot=format!("save-{file_id}");
            if let Some(record)=load::<Record>(&a,&slot)? {
                if verified_path(&record,&conversation_id,&file_id,&expected_sha256).is_ok() {
                    return Ok(Outcome::state("ready"));
                }
            }
            let picked=app.dialog().file().set_title("选择送审原件以核对保存目录（仅在本机核对，不上传文件）")
                .add_filter("审核原件",EXTS).blocking_pick_file();
            let Some(chosen)=picked else{return Ok(Outcome::state("cancelled"))};
            let path=chosen.into_path().map_err(|_|"无法读取所选文件")?;
            let (f,sha,size)=match inspect(&path){Ok(v)=>v,Err(st)=>return Ok(Outcome::state(st))};
            if sha!=expected_sha256{return Ok(Outcome::state("changed"))}
            let path=held_path(&f,&path)?;
            let a=renew(&app,&window,&owner_id,&a)?;
            let r=Record{file_id,session_id:conversation_id,path,sha256:sha,size_bytes:size,last_verified_at:clock()};
            store(&a,&slot,&r)?;
            return Ok(Outcome::state("ready"));
        }
        if !["status","restore","rebind","open","folder"].contains(&action.as_str()){return Err("不支持的原件操作".into())}
        let rt=app.state::<BindingRuntime>();let _guard=rt.0.lock().map_err(|_|"本机绑定不可用")?;
        let a=auth(&app,&window,&owner_id)?;
        let saved=load::<Record>(&a,&file_id)?;
        if let Some(r)=&saved { if r.file_id!=file_id||r.session_id!=conversation_id||r.sha256!=expected_sha256{return Ok(Outcome::state("changed"))} }
        let path=if action=="rebind"{let Some(p)=pick(&app)?else{return Ok(Outcome::state("cancelled"))};p}
                 else if let Some(r)=saved{r.path}else{return Ok(Outcome::state("unbound"))};
        let (mut f,sha,size)=match inspect(&path){Ok(data)=>data,Err(s)=>return Ok(Outcome::state(s))};
        if sha!=expected_sha256{return Ok(Outcome::state("changed"))}
        let a=renew(&app,&window,&owner_id,&a)?;
        if action=="rebind"||action=="restore" {
            if upload(&a,&conversation_id,&sha,Target::Existing(&file_id),&mut f,size)?.is_none(){return Ok(Outcome::state("changed"))}
        }else if action=="open"||action=="folder"{
            // 从仍持有的只读文件句柄取得真实路径，绝不将网页传入的路径、壳参数或快捷方式交给系统。
            let physical=held_path(&f,&path)?;
            open_local(if action=="folder"{physical.parent().ok_or("目录不可用")?}else{&physical})?;
        }
        let r=Record{file_id,session_id:conversation_id,path,sha256:sha,size_bytes:size,last_verified_at:clock()};
        store(&a,&r.file_id,&r)?;Ok(Outcome::ready(&r))
    }).await.map_err(|_|"本机原件操作失败")?
}

fn verified_path(record:&Record, conversation:&str, file_id:&str, expected_sha256:&str)->Result<(File,PathBuf),String>{
    let missing="无法确认原件目录";
    if record.file_id!=file_id || record.session_id!=conversation || record.sha256!=expected_sha256 {return Err(missing.into())}
    let (file,sha,_)=inspect(&record.path).map_err(|_|missing)?;
    if sha!=expected_sha256{return Err(missing.into())}
    let path=held_path(&file,&record.path).map_err(|_|missing)?;
    Ok((file,path))
}

/// 用受保护的原件绑定确定目录；读取时重新核对原件指纹。
pub(crate) fn with_verified_original_directory<T>(
    app: &AppHandle, window: &WebviewWindow, owner: &str, conversation: &str,
    file_id: &str, expected_sha256: &str, operation: impl FnOnce(&Path) -> Result<T, String>,
) -> Result<T, String> {
    let missing = "无法确认原件目录";
    if !uuid_text(conversation) || !uuid_text(file_id) || !valid_sha(expected_sha256) {
        return Err(missing.into());
    }
    let runtime = app.state::<BindingRuntime>();
    let _guard = runtime.0.lock().map_err(|_| missing)?;
    let a = auth(app, window, owner).map_err(|_| missing)?;
    // save-only 记录只用于输出新稿；原件恢复、打开、保留模式都不读取它。
    let record = match load::<Record>(&a,file_id).map_err(|_|missing)? {
        Some(record) => record,
        None => load::<Record>(&a,&format!("save-{file_id}")).map_err(|_|missing)?.ok_or(missing)?,
    };
    let (_source,path)=verified_path(&record,conversation,file_id,expected_sha256)?;
    operation(path.parent().ok_or(missing)?)
}

#[cfg(test)]
mod tests{
    use super::*;
    #[test]
    fn attachment_name_has_no_path_or_header_escape(){
        assert_eq!(header_name("合同 1.pdf").unwrap(),"%E5%90%88%E5%90%8C%201.pdf");
        for s in ["a.lnk","x.pdf/../y.pdf","x.pdf:alt.pdf","x\r\ny.pdf","https://example.test/a.docx"]{assert!(header_name(s).is_err())}
    }
    #[cfg(windows)]
    #[test]
    fn synthetic_move_edit_lock_and_owner_scoping_preserve_historical_binding(){
        let dir=std::env::temp_dir().join(format!("shsi-binding-test-{}-{}",std::process::id(),clock()));
        fs::create_dir_all(&dir).unwrap();
        struct Cleanup(PathBuf);impl Drop for Cleanup{fn drop(&mut self){let _=fs::remove_dir_all(&self.0);}}
        let _clean=Cleanup(dir.clone());
        let selected=dir.join("synthetic.pdf");
        fs::write(&selected,b"%PDF-synthetic-not-a-live-file").unwrap();
        let (held,expected,length)=inspect(&selected).unwrap();
        assert!(OpenOptions::new().write(true).open(&selected).is_err());
        assert!(fs::rename(&selected,dir.join("moved.pdf")).is_err());drop(held);
        let moved=dir.join("moved.pdf");fs::rename(&selected,&moved).unwrap();
        assert_eq!(inspect(&selected).unwrap_err(),"missing");
        assert_eq!(inspect(&moved).unwrap().1,expected);
        let dummy=EffectiveConfig{origin:"https://example.invalid".into(),server_url:"https://example.invalid".into(),
            host:"example.invalid".into(),port:443,ca_pem:String::new(),cert_sha256:"mock-ca".into(),is_default:false};
        assert_ne!(scope_id(&dummy,"mock-instance","user-A"),scope_id(&dummy,"other-instance","user-A"));
        let mut a=Auth{scope:scope_id(&dummy,"mock-instance","user-A"),cfg:dummy,token:"synthetic".into(),dir:dir.join("vault")};
        let r=Record{file_id:"synthetic".into(),session_id:"unit".into(),path:moved.clone(),sha256:expected.clone(),size_bytes:length,last_verified_at:clock()};
        store(&a,"fixture",&r).unwrap();
        // 保存目录关联单独加密；同一账号下其他任务或文件不能借用，重复保存不覆盖目标。
        store(&a,"save-synthetic",&r).unwrap();
        assert!(load::<Record>(&a,"synthetic").unwrap().is_none());
        assert!(verified_path(&r,"other","synthetic",&expected).is_err());
        assert!(verified_path(&r,"unit","other",&expected).is_err());
        let (source,physical)=verified_path(&r,"unit","synthetic",&expected).unwrap();
        let parent=physical.parent().unwrap();
        let first=crate::download::save_new_beside(parent,"draft.docx",b"draft-a").unwrap();
        let second=crate::download::save_new_beside(parent,"draft.docx",b"draft-b").unwrap();
        assert_ne!(first.file_name,second.file_name);
        assert_eq!(fs::read(parent.join(first.file_name.unwrap())).unwrap(),b"draft-a");
        assert_eq!(fs::read(parent.join(second.file_name.unwrap())).unwrap(),b"draft-b");
        drop(source);
        let disk=fs::read(a.dir.join("fixture.bin")).unwrap();
        assert!(!disk.windows(b"moved.pdf".len()).any(|w|w==b"moved.pdf"));
        assert_eq!(load::<Record>(&a,"fixture").unwrap().unwrap().sha256,expected);
        a.scope=scope_id(&a.cfg,"mock-instance","user-B");assert!(load::<Record>(&a,"fixture").is_err());
        fs::write(&moved,b"%PDF-different-revision").unwrap();assert!(verified_path(&r,"unit","synthetic",&expected).is_err());assert_ne!(inspect(&moved).unwrap().1,expected);
        assert_eq!(unavailable_or_missing(&moved,&std::io::Error::from_raw_os_error(21)),UNAVAILABLE);
    }
}
