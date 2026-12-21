//! 当前 Windows 用户 DPAPI 队列。每个目录只属于一个经过验证的服务端实例与账号。
//! 唯一写入者由原生运行时串行管理；先落加密附件，再原子替换加密清单，最后回收无引用文件。
use crate::watcher::{WatchIndex, WatchItem};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

pub const MAX_PENDING: usize = 2000;
pub const MAX_BYTES: u64 = 256 * 1024 * 1024;
const MAX_ONE: usize = 20 * 1024 * 1024;
const MAX_INDEX: usize = 32 * 1024 * 1024;
const OVERHEAD: usize = 64 * 1024;
const IO_ERROR: &str = "无法安全读写发票夹队列；未确认的文件不会标为已提交";
const BAD_STATE: &str = "本机加密队列不完整或不属于当前账号；已停止处理";
const FULL: &str = "离线队列已达上限；请恢复连接或选择较小的首次绑定目录";
static TEMP_SEQ: AtomicU64 = AtomicU64::new(0);

#[derive(Clone, Serialize, Deserialize)]
pub struct Pending {
    pub instance_id: String,
    pub directory_digest: String,
    pub path_digest: String,
    pub extension: String,
    pub file_sha256: String,
    pub baseline: bool,
    pub observed_at: i64,
    blob: String,
    size: u64,
    attempts: u16,
    next_at: i64,
}

#[derive(Clone, Serialize, Deserialize)]
pub struct QueueState {
    pub root: Option<PathBuf>,
    pub recursive: bool,
    pub enabled: bool,
    pub watch: WatchIndex,
    pub pending: Vec<Pending>,
    pub baseline_ready: bool,
    pub baseline_bound: bool,
    pub binding_id: Option<String>,
    #[serde(default)]
    pub binding_device_id: Option<String>,
    pub previous_binding_id: Option<String>,
    pub notify_cursor: Option<String>,
}

impl Default for QueueState {
    fn default() -> Self {
        Self {
            root: None, recursive: true, enabled: false, watch: WatchIndex::default(),
            pending: vec![], baseline_ready: false, baseline_bound: false,
            binding_id: None, binding_device_id: None, previous_binding_id: None, notify_cursor: None,
        }
    }
}

pub struct Queue {
    dir: PathBuf,
    scope: String,
    state: QueueState,
}

fn id(parts: &[&str]) -> String {
    let mut hash = Sha256::new();
    for part in parts {
        hash.update((part.len() as u64).to_be_bytes());
        hash.update(part.as_bytes());
    }
    hex::encode(hash.finalize())
}

