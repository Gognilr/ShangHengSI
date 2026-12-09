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
    pub previous_binding_id: Option<String>,
    pub notify_cursor: Option<String>,
}

impl Default for QueueState {
    fn default() -> Self {
        Self {
            root: None, recursive: true, enabled: false, watch: WatchIndex::default(),
            pending: vec![], baseline_ready: false, baseline_bound: false,
            binding_id: None, previous_binding_id: None, notify_cursor: None,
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
fn seal(tag: &str, data: &[u8]) -> Result<Vec<u8>, String> {
    let mut buf = Vec::with_capacity(tag.len() + data.len());
    buf.extend_from_slice(tag.as_bytes());
    buf.extend_from_slice(data);
    crate::cred::dpapi_protect(&buf).map_err(|_| IO_ERROR.to_owned())
}

#[cfg(windows)]
fn open_sealed(tag: &str, data: &[u8]) -> Result<Vec<u8>, String> {
    let mut clear = crate::cred::dpapi_unprotect(data).map_err(|_| BAD_STATE.to_owned())?;
    if !clear.starts_with(tag.as_bytes()) { return Err(BAD_STATE.into()); }
    clear.drain(..tag.len());
    Ok(clear)
}

#[cfg(not(windows))]
fn seal(_: &str, _: &[u8]) -> Result<Vec<u8>, String> {
    Err("离线发票夹仅在 Windows 正式客户端启用".into())
}

#[cfg(not(windows))]
fn open_sealed(_: &str, _: &[u8]) -> Result<Vec<u8>, String> {
    Err("离线发票夹仅在 Windows 正式客户端启用".into())
}

fn bounded(path: &Path, limit: usize) -> Result<Vec<u8>, String> {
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

fn atomic_cipher(path: &Path, cipher: &[u8]) -> Result<(), String> {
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
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => QueueState::default(),
            Err(_) => return Err(IO_ERROR.into()),
        };
        let q = Self { dir, scope, state };
        q.validate()?;
        q.gc()?;
        Ok(q)
    }

    pub fn state(&self) -> &QueueState { &self.state }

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
        let n = QueueState { previous_binding_id: self.state.previous_binding_id.clone(), ..QueueState::default() };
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
            root: Some(root), recursive, enabled: true,
            previous_binding_id: self.state.binding_id.clone().or_else(|| self.state.previous_binding_id.clone()),
            ..QueueState::default()
        };
        self.persist(next)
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
