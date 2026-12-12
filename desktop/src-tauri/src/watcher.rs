//! 固定目录的 Win32 通知只表示「可能有变动」。来源身份与重投始终以有界安全补扫为准。
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::ffi::OsStr;
use std::fs::{self, File};
use std::io::Read;
use std::path::{Component, Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

const STABLE_MS: u64 = 650;
const FILE_LIMIT: u64 = 20 * 1024 * 1024;
// 256 MiB 是加密磁盘队列上限，观察批次的原件总量至多与一份最大单票相等。
const BATCH_LIMIT: u64 = FILE_LIMIT;
const ENTRY_LIMIT: usize = 50_000;
const UNSAFE: &str = "watch_path_unsafe";
const BUSY: &str = "watch_path_unavailable";

#[derive(Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct WatchIndex {
    scope: String,
    seq: u64,
    files: BTreeMap<String, Seen>,
    uncertain_seed: BTreeSet<String>,
}

impl WatchIndex {
    /// 首次成功枚举后才有值；包含根目录的物理身份，与发给服务端的文件观测完全一致。
    pub fn directory_digest(&self) -> &str { &self.scope }

    /// 仅返回原生端送服务器的有界摘要。文件写入中、读取受阻时不沿用旧回执。
    pub fn receipt_page(&self, offset: usize) -> (Vec<(&str, Option<&str>)>, bool) {
        let entries = self.files.values().skip(offset).take(20).map(|seen| {
            let hash = seen.published.as_ref()
                .filter(|(stamp, path, _)| !seen.blocked && stamp == &seen.stamp && path == &seen.path)
                .map(|(_, _, sha)| sha.as_str());
            (seen.instance.as_str(), hash)
        }).collect();
        (entries, self.files.len() > offset.saturating_add(20))
    }
}

#[derive(Clone, PartialEq, Eq, Serialize, Deserialize)]
struct Seen {
    instance: String,
    path: String,
    stamp: Stamp,
    since: u64,
    baseline: bool,
    #[serde(default)]
    blocked: bool,
    published: Option<(Stamp, String, String)>, // stamp, path digest, SHA-256
}

#[derive(Clone, PartialEq, Eq, Serialize, Deserialize)]
struct Stamp { len: u64, mtime: u64, #[serde(default)] change: i64 }

pub struct WatchItem {
    pub instance_id: String,
    pub directory_digest: String,
    pub path_digest: String,
    pub extension: String,
    pub file_sha256: String,
    pub baseline: bool,
    pub data: Vec<u8>,
}

#[derive(Default)]
pub struct ScanOutcome {
    pub emitted: usize,
    pub pending: usize,
    pub oversized: usize,
    pub skipped: usize,
    pub baseline_complete: bool,
}

fn now_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis() as u64
}

fn stamp(file: &File) -> Result<Stamp, String> {
    let md = file.metadata().map_err(|_| BUSY)?;
    if !md.is_file() { return Err(UNSAFE.into()); }
    let ts = md.modified().map_err(|_| BUSY)?.duration_since(UNIX_EPOCH).map_err(|_| BUSY)?;
    Ok(Stamp { len: md.len(), mtime: ts.as_nanos().min(u64::MAX as u128) as u64, change: disk::change(file) })
}

fn digest(b: &[u8]) -> String { hex::encode(Sha256::digest(b)) }

fn path_digest(p: &Path) -> String {
    #[cfg(windows)]
    {
        use std::os::windows::ffi::OsStrExt;
        let mut hash = Sha256::new();
        for unit in p.as_os_str().encode_wide() { hash.update(unit.to_le_bytes()); }
        hex::encode(hash.finalize())
    }
    #[cfg(unix)]
    {
        use std::os::unix::ffi::OsStrExt;
        digest(p.as_os_str().as_bytes())
    }
}

#[cfg(windows)]
mod disk {
    use super::*;
    use std::fs::OpenOptions;
    use std::os::windows::{ffi::{OsStrExt, OsStringExt}, fs::{MetadataExt, OpenOptionsExt}, io::AsRawHandle};
    use std::{ffi::{c_void, OsString}, path::Prefix};