fn hash_ok(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

// 除了 DPAPI 当前用户/设备隔离，密文内还绑定实例、商衡账号、对象类别和摘要。
#[cfg(windows)]
pub(crate) fn seal(tag: &str, data: &[u8]) -> Result<Vec<u8>, String> {
    let mut buf = Vec::with_capacity(tag.len() + data.len());
    buf.extend_from_slice(tag.as_bytes());
    buf.extend_from_slice(data);
    crate::cred::dpapi_protect(&buf).map_err(|_| IO_ERROR.to_owned())
}

#[cfg(windows)]
pub(crate) fn open_sealed(tag: &str, data: &[u8]) -> Result<Vec<u8>, String> {
    let mut clear = crate::cred::dpapi_unprotect(data).map_err(|_| BAD_STATE.to_owned())?;
    if !clear.starts_with(tag.as_bytes()) { return Err(BAD_STATE.into()); }
    clear.drain(..tag.len());
    Ok(clear)
}

#[cfg(not(windows))]
pub(crate) fn seal(_: &str, _: &[u8]) -> Result<Vec<u8>, String> {
    Err("离线发票夹仅在 Windows 正式客户端启用".into())
}

#[cfg(not(windows))]
pub(crate) fn open_sealed(_: &str, _: &[u8]) -> Result<Vec<u8>, String> {
    Err("离线发票夹仅在 Windows 正式客户端启用".into())
}

pub(crate) fn bounded(path: &Path, limit: usize) -> Result<Vec<u8>, String> {
    let f = File::open(path).map_err(|_| IO_ERROR.to_owned())?;
    let mut data = Vec::new();
    f.take(limit as u64 + 1).read_to_end(&mut data).map_err(|_| IO_ERROR.to_owned())?;
    if data.len() > limit { return Err(BAD_STATE.into()); }
    Ok(data)
}

#[cfg(windows)]
fn replace(from: &Path, to: &Path) -> std::io::Result<()> {
    // os::windows::fs 暂无带 WRITE_THROUGH 的原子同卷替换封装；不先删除旧清单。
    use std::os::windows::ffi::OsStrExt;
    #[link(name = "kernel32")]
    extern "system" {
        fn MoveFileExW(old: *const u16, new: *const u16, flags: u32) -> i32;
    }
    let a: Vec<_> = from.as_os_str().encode_wide().chain(Some(0)).collect();
    let b: Vec<_> = to.as_os_str().encode_wide().chain(Some(0)).collect();
    if unsafe { MoveFileExW(a.as_ptr(), b.as_ptr(), 0x1 | 0x8) } == 0 {
        Err(std::io::Error::last_os_error())
    } else { Ok(()) }
}

#[cfg(not(windows))]
fn replace(from: &Path, to: &Path) -> std::io::Result<()> { fs::rename(from, to) }

pub(crate) fn atomic_cipher(path: &Path, cipher: &[u8]) -> Result<(), String> {
    let dir = path.parent().ok_or(IO_ERROR)?;
    let name = format!("stage-{}-{}", std::process::id(), TEMP_SEQ.fetch_add(1, Ordering::Relaxed));
    let temp = dir.join(name);
    let mut f = OpenOptions::new().create_new(true).write(true).open(&temp).map_err(|_| IO_ERROR.to_owned())?;
    let result = f.write_all(cipher).and_then(|_| f.sync_all());
    drop(f);
    let result = result.and_then(|_| replace(&temp, path));
    if result.is_err() { let _ = fs::remove_file(&temp); }
    result.map_err(|_| IO_ERROR.to_owned())
}

fn tag(scope: &str, blob: &str) -> String { id(&["shsi-invoice-v1", scope, blob]) }

impl Queue {
    /// app_data 必须是原生解析的应用专用目录；instance/owner 必须来自已验证会话，不能来自前端表单。
    pub fn open(app_data: &Path, instance: &str, owner: &str) -> Result<Self, String> {
        if instance.is_empty() || owner.is_empty() { return Err(BAD_STATE.into()); }
        let scope = id(&["invoice-folder", instance, owner]);
        let dir = app_data.join("invoice-folder-v1").join(&scope);
        fs::create_dir_all(&dir).map_err(|_| IO_ERROR.to_owned())?;
        let manifest = dir.join("queue.dpapi");
        let state = match fs::metadata(&manifest) {
            Ok(_) => {
                let bytes = bounded(&manifest, MAX_INDEX + OVERHEAD)?;
                let clear = open_sealed(&tag(&scope, "manifest"), &bytes)?;
                serde_json::from_slice(&clear).map_err(|_| BAD_STATE.to_owned())?
            }
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                // 没有清单却有密文附件，可能是清单被误删。绝不能当成新队列后回收这些文件。
                for entry in fs::read_dir(&dir).map_err(|_| IO_ERROR.to_owned())? {
                    let entry = entry.map_err(|_| IO_ERROR.to_owned())?;
                    if entry.file_name().to_string_lossy().ends_with(".bin") { return Err(BAD_STATE.into()); }
                }
                QueueState::default()
            }
            Err(_) => return Err(IO_ERROR.into()),
        };
        let q = Self { dir, scope, state };
        q.validate()?;
        q.gc()?;
        Ok(q)
    }

    pub fn has_manifest(app_data: &Path, instance: &str, owner: &str) -> bool {
        if instance.is_empty() || owner.is_empty() { return false; }
        let scope = id(&["invoice-folder", instance, owner]);
        app_data.join("invoice-folder-v1").join(scope).join("queue.dpapi").is_file()
    }

    /// 升级迁移：从同一账号/服务器实例的旧命名空间平滑迁移绑定与待提交密文，不丢配置与未提交票据。
    pub fn migrate_from(app_data: &Path, old_instance: &str, new_instance: &str, owner: &str) -> Result<Self, String> {
        if old_instance == new_instance {
            return Self::open(app_data, new_instance, owner);
        }
        let old = Self::open(app_data, old_instance, owner)?;
        let mut target = Self::open(app_data, new_instance, owner)?;
        if target.state.root.is_some() || !target.state.pending.is_empty() {
            return Ok(target);
        }
        let mut next = old.state.clone();
        let mut blobs = Vec::with_capacity(next.pending.len());
        for p in &mut next.pending {
            let clear = old.bytes(p)?;
            let new_blob = id(&[&target.scope, &p.instance_id, &p.file_sha256, &p.directory_digest]);
            p.blob = new_blob.clone();
            blobs.push((new_blob, clear));
        }
        let result = (|| {
            for (blob, clear) in blobs {
                let cipher = seal(&tag(&target.scope, &blob), &clear)?;
                atomic_cipher(&target.blob_path(&blob)?, &cipher)?;
            }
            target.persist(next)
        })();
        if result.is_err() {
            let _ = target.gc();
            return Err(result.unwrap_err());
        }
        Ok(target)
    }

    pub fn state(&self) -> &QueueState { &self.state }


    /// 所有正常写入都已 fsync + 同卷原子替换；停机点再校验加密清单、每个待投递快照，并写回读验。
    /// 不清队列、不改观察时间，不把未提交的数据伪报为已提交；磁盘已损坏时不覆盖原证据。
    pub(crate) fn checkpoint_for_update(&mut self)->Result<(),String>{
        self.validate()?;
        let path=self.dir.join("queue.dpapi");
        let current=serde_json::to_value(&self.state).map_err(|_|BAD_STATE)?;
        let check_disk=||->Result<(),String>{
            let clear=open_sealed(&tag(&self.scope,"manifest"),&bounded(&path,MAX_INDEX+OVERHEAD)?)?;
            let on_disk:serde_json::Value=serde_json::from_slice(&clear).map_err(|_|BAD_STATE)?;
            if on_disk!=current{return Err(BAD_STATE.into())}
            Ok(())
        };
        match fs::metadata(&path){
            Ok(_) => check_disk()?,
            Err(e) if e.kind()==std::io::ErrorKind::NotFound &&
                serde_json::to_value(QueueState::default()).map_err(|_|BAD_STATE)?==current=>{
                for entry in fs::read_dir(&self.dir).map_err(|_|BAD_STATE)? {
                    if entry.map_err(|_|BAD_STATE)?.file_name().to_string_lossy().ends_with(".bin"){return Err(BAD_STATE.into())}
                }
            }
            Err(_)=>return Err(BAD_STATE.into())
        }
        for item in &self.state.pending {self.bytes(item)?;}
        let encoding=serde_json::to_vec(&self.state).map_err(|_|BAD_STATE)?;
        let cipher=seal(&tag(&self.scope,"manifest"),&encoding)?;
        atomic_cipher(&path,&cipher)?;
        check_disk()
    }

    pub fn remaining_capacity(&self) -> (usize, usize) {
        let used = self.state.pending.iter().map(|p| p.size).sum::<u64>();
        (MAX_PENDING.saturating_sub(self.state.pending.len()), MAX_BYTES.saturating_sub(used) as usize)
    }

    /// 只在原生对话框明确确认「放弃尚未提交的初始基线、重新选择目录」后调用。
    /// 已确认绑定、混有日常收票或服务器可能持有的业务记录，均不允许以此操作删除。
    pub fn discard_unbound_baseline(&mut self) -> Result<(), String> {
        if self.state.baseline_bound || self.state.pending.iter().any(|item| !item.baseline) {
            return Err("不能放弃已绑定目录或日常收票的待提交队列".into());
        }
        let n = QueueState {
            previous_binding_id: self.state.previous_binding_id.clone(),
            binding_device_id: self.state.binding_device_id.clone(),
            ..QueueState::default()
        };
        self.persist(n)?;
        self.gc()
    }

    fn blob_path(&self, handle: &str) -> Result<PathBuf, String> {
        if !hash_ok(handle) { return Err(BAD_STATE.into()); }
        Ok(self.dir.join(format!("{handle}.bin")))
    }

    fn validate(&self) -> Result<(), String> {
        let mut handles = BTreeSet::new();
        let mut bytes = 0u64;
        if self.state.pending.len() > MAX_PENDING || self.state.baseline_bound != self.state.binding_id.is_some() {
            return Err(BAD_STATE.into());
        }
        for p in &self.state.pending {
            let path = self.blob_path(&p.blob)?;
            if !handles.insert(&p.blob) || p.size > MAX_ONE as u64 || !path.is_file() ||
                !hash_ok(&p.file_sha256) || !hash_ok(&p.path_digest) || !hash_ok(&p.directory_digest) {
                return Err(BAD_STATE.into());
            }
            bytes = bytes.saturating_add(p.size);
        }
        if bytes > MAX_BYTES { return Err(BAD_STATE.into()); }
        Ok(())
    }

    fn gc(&self) -> Result<(), String> {
        let live: BTreeSet<_> = self.state.pending.iter().map(|p| p.blob.as_str()).collect();
        for e in fs::read_dir(&self.dir).map_err(|_| IO_ERROR.to_owned())? {
            let e = e.map_err(|_| IO_ERROR.to_owned())?;
            let name = e.file_name();
            let name = name.to_string_lossy();
            if name.starts_with("stage-") ||
                name.strip_suffix(".bin").is_some_and(|k| hash_ok(k) && !live.contains(k)) {
                fs::remove_file(e.path()).map_err(|_| IO_ERROR.to_owned())?;
            }
        }
        Ok(())
    }

    fn persist(&mut self, next: QueueState) -> Result<(), String> {
        let bytes = serde_json::to_vec(&next).map_err(|_| BAD_STATE.to_owned())?;
        if bytes.len() > MAX_INDEX { return Err(FULL.into()); }
        let cipher = seal(&tag(&self.scope, "manifest"), &bytes)?;
        atomic_cipher(&self.dir.join("queue.dpapi"), &cipher)?;
        self.state = next;
        Ok(())
    }

    pub fn bind(&mut self, root: PathBuf, recursive: bool) -> Result<(), String> {
        if self.state.root.as_ref() == Some(&root) && self.state.recursive == recursive {
            return self.set_enabled(true);
        }
        if !self.state.pending.is_empty() {
            return Err("原发票夹还有待提交文件，请先恢复连接并完成提交，再更换目录".into());
        }
        let next = QueueState {
            root: Some(root), recursive, enabled: true, binding_device_id: self.state.binding_device_id.clone(),
            previous_binding_id: self.state.binding_id.clone().or_else(|| self.state.previous_binding_id.clone()),
            ..QueueState::default()
        };
        self.persist(next)
    }

    /// 只能在可信的本机确认框内处理已经在线验证的同账号设备会话。
    /// 新会话必须取得新的服务端绑定，未提交的旧票及原始观察时刻不能丢、不能改为现在。
    pub fn bind_device_for_submission(&mut self, device_id: &str) -> Result<(), String> {
        if device_id.is_empty() || device_id.len() > 128 { return Err(BAD_STATE.into()); }
        if self.state.binding_device_id.as_deref() == Some(device_id) { return Ok(()); }
        let mut n = self.state.clone();
        if n.binding_device_id.is_some() || n.baseline_bound {
            n.baseline_ready = true;
            n.baseline_bound = false;
            // 服务端仅允许原授权设备已撤销、同一用户及根目录显式接管既有绑定。
            n.previous_binding_id = n.binding_id.take().or(n.previous_binding_id.take());
            n.notify_cursor = None;
            for p in &mut n.pending { p.baseline = false; }
        }
        n.binding_device_id = Some(device_id.to_owned());
        self.persist(n)
    }

    pub fn set_enabled(&mut self, enabled: bool) -> Result<(), String> {
        if enabled && self.state.root.is_none() { return Err("请先选择发票夹".into()); }
        if self.state.enabled == enabled { return Ok(()); }
        let mut n = self.state.clone(); n.enabled = enabled; self.persist(n)
    }

    pub fn finish_baseline_scan(&mut self) -> Result<(), String> {
        if self.state.baseline_ready { return Ok(()); }
        let mut n = self.state.clone(); n.baseline_ready = true; self.persist(n)
    }

    pub fn confirm_baseline(&mut self, binding_id: String) -> Result<(), String> {
        if !self.state.baseline_ready || binding_id.is_empty() || binding_id.len() > 128 {
            return Err(BAD_STATE.into());
        }
        if self.state.baseline_bound {
            return if self.state.binding_id.as_deref() == Some(binding_id.as_str()) { Ok(()) } else { Err(BAD_STATE.into()) };
        }
        let mut n = self.state.clone();
        n.binding_id = Some(binding_id); n.baseline_bound = true; n.previous_binding_id = None;
        self.persist(n)
    }

    pub fn set_notify_cursor(&mut self, cursor: Option<String>) -> Result<(), String> {
        if cursor.as_ref().is_some_and(|v| v.len() > 1024) { return Err(BAD_STATE.into()); }
        if self.state.notify_cursor == cursor { return Ok(()); }
        let mut n = self.state.clone(); n.notify_cursor = cursor; self.persist(n)
    }

    /// 扫描索引与离线条目一起提交。同一批若超限/写盘失败，旧索引仍生效，下一次补扫可重试。
    pub fn commit_scan(&mut self, next: WatchIndex, items: &[WatchItem], observed_at: i64) -> Result<(), String> {
        if !self.state.enabled || self.state.root.is_none() { return Err("发票夹尚未启用".into()); }
        if items.is_empty() && self.state.watch == next { return Ok(()); }
        let mut n = self.state.clone();
        let mut total: u64 = n.pending.iter().map(|p| p.size).sum();
        let mut known: BTreeSet<String> = n.pending.iter().map(|p| p.blob.clone()).collect();
        let mut puts = Vec::new();
        for (i, item) in items.iter().enumerate() {
            if item.data.len() > MAX_ONE || !hash_ok(&item.file_sha256) || !hash_ok(&item.directory_digest)
                || !hash_ok(&item.path_digest) || item.instance_id.is_empty()
                || !["pdf","ofd","xml","jpg","jpeg","png","zip"].contains(&item.extension.as_str()) {
                return Err(BAD_STATE.into());
            }
            let blob = id(&[&self.scope, &item.instance_id, &item.file_sha256, &item.directory_digest]);
            if !known.insert(blob.clone()) {
                // 同目录改名只更新路径摘要，绝不移动首次观察时间、基线标记或幂等身份。
                if let Some(p) = n.pending.iter_mut().find(|p| p.blob == blob) { p.path_digest.clone_from(&item.path_digest); }
                continue;
            }
            let size = item.data.len() as u64; total = total.saturating_add(size);
            if n.pending.len() >= MAX_PENDING || total > MAX_BYTES { return Err(FULL.into()); }
            if hex::encode(Sha256::digest(&item.data)) != item.file_sha256 { return Err(BAD_STATE.into()); }
            puts.push((i, blob.clone()));
            n.pending.push(Pending {
                instance_id: item.instance_id.clone(), directory_digest: item.directory_digest.clone(),
                path_digest: item.path_digest.clone(), extension: item.extension.clone(),
                file_sha256: item.file_sha256.clone(), baseline: item.baseline, observed_at,
                blob, size, attempts: 0, next_at: 0,
            });
        }
        n.watch = next;
        // 失败的批次不会部分发布清单。若中途被强制关闭，重新打开时按旧清单删除无引用密文。
        let result = (|| {
            for (i, blob) in puts {
                let cipher = seal(&tag(&self.scope, &blob), &items[i].data)?;
                atomic_cipher(&self.blob_path(&blob)?, &cipher)?;
            }
            self.persist(n)
        })();
        if result.is_err() { let _ = self.gc(); }
        result
    }

    pub fn next_ready(&self, now: i64) -> Option<Pending> {
        if !self.state.enabled || !self.state.baseline_bound { return None; }
        self.state.pending.iter().find(|p| p.next_at <= now).cloned()
    }

    pub fn bytes(&self, p: &Pending) -> Result<Vec<u8>, String> {
        let locked = self.state.pending.iter().find(|n| n.blob == p.blob).ok_or(BAD_STATE)?;
        let cipher = bounded(&self.blob_path(&locked.blob)?, MAX_ONE + OVERHEAD)?;
        let buf = open_sealed(&tag(&self.scope, &locked.blob), &cipher)?;
        if buf.len() as u64 != locked.size || hex::encode(Sha256::digest(&buf)) != locked.file_sha256 {
            return Err(BAD_STATE.into());
        }
        Ok(buf)
    }

    pub fn ack(&mut self, p: &Pending) -> Result<(), String> {
        let mut n = self.state.clone();
        let before = n.pending.len();
        n.pending.retain(|v| v.blob != p.blob);
        if n.pending.len() == before { return Ok(()); }
        self.persist(n)?;
        // 崩溃发生于此时，只留下无引用密文；下次启动回收，绝不重新提交已确认条目。
        let _ = fs::remove_file(self.blob_path(&p.blob)?);
        Ok(())
    }

    pub fn retry(&mut self, p: &Pending, now: i64) -> Result<(), String> {
        let mut n = self.state.clone();
        let Some(item) = n.pending.iter_mut().find(|v| v.blob == p.blob) else { return Ok(()); };
        let delay = (5i64 * (1i64 << item.attempts.min(7))).min(600);
        item.attempts = item.attempts.saturating_add(1); item.next_at = now.saturating_add(delay);
        self.persist(n)
    }
}

