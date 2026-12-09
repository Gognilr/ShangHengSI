//! Windows 虚构临时目录：真实固定盘扫描 → DPAPI 队列 → 重启补交。
//! 无真实 OA、设备令牌和原始票据；服务端授权和回执另由 Docker API 用例覆盖。
use crate::queue::Queue;
use crate::watcher::{scan, validate_root};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::os::windows::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::thread::sleep;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

struct Temp(PathBuf);
impl Drop for Temp {
    fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); }
}

fn rescan(q: &mut Queue, root: &Path, now: i64, baseline: bool) {
    let mut next = q.state().watch.clone();
    let mut items = Vec::new();
    let outcome = scan(root, true, baseline, &mut next, |item| { items.push(item); Ok(()) }).unwrap();
    q.commit_scan(next, &items, now).unwrap();
    if baseline && outcome.baseline_complete { q.finish_baseline_scan().unwrap(); }
}

#[test]
fn locked_file_restarts_offline_and_confirmed_receipt_does_not_requeue() {
    let nonce = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
    let t = Temp(std::env::temp_dir().join(format!("shsi-i04-{}-{nonce}", std::process::id())));
    let app = t.0.join("private");
    let input = t.0.join("inbox");
    fs::create_dir_all(&input).unwrap();
    let root = validate_root(&input).unwrap();
    let bytes = b"<fixture>This is synthetic and not an invoice.</fixture>";
    let now = 1_800_000_000;
    let open = || Queue::open(&app, "fixture-server", "fixture-user").unwrap();
    let mut q = open();
    q.bind(root.clone(), true).unwrap();
    rescan(&mut q, &root, now, true);
    assert!(q.state().baseline_ready);
    q.confirm_baseline("00000000-0000-4000-8000-000000000001".into()).unwrap();
    let name = root.join("fixture.xml");
    let mut writing = OpenOptions::new().create_new(true).write(true).share_mode(0).open(&name).unwrap();
    writing.write_all(&bytes[..12]).unwrap();
    rescan(&mut q, &root, now + 1, false);
    sleep(Duration::from_millis(850));
    rescan(&mut q, &root, now + 2, false);
    assert!(q.state().pending.is_empty(), "文件仍被独占写入，不能读取半成品");
    writing.write_all(&bytes[12..]).unwrap();
    writing.sync_all().unwrap();
    drop(writing);
    for n in 0..4 {
        rescan(&mut q, &root, now + 3 + n, false);
        if !q.state().pending.is_empty() { break; }
        sleep(Duration::from_millis(850));
    }
    assert_eq!(q.state().pending.len(), 1);
    let accepted_id = q.state().pending[0].instance_id.clone();
    fs::remove_file(&name).unwrap();
    drop(q); // 未联网，进程退出；源文件删除后只能靠持久化密文补交。
    let mut q = open();
    rescan(&mut q, &root, now + 10, false);
    let pending = q.next_ready(now + 10).unwrap();
    assert_eq!(&q.bytes(&pending).unwrap()[..], bytes);
    assert!(!pending.baseline);
    assert_eq!(pending.instance_id, accepted_id);
    q.retry(&pending, now + 10).unwrap();
    drop(q); // 模拟发送未拿到回执，不能确认或改变来源身份。
    let mut q = open();
    assert!(q.next_ready(now + 10).is_none());
    let pending = q.next_ready(now + 86_400).unwrap();
    assert_eq!(pending.instance_id, accepted_id);
    assert_eq!(&q.bytes(&pending).unwrap()[..], bytes);
    q.ack(&pending).unwrap();
    drop(q);
    let mut q = open();
    rescan(&mut q, &root, now + 86_401, false);
    assert!(q.state().pending.is_empty());
    assert_eq!(fs::read_dir(&root).unwrap().count(), 0, "监听目录不得写入内部缓存");
}