    // Win32 的 BY_HANDLE_FILE_INFORMATION，由已打开的对象取身份，不另按路径查询。
    #[repr(C)]
    #[derive(Default)]
    struct Info {
        attrs: u32, created: [u32;2], accessed: [u32;2], written: [u32;2],
        vol: u32, size_hi: u32, size_lo: u32, links: u32, index_hi: u32, index_lo: u32,
    }
    #[repr(C)]
    #[derive(Default)]
    struct BasicInfo { created:i64, accessed:i64, written:i64, changed:i64, attributes:u32 }

    #[link(name="kernel32")]
    extern "system" {
        fn GetDriveTypeW(path: *const u16) -> u32;
        fn GetFileInformationByHandle(handle: *mut c_void, out: *mut Info) -> i32;
        fn GetFileInformationByHandleEx(handle:*mut c_void, kind:i32, data:*mut c_void, size:u32)->i32;
        fn GetFinalPathNameByHandleW(handle: *mut c_void, buf: *mut u16, len: u32, flags: u32) -> u32;
    }
    pub fn change(f:&File)->i64 {
        let mut info=BasicInfo::default();
        let ok=unsafe { GetFileInformationByHandleEx(f.as_raw_handle(),0,
            (&mut info as *mut BasicInfo).cast(), std::mem::size_of::<BasicInfo>() as u32) };
        if ok==0 {0} else {info.changed}
    }
    pub fn fixed(p: &Path) -> Result<(), String> {
        // UNC、设备路径、无盘符与映射网络盘全部拒绝；只接受盘符的本地固定卷。
        let drive = match p.components().next() {
            Some(Component::Prefix(c)) => match c.kind() {
                Prefix::Disk(d) | Prefix::VerbatimDisk(d) => d,
                _ => return Err(UNSAFE.into()),
            },
            _ => return Err(UNSAFE.into()),
        };
        if !p.has_root() || !drive.is_ascii_alphabetic() { return Err(UNSAFE.into()); }
        if p.components().any(|c| match c { Component::Normal(n) => n.encode_wide().any(|u|u == 58), _=>false }) {
            return Err(UNSAFE.into()); // 拒绝 NTFS 替代数据流
        }
        let root = [drive as u16, 58, 92, 0];
        if unsafe { GetDriveTypeW(root.as_ptr()) } != 3 { return Err(UNSAFE.into()); }
        Ok(())
    }
    pub fn open(p: &Path, dir: bool, read: bool) -> Result<File, String> {
        let mut o = OpenOptions::new();
        // 读取发票时只共享读：已有写句柄则重试，在本次读取结束前不许替换/继续写。
        // 枚举目录持有不共享删除的目录句柄，阻止检查后用 junction 换目录。
        o.access_mode(if read { 0x8000_0000 } else { 0x80 })
            .share_mode(if read || dir { 1 } else { 7 })
            .custom_flags(0x0020_0000 | if dir { 0x0200_0000 } else { 0 });
        let f = o.open(p).map_err(|_| BUSY)?;
        let m = f.metadata().map_err(|_| BUSY)?;
        // reparse/offline/recall-on-open / recall-on-data-access（不触发云占位文件水合）。
        if m.file_attributes() & (0x400 | 0x1000 | 0x40000 | 0x400000) != 0
            || (dir && !m.is_dir()) || (!dir && !m.is_file()) {
            return Err(UNSAFE.into());
        }
        Ok(f)
    }
    pub fn id(f: &File, dir: bool) -> Result<String,String> {
        let mut i = Info::default();
        if unsafe { GetFileInformationByHandle(f.as_raw_handle(), &mut i) } == 0 { return Err(BUSY.into()); }
        if (!dir && i.links != 1) || (i.index_hi == 0 && i.index_lo == 0) { return Err(UNSAFE.into()); }
        Ok(format!("{:08x}{:08x}{:08x}{:08x}{:08x}", i.vol,i.index_hi,i.index_lo,i.created[1],i.created[0]))
    }
    pub fn final_path(f: &File, _: &Path) -> Result<PathBuf,String> {
        let mut v = vec![0u16; 512];
        loop {
            let n = unsafe { GetFinalPathNameByHandleW(f.as_raw_handle(), v.as_mut_ptr(), v.len() as u32, 0) } as usize;
            if n == 0 || n > 32_768 { return Err(BUSY.into()); }
            if n < v.len() { return Ok(PathBuf::from(OsString::from_wide(&v[..n]))); }
            v.resize(n+1, 0);
        }
    }
    pub fn reject_cloud(p: &Path) -> bool {
        // 固定盘上的已知同步根同样不绑定；隐藏文件/名称只作为补充，不代替句柄校验。
        fn fold(p: &Path) -> String {
            p.to_string_lossy().trim_start_matches(r"\\?\").trim_end_matches('\\').replace('/', "\\").to_lowercase()
        }
        let here=fold(p);
        ["OneDrive","OneDriveCommercial","OneDriveConsumer"].iter().filter_map(std::env::var_os)
            .map(PathBuf::from).filter(|p|p.is_absolute()).map(|p|fold(&p))
            .any(|d| !d.is_empty() && (here==d || here.strip_prefix(&d).is_some_and(|rest|rest.starts_with('\\'))))
    }
}

// 非 Windows 正式构建不宣称可识别固定盘；Unix 测试替身只用于虚构临时目录。
#[cfg(unix)]
mod disk {
    use super::*;
    use std::os::unix::fs::MetadataExt;
    pub fn change(f:&File)->i64 {
        f.metadata().map(|m|m.ctime().saturating_mul(1_000_000_000).saturating_add(m.ctime_nsec())).unwrap_or(0)
    }
    pub fn fixed(_: &Path) -> Result<(),String> {
        if cfg!(test) { Ok(()) } else { Err(UNSAFE.into()) }
    }
    pub fn open(p: &Path, dir: bool, _: bool) -> Result<File,String> {
        let m = fs::symlink_metadata(p).map_err(|_| BUSY)?;
        if m.file_type().is_symlink() || (dir && !m.is_dir()) || (!dir && (!m.is_file() || m.nlink()!=1)) { return Err(UNSAFE.into()); }
        File::open(p).map_err(|_| BUSY.into())
    }
    pub fn id(f: &File, _: bool) -> Result<String,String> {
        let m=f.metadata().map_err(|_| BUSY)?;
        Ok(format!("{}:{}:{:?}",m.dev(),m.ino(),m.created().ok()))
    }
    pub fn final_path(_: &File, p: &Path) -> Result<PathBuf,String> { fs::canonicalize(p).map_err(|_| BUSY.into()) }
    pub fn reject_cloud(_: &Path)->bool { false }
}

fn anchors(path: &Path) -> Result<Vec<File>,String> {
    if !path.is_absolute() || path.components().any(|c| matches!(c,Component::ParentDir)) { return Err(UNSAFE.into()); }
    disk::fixed(path)?;
    let mut chain:Vec<_>=path.ancestors().filter(|p|p.has_root()).collect();
    chain.reverse();
    chain.into_iter().map(|p|disk::open(p,true,false)).collect()
}

pub fn validate_root(path: &Path) -> Result<PathBuf,String> {
    let guards=anchors(path)?;
    let root=disk::final_path(guards.last().ok_or(UNSAFE)?,path)?;
    disk::fixed(&root)?;
    if root.parent().is_none() || disk::reject_cloud(&root) { return Err(UNSAFE.into()); }
    Ok(root)
}

/// 不接收/缓存任何文件名，只监听用户已选根；丢失通知时仍按期对账。
#[cfg(windows)]
mod directory_hint {
    use super::*;
    use std::{ffi::c_void, os::windows::ffi::OsStrExt};
    #[link(name="kernel32")]
    extern "system" {
        fn FindFirstChangeNotificationW(p:*const u16,subtree:i32,filter:u32)->*mut c_void;
        fn FindNextChangeNotification(h:*mut c_void)->i32;
        fn FindCloseChangeNotification(h:*mut c_void)->i32;
        fn WaitForSingleObject(h:*mut c_void,timeout:u32)->u32;
    }
    pub struct ChangeHint(usize);
    impl ChangeHint {
        pub fn open(path:&Path,recursive:bool)->Option<Self>{
            // 固定祖先，确认实际句柄的路径和固定本地盘，才在同一目录上注册提示。
            let guards=anchors(path).ok()?;
            let actual=disk::final_path(guards.last()?,path).ok()?;
            if actual.as_path()!=path || actual.parent().is_none() || disk::reject_cloud(&actual) {return None}
            let p:Vec<u16>=actual.as_os_str().encode_wide().chain(Some(0)).collect();
            // FILE_NAME、DIR_NAME、ATTRIBUTES、SIZE、LAST_WRITE；不因自己的读取/访问时间触发。
            let h=unsafe {FindFirstChangeNotificationW(p.as_ptr(),if recursive {1} else {0},1|2|4|8|16)};
            if h.is_null() || h as isize == -1 {None} else {Some(Self(h as usize))}
        }
        pub fn changed(&self)->Result<bool,()>{
            let h=self.0 as *mut c_void;
            match unsafe{WaitForSingleObject(h,0)} {
                258=>Ok(false), // WAIT_TIMEOUT；不在持运行时锁时等待异步 I/O
                0 if unsafe{FindNextChangeNotification(h)}!=0=>Ok(true),
                _=>Err(()),
            }
        }
    }
    impl Drop for ChangeHint {
        fn drop(&mut self){unsafe{FindCloseChangeNotification(self.0 as *mut c_void);}}
    }
}
#[cfg(not(windows))]
mod directory_hint {
    use super::*;
    pub struct ChangeHint;
    impl ChangeHint {
        pub fn open(_:&Path,_:bool)->Option<Self>{None}
        pub fn changed(&self)->Result<bool,()>{Err(())}
    }
}
pub use directory_hint::ChangeHint;

fn ext(p: &Path) -> Option<String> {
    let x=p.extension().and_then(OsStr::to_str)?.to_ascii_lowercase();
    // ZIP 仅作不透明入站，由服务端统一校验并展开，桌面绝不解析票据。
    matches!(x.as_str(),"pdf"|"ofd"|"xml"|"jpg"|"jpeg"|"png"|"zip").then_some(x)
}

struct Candidate { file_id:String, path:PathBuf, path_hash:String, ext:String, stamp:Stamp }
#[derive(Default)]
struct Inventory { items:Vec<Candidate>, blocked:BTreeSet<String>, skipped:usize, visits:usize }

fn walk(root:&Path,dir:&Path,rec:bool,level:usize,inv:&mut Inventory) -> Result<(),String> {
    if level>48 { return Err("watch_depth_limit".into()); }
    for entry in fs::read_dir(dir).map_err(|_|BUSY)? {
        let entry=entry.map_err(|_|BUSY)?;
        inv.visits+=1;
        if inv.visits>ENTRY_LIMIT { return Err("watch_inventory_limit".into()); }
        let p=entry.path();
        let ty=entry.file_type().map_err(|_|BUSY)?;
        if ty.is_symlink() { inv.skipped+=1; continue; }
        if ty.is_dir() {
            if !rec { continue; }
            let handle=match disk::open(&p,true,false) {
                Ok(h)=>h, Err(e) if e==UNSAFE=>{inv.skipped+=1;continue}, Err(e)=>return Err(e)
            };
            let final_p=disk::final_path(&handle,&p)?;
            if !final_p.starts_with(root) || disk::reject_cloud(&final_p) { inv.skipped+=1; continue; }
            walk(root,&p,rec,level+1,inv)?;
            drop(handle);
            continue;
        }
        let Some(extension)=ext(&p) else {continue};
        let path_hash=path_digest(p.strip_prefix(root).map_err(|_|UNSAFE)?);
        let candidate=(|| -> Result<Candidate,String> {
            let f=disk::open(&p,false,false)?;
            if !disk::final_path(&f,&p)?.starts_with(root) { return Err(UNSAFE.into()); }
            Ok(Candidate{file_id:disk::id(&f,false)?,stamp:stamp(&f)?,path:p,ext:extension,path_hash:path_hash.clone()})
        })();
        match candidate { Ok(c)=>inv.items.push(c), Err(e) if e==UNSAFE=>inv.skipped+=1, Err(_)=>{inv.blocked.insert(path_hash);} }
    }
    Ok(())
}

fn read_stable(root:&Path,c:&Candidate)->Result<Vec<u8>,String> {
    // 重新固定同一祖先链及实际打开的文件句柄，不按前一轮枚举路径盲读。
    let _guards=anchors(c.path.parent().ok_or(UNSAFE)?)?;
    let mut f=disk::open(&c.path,false,true)?;
    if !disk::final_path(&f,&c.path)?.starts_with(root) || disk::id(&f,false)?!=c.file_id || stamp(&f)?!=c.stamp {
        return Err(BUSY.into());
    }
    let mut buf=Vec::with_capacity(c.stamp.len as usize);
    (&mut f).take(FILE_LIMIT+1).read_to_end(&mut buf).map_err(|_|BUSY)?;
    if buf.len() as u64!=c.stamp.len || stamp(&f)?!=c.stamp {return Err(BUSY.into());}
    Ok(buf)
}

fn instance(scope:&str,key:&str,seq:u64)->String {
    let mut h=Sha256::digest(format!("sh-invoice-observation-v1/{scope}/{key}/{seq}").as_bytes());
    h[6]=(h[6]&15)|0x80; h[8]=(h[8]&63)|128;
    let s=hex::encode(&h[..16]); format!("{}-{}-{}-{}-{}",&s[..8],&s[8..12],&s[12..16],&s[16..20],&s[20..])
}

pub fn scan<F>(path:&Path, recursive:bool, baseline:bool, index:&mut WatchIndex, mut emit:F)->Result<ScanOutcome,String>
where F:FnMut(WatchItem)->Result<(),String> {
    let root=validate_root(path)?;
    let guards=anchors(&root)?;
    let identity=disk::id(guards.last().ok_or(UNSAFE)?,true)?;
    let scope=digest(format!("v1/{}/{identity}",path_digest(&root)).as_bytes());
    let first=index.scope.is_empty();
    if !first && index.scope!=scope { return Err("watch_binding_changed".into()); }
    let mut inv=Inventory::default();
    walk(&root,&root,recursive,0,&mut inv)?;
    inv.items.sort_by(|a,b|a.file_id.cmp(&b.file_id));
    if inv.items.windows(2).any(|w| w[0].file_id==w[1].file_id) { return Err("watch_retry_inventory".into()); }
    let keys:BTreeSet<_>=inv.items.iter().map(|c|c.file_id.as_str()).collect();
    index.files.retain(|k,f| {
        f.blocked = inv.blocked.contains(&f.path);
        keys.contains(k.as_str()) || f.blocked
    });
    index.uncertain_seed.retain(|p|inv.blocked.contains(p));
    if first && baseline { index.uncertain_seed.extend(inv.blocked.iter().cloned()); }
    index.scope=scope.clone();
    let mut outcome=ScanOutcome{skipped:inv.skipped,pending:inv.blocked.len(),..Default::default()};
    let now=now_ms();
    let mut read_bytes=0;
    let mut read_count=0;
    let mut full=false;
    for c in inv.items {
        if !index.files.contains_key(&c.file_id) {
            index.seq=index.seq.checked_add(1).ok_or("watch_index_limit")?;
            index.files.insert(c.file_id.clone(),Seen{instance:instance(&scope,&c.file_id,index.seq),
                path:c.path_hash.clone(),stamp:c.stamp.clone(),since:now,baseline:first&&baseline,blocked:false,published:None});
        }
        let f=index.files.get_mut(&c.file_id).unwrap();
        if f.stamp!=c.stamp { f.baseline=false; f.stamp=c.stamp.clone(); f.since=now; }
        if f.path!=c.path_hash { f.baseline=false; f.path=c.path_hash.clone(); f.since=now; }
        if f.published.as_ref().is_some_and(|(s,p,_)|s==&f.stamp && p==&f.path) {continue;}
        if c.stamp.len>FILE_LIMIT {outcome.oversized+=1;continue;}
        if now<f.since { f.since=now; }
        if full || now-f.since<STABLE_MS || c.stamp.len==0 || read_count>=32 || read_bytes+c.stamp.len>BATCH_LIMIT {
            outcome.pending+=1;continue;
        }
        let data=match read_stable(&root,&c){Ok(b)=>b,Err(_)=>{outcome.pending+=1;continue}};
        read_count+=1; read_bytes+=c.stamp.len;
        let sha=digest(&data);
        if !f.published.as_ref().is_some_and(|(_,p,h)|p==&f.path && h==&sha) {
            let item=WatchItem{instance_id:f.instance.clone(),directory_digest:scope.clone(),path_digest:f.path.clone(),
                extension:c.ext,file_sha256:sha.clone(),baseline:f.baseline,data};
            match emit(item) {
                Ok(())=>outcome.emitted+=1,
                Err(e) if e=="queue_full"=>{outcome.pending+=1;full=true;continue;},
                Err(e)=>return Err(e),
            }
        }
        f.published=Some((f.stamp.clone(),f.path.clone(),sha)); f.baseline=false;
    }
    outcome.baseline_complete=index.uncertain_seed.is_empty()&&!index.files.values().any(|f|f.baseline);
    Ok(outcome)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};
    static NEXT:AtomicUsize=AtomicUsize::new(1);
    struct Temp(PathBuf);
    impl Temp {
        fn new()->Self {
            let p=std::env::temp_dir().join(format!("sh-watch-{}-{}-{}",std::process::id(),now_ms(),NEXT.fetch_add(1,Ordering::Relaxed)));
            fs::create_dir(&p).unwrap(); Self(p)
        }
    }
    impl Drop for Temp {fn drop(&mut self){let _=fs::remove_dir_all(&self.0);}}
    fn settle(index:&mut WatchIndex) { for f in index.files.values_mut(){f.since=now_ms()-STABLE_MS-1;} }
    fn take(root:&Path,idx:&mut WatchIndex)->Vec<WatchItem>{
        let mut v=Vec::new();scan(root,true,true,idx,|x|{v.push(x);Ok(())}).unwrap();v
    }