#[derive(Serialize, Deserialize)]
struct ScopeHint { token_proof: String, context: String }

fn hint_path(app_data: &Path, instance: &str) -> (String, PathBuf) {
    let slot = id(&["active-invoice-context", instance]);
    let path = app_data.join("invoice-folder-v1").join(format!("context-{slot}")).join("active.dpapi");
    (slot, path)
}

/// 仅在服务器确认当前设备会话及业务权限后写入。登出/换号或令牌轮换不能续用上个离线身份。
pub fn remember_owner(app_data: &Path, instance: &str, token: &str, context: &str) -> Result<(), String> {
    if token.is_empty() || instance.is_empty() || context.is_empty() || context.len() > 384 { return Err(BAD_STATE.into()); }
    let (slot, path) = hint_path(app_data, instance);
    let hint = ScopeHint { token_proof: id(&[&slot, token]), context: context.to_owned() };
    fs::create_dir_all(path.parent().ok_or(IO_ERROR)?).map_err(|_| IO_ERROR.to_owned())?;
    let plain = serde_json::to_vec(&hint).map_err(|_| BAD_STATE.to_owned())?;
    atomic_cipher(&path, &seal(&tag(&slot, "context"), &plain)?)
}

pub fn remembered_owner(app_data: &Path, instance: &str, token: &str) -> Result<Option<String>, String> {
    if instance.is_empty() || token.is_empty() { return Ok(None); }
    let (slot, path) = hint_path(app_data, instance);
    match fs::metadata(&path) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(_) => return Err(IO_ERROR.into()),
        Ok(_) => (),
    }
    let clear = open_sealed(&tag(&slot, "context"), &bounded(&path, OVERHEAD)?)?;
    let hint: ScopeHint = serde_json::from_slice(&clear).map_err(|_| BAD_STATE.to_owned())?;
    Ok((hint.token_proof == id(&[&slot, token])).then_some(hint.context))
}

