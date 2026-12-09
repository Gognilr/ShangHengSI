//! 桌面更新的短时停机握手；仅一个已验证的 main 窗口能就当前随机挑战回应一次。
use std::sync::{atomic::{AtomicBool, Ordering},mpsc,Mutex};
use std::time::Duration;

pub(crate) const DEFER: &str = "已推迟更新：请打开商衡主窗口，结束录音或文件传输、保存编辑，并关闭其他商衡窗口后重试。";
pub(crate) const QUEUE: &str = "已推迟更新：发票夹或本机文件操作仍在进行，或无法确认离线队列已安全落盘。";

#[derive(Default)]
pub(crate) struct Gate {
    pub(crate) serial: Mutex<()>,
    pub(crate) saving: Mutex<()>,
    quiescing: AtomicBool,
    request: Mutex<Option<(String,mpsc::Sender<bool>)>>,
}

impl Gate {
    pub(crate) fn frozen(&self)->bool { self.quiescing.load(Ordering::Acquire) }

    pub(crate) fn ack(&self,nonce:&str,ready:bool)->Result<(),String>{
        let mut slot=self.request.lock().map_err(|_|DEFER)?;
        if !slot.as_ref().is_some_and(|(expected,_)|expected==nonce){return Err(DEFER.into())}
        let (_,send)=slot.take().ok_or(DEFER)?;
        send.send(ready).map_err(|_|DEFER.to_string())
    }

    // 失败（含不响应/窗口刷新/数据落盘失败）无条件解除该次冻结。成功只在拉起程序后才退出。
    pub(crate) fn quiesce<T>(&self,nonce:&str,timeout:Duration,ask:impl FnOnce()->Result<(),String>,
        resume:impl FnOnce(),proceed:impl FnOnce()->Result<T,String>)->Result<T,String>{
        if self.quiescing.compare_exchange(false,true,Ordering::AcqRel,Ordering::Acquire).is_err(){return Err(DEFER.into())}
        let result=(||{
            let (sender,recv)=mpsc::channel();
            *self.request.lock().map_err(|_|DEFER)?=Some((nonce.to_string(),sender));
            ask()?;
            if recv.recv_timeout(timeout)!=Ok(true){return Err(DEFER.into())}
            proceed()
        })();
        if let Ok(mut slot)=self.request.lock(){*slot=None}
        if result.is_err(){self.quiescing.store(false,Ordering::Release);resume()}
        result
    }
}

#[cfg(windows)]
pub(crate) fn nonce()->Result<String,String>{
    // 使用 Windows 系统随机源。不以可推测的时间戳/固定字符串代替单次回执挑战。
    #[link(name="bcrypt")]
    extern "system" {fn BCryptGenRandom(h:*mut std::ffi::c_void,buf:*mut u8,len:u32,flags:u32)->i32;}
    let mut bytes=[0u8;16];
    if unsafe{BCryptGenRandom(std::ptr::null_mut(),bytes.as_mut_ptr(),16,2)}<0{return Err(DEFER.into())}
    Ok(hex::encode(bytes))
}
#[cfg(not(windows))]
pub(crate) fn nonce()->Result<String,String>{Err("仅正式 Windows 客户端支持安装更新".into())}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;
    #[test]
    fn only_current_idle_ack_and_durable_checkpoint_can_reach_fake_launch(){
        for scenario in ["busy","missing","wrong","queue","good"] {
            let gate=Gate::default();let launched=Cell::new(false);let thawed=Cell::new(false);
            let result=gate.quiesce("one-time-challenge",Duration::from_millis(5),||{
                match scenario {
                    "missing"=>Ok(()),
                    "wrong"=>{assert!(gate.ack("old-attempt",true).is_err());Ok(())},
                    _=>{gate.ack("one-time-challenge",scenario!="busy")?;
                        assert!(gate.ack("one-time-challenge",true).is_err());Ok(())}
                }
            },||thawed.set(true),||{
                if scenario=="queue"{return Err(QUEUE.into())}
                launched.set(true); Ok(())
            });
            assert_eq!(result.is_ok(),scenario=="good");
            assert_eq!(launched.get(),scenario=="good");
            assert_eq!(thawed.get(),scenario!="good");
            assert_eq!(gate.frozen(),scenario=="good");
        }
    }
}