    #[test]
    fn freeze_baseline_copy_move_delete_and_restart() {
        let tmp=Temp::new();let root=tmp.0.as_path();fs::write(root.join("initial.xml"),b"fictional").unwrap();
        let mut idx=WatchIndex::default();
        assert!(take(root,&mut idx).is_empty());
        fs::copy(root.join("initial.xml"),root.join("copy.xml")).unwrap();
        settle(&mut idx);
        let a=take(root,&mut idx);assert_eq!(a.len(),1);assert!(a[0].baseline);
        let initial=a[0].instance_id.clone();
        let (page, more) = idx.receipt_page(0);
        assert!(!more);
        assert_eq!(page.iter().filter(|(_, digest)| digest.is_some()).count(), 1);
        settle(&mut idx);
        let b=take(root,&mut idx);assert_eq!(b.len(),1);assert!(!b[0].baseline);
        assert_ne!(initial,b[0].instance_id);assert_eq!(b[0].file_sha256,a[0].file_sha256);
        fs::create_dir(root.join("moved")).unwrap();
        fs::rename(root.join("initial.xml"),root.join("moved").join("renamed.xml")).unwrap();
        assert!(take(root,&mut idx).is_empty());settle(&mut idx);
        let moved=take(root,&mut idx);assert_eq!(moved.len(),1);assert_eq!(moved[0].instance_id,initial);
        assert_ne!(moved[0].path_digest,a[0].path_digest);assert!(!moved[0].baseline);
        fs::remove_file(root.join("copy.xml")).unwrap();
        let encrypted_payload=serde_json::to_vec(&idx).unwrap();
        let mut restored=serde_json::from_slice(&encrypted_payload).unwrap();
        assert!(take(root,&mut restored).is_empty());
        assert_eq!(restored.receipt_page(0).0, vec![(initial.as_str(), Some(a[0].file_sha256.as_str()))]);
        fs::write(root.join("moved").join("renamed.xml"), b"new fixture").unwrap();
        assert!(take(root, &mut restored).is_empty());
        assert!(restored.receipt_page(0).0[0].1.is_none());
    }