#[cfg(all(test, windows))]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    struct Sandbox(PathBuf);
    impl Sandbox {
        fn new() -> Self {
            let stamp = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
            let root = std::env::temp_dir().join(format!("shsi-synthetic-queue-{}-{stamp}-{}",
                std::process::id(), TEMP_SEQ.fetch_add(1, Ordering::Relaxed)));
            fs::create_dir(&root).unwrap();
            Self(root)
        }
    }
    impl Drop for Sandbox { fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); } }

    fn sample() -> WatchItem {
        let data = b"<synthetic-invoice>TEST_ONLY_NEVER_IN_CLEARTEXT</synthetic-invoice>".to_vec();
        WatchItem { instance_id: "00000000-0000-4000-8000-000000000001".into(),
            directory_digest: "a".repeat(64), path_digest: "b".repeat(64), extension: "xml".into(),
            file_sha256: hex::encode(Sha256::digest(&data)), baseline: true, data }
    }

    #[test]
    fn queue_survives_offline_restart_keeps_baseline_and_acks_only_after_confirmation() {
        let sandbox = Sandbox::new();
        let app = &sandbox.0;
        let mut q = Queue::open(app, "server-with-pinned-ca", "owner-a").unwrap();
        q.bind(app.join("synthetic-folder"), true).unwrap();
        let item = sample();
        q.commit_scan(WatchIndex::default(), std::slice::from_ref(&item), 10).unwrap();
        q.finish_baseline_scan().unwrap();
        assert!(q.next_ready(10).is_none());
        let pending = q.state.pending[0].clone();
        q.checkpoint_for_update().unwrap();
        let blob=q.blob_path(&pending.blob).unwrap();let cipher=fs::read(&blob).unwrap();
        fs::write(&blob,b"corrupt-synthetic-pending").unwrap();
        assert!(q.checkpoint_for_update().is_err());assert_eq!(q.state.pending.len(),1);
        fs::write(&blob,&cipher).unwrap();q.checkpoint_for_update().unwrap();
        assert!(!cipher.windows(item.data.len()).any(|w| w == item.data));
        assert_eq!(q.bytes(&pending).unwrap(), item.data);
        // 模拟上次进程退出后留下的未被清单引用的快照。
        let orphan = q.dir.join(format!("{}.bin", "c".repeat(64)));
        fs::write(&orphan, &cipher).unwrap();
        q.confirm_baseline("fixture-binding".into()).unwrap();
        q.retry(&pending, 10).unwrap();
        drop(q);
        let mut reopened = Queue::open(app, "server-with-pinned-ca", "owner-a").unwrap();
        assert!(!orphan.exists());
        assert!(reopened.next_ready(14).is_none());
        let retry = reopened.next_ready(15).unwrap();
        assert_eq!(retry.observed_at, 10);
        assert!(retry.baseline);
        assert_eq!(retry.instance_id, item.instance_id);
        assert_eq!(reopened.bytes(&retry).unwrap(), item.data);
        assert!(reopened.discard_unbound_baseline().is_err());
        reopened.ack(&retry).unwrap();
        let reopened = Queue::open(app, "server-with-pinned-ca", "owner-a").unwrap();
        assert_eq!(reopened.remaining_capacity(), (MAX_PENDING, MAX_BYTES as usize));
        assert!(reopened.next_ready(15).is_none());
    }

    #[test]
    fn scope_and_device_credential_cannot_reuse_another_account_snapshot_or_hint() {
        let sandbox = Sandbox::new();
        let app = &sandbox.0;
        let mut a = Queue::open(app, "mock-a", "owner-a").unwrap();
        a.bind(app.join("fake-root"), false).unwrap();
        a.commit_scan(WatchIndex::default(), &[sample()], 1).unwrap();
        let b = Queue::open(app, "mock-a", "owner-b").unwrap();
        assert!(b.state.pending.is_empty());
        let c = Queue::open(app, "mock-b", "owner-a").unwrap();
        assert!(c.state.root.is_none());
        // 即使同一 Windows 用户把整个密文清单复制到了另一商衡账户，也不能透传旧票据。
        fs::copy(a.dir.join("queue.dpapi"), b.dir.join("queue.dpapi")).unwrap();
        assert!(Queue::open(app, "mock-a", "owner-b").is_err());
        let protected = a.blob_path(&a.state.pending[0].blob).unwrap();
        fs::copy(&protected, b.dir.join(protected.file_name().unwrap())).unwrap();
        fs::remove_file(b.dir.join("queue.dpapi")).unwrap();
        assert!(Queue::open(app, "mock-a", "owner-b").is_err());
        assert!(b.dir.join(protected.file_name().unwrap()).exists());
        remember_owner(app, "mock-a", "fake-token", "fixture-ids").unwrap();
        assert_eq!(remembered_owner(app, "mock-a", "fake-token").unwrap().as_deref(), Some("fixture-ids"));
        assert!(remembered_owner(app, "mock-a", "other-token").unwrap().is_none());
        assert!(remembered_owner(app, "mock-b", "fake-token").unwrap().is_none());
        a.discard_unbound_baseline().unwrap();
        assert!(a.state.root.is_none() && a.state.pending.is_empty());
    }

    #[test]
    fn migrate_from_preserves_binding_and_pending_blobs_across_namespace_change() {
        let sandbox = Sandbox::new();
        let app = &sandbox.0;
        let mut old_q = Queue::open(app, "legacy-origin-with-ca", "owner-a").unwrap();
        let bound_root = app.join("synthetic-folder");
        old_q.bind(bound_root.clone(), true).unwrap();
        let item = sample();
        old_q.commit_scan(WatchIndex::default(), std::slice::from_ref(&item), 42).unwrap();
        old_q.finish_baseline_scan().unwrap();
        old_q.confirm_baseline("binding-gen-1".into()).unwrap();
        drop(old_q);

        assert!(Queue::has_manifest(app, "legacy-origin-with-ca", "owner-a"));
        assert!(!Queue::has_manifest(app, "stable-origin-only", "owner-a"));

        let migrated = Queue::migrate_from(app, "legacy-origin-with-ca", "stable-origin-only", "owner-a").unwrap();
        assert_eq!(migrated.state().root.as_ref(), Some(&bound_root));
        assert_eq!(migrated.state().binding_id.as_deref(), Some("binding-gen-1"));
        assert_eq!(migrated.state().pending.len(), 1);
        assert_eq!(migrated.bytes(&migrated.state().pending[0]).unwrap(), item.data);

        let reopened = Queue::open(app, "stable-origin-only", "owner-a").unwrap();
        assert_eq!(reopened.state().root.as_ref(), Some(&bound_root));
        assert_eq!(reopened.state().pending.len(), 1);
    }
}