    #[test]
    fn capture_is_a_bounded_prefix_without_marking_the_remainder_sent() {
        let tmp=Temp::new();
        for name in ["first.pdf","second.pdf","third.pdf"] {
            let f=File::create(tmp.0.join(name)).unwrap();
            f.set_len(8*1024*1024).unwrap();
        }
        let mut idx=WatchIndex::default();
        assert!(take(&tmp.0,&mut idx).is_empty());settle(&mut idx);
        let start=std::time::Instant::now();
        let mut count=0;let mut bytes=0;
        let a=scan(&tmp.0,true,true,&mut idx,|i|{count+=1;bytes+=i.data.len();Ok(())}).unwrap();
        assert_eq!((count,bytes,a.pending),(2,16*1024*1024,1));
        let b=scan(&tmp.0,true,true,&mut idx,|i|{count+=1;bytes+=i.data.len();Ok(())}).unwrap();
        assert_eq!((count,bytes,b.pending),(3,24*1024*1024,0));
        println!("synthetic_capture files={count} bytes={bytes} max_payload_batch={} elapsed_ms={}",
                 BATCH_LIMIT,start.elapsed().as_millis());
    }

    #[cfg(windows)]
    #[test]
    fn directory_hint_only_marks_dirty_then_inventory_proves_identity() {
        let tmp=Temp::new(); let root=validate_root(&tmp.0).unwrap();
        let hint=ChangeHint::open(&root,true).unwrap();
        let mut idx=WatchIndex::default();
        assert!(take(&root,&mut idx).is_empty());
        fs::write(root.join("synthetic.xml"),b"sample").unwrap();
        let end=std::time::Instant::now()+std::time::Duration::from_secs(4);
        loop {
            if hint.changed().unwrap(){break}
            assert!(std::time::Instant::now()<end,"本地固定盘未收到目录变化提示");
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
        assert!(take(&root,&mut idx).is_empty());
        settle(&mut idx);
        let found=take(&root,&mut idx);assert_eq!(found.len(),1);assert!(!found[0].baseline);
        assert!(take(&root,&mut idx).is_empty());
    }

    #[test]
    fn changing_file_waits_and_queue_pressure_retries_same_observation() {
        let tmp=Temp::new();let root=tmp.0.as_path();let p=root.join("held.pdf");
        fs::write(&p,b"x").unwrap();
        let mut idx=WatchIndex::default();assert!(take(root,&mut idx).is_empty());
        settle(&mut idx);fs::write(&p,b"changed").unwrap();
        assert!(take(root,&mut idx).is_empty());settle(&mut idx);
        let mut attempted=String::new();
        let r=scan(root,true,true,&mut idx,|i|{attempted=i.instance_id;Err("queue_full".into())}).unwrap();
        assert_eq!(r.pending,1);assert_eq!(r.emitted,0);
        let hit=take(root,&mut idx);assert_eq!(hit[0].instance_id,attempted);
        assert_eq!(hit[0].data,b"changed");assert!(!hit[0].baseline);
    }

    #[test]
    fn does_not_read_hard_link_or_directory_redirect() {
        let tmp=Temp::new(); let outside=Temp::new();
        let hidden=outside.0.join("fixture.xml"); fs::write(&hidden,b"synthetic").unwrap();
        fs::hard_link(&hidden,tmp.0.join("alias.xml")).unwrap();
        let link=tmp.0.join("redirect");
        #[cfg(windows)]
        {
            // 测试夹具只创建临时目录 junction，普通 Windows 用户可建，不要求管理员符号链接权限。
            let made=std::process::Command::new("cmd.exe")
                .args(["/D","/C","mklink","/J"]).arg(&link).arg(&outside.0).output().unwrap();
            assert!(made.status.success(),"synthetic junction fixture unavailable");
        }
        #[cfg(unix)]
        std::os::unix::fs::symlink(&outside.0,&link).unwrap();
        let mut idx=WatchIndex::default();
        let stats=scan(&tmp.0,true,true,&mut idx,|_| panic!("unsafe item")).unwrap();
        assert!(stats.skipped>=2);assert!(idx.files.is_empty());
        assert!(validate_root(&link).is_err());
    }

    #[cfg(windows)]
    #[test]
    fn rejects_unc_and_locked_writer() {
        use std::os::windows::fs::OpenOptionsExt;
        assert!(validate_root(Path::new(r"\\fictional.invalid\share")).is_err());
        let tmp=Temp::new();let root=tmp.0.as_path();let p=root.join("locked.xml");
        fs::write(&p,b"fake").unwrap();let mut idx=WatchIndex::default();
        assert!(take(root,&mut idx).is_empty());settle(&mut idx);
        let writer=fs::OpenOptions::new().write(true).share_mode(0).open(&p).unwrap();
        assert!(take(root,&mut idx).is_empty()); drop(writer);
        assert_eq!(take(root,&mut idx).len(),1);
    }
}
