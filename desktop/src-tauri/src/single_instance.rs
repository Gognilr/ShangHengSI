//! 单实例锁与已有主窗口唤起（V39-A-02）：
//! - 使用 Windows 命名互斥量 + 命名事件（零外部依赖，支持离线构建）；
//! - 重复启动时向已有实例发激活事件并优雅退出，由已有实例主进程拉起主窗口（即使最小化到托盘也能可靠唤起）。

use tauri::AppHandle;

#[cfg(windows)]
const MUTEX_NAME: &str = "Local\\com.shangheng.si.single_instance";
#[cfg(windows)]
const ACTIVATE_EVENT_NAME: &str = "Local\\com.shangheng.si.activate";

#[cfg(windows)]
fn to_wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

/// 持有单实例内核句柄，生命周期跟随主进程。
pub struct SingleInstanceGuard {
    #[cfg(windows)]
    mutex_handle: isize,
    #[cfg(windows)]
    event_handle: isize,
}

pub enum SingleInstanceOutcome {
    Primary(SingleInstanceGuard),
    AlreadyRunning,
}

/// 尝试获取单实例锁。
/// - 首个实例返回 `Primary(guard)`；
/// - 已有实例在运行时，触发激活事件通知其唤起主窗口，并返回 `AlreadyRunning`。
pub fn acquire() -> SingleInstanceOutcome {
    #[cfg(windows)]
    {
        use windows::core::PCWSTR;
        use windows::Win32::Foundation::{CloseHandle, GetLastError, ERROR_ALREADY_EXISTS};
        use windows::Win32::System::Threading::{CreateEventW, CreateMutexW, SetEvent};

        let mutex_w = to_wide(MUTEX_NAME);
        let event_w = to_wide(ACTIVATE_EVENT_NAME);

        unsafe {
            let Ok(mutex) = CreateMutexW(None, false, PCWSTR(mutex_w.as_ptr())) else {
                // 内核对象创建失败时不阻断应用启动
                return SingleInstanceOutcome::Primary(SingleInstanceGuard {
                    mutex_handle: 0,
                    event_handle: 0,
                });
            };
            let already_exists = GetLastError() == ERROR_ALREADY_EXISTS;

            let event = CreateEventW(None, false, false, PCWSTR(event_w.as_ptr())).ok();

            if already_exists {
                if let Some(ev) = event {
                    let _ = SetEvent(ev);
                    let _ = CloseHandle(ev);
                }
                let _ = CloseHandle(mutex);
                return SingleInstanceOutcome::AlreadyRunning;
            }

            return SingleInstanceOutcome::Primary(SingleInstanceGuard {
                mutex_handle: mutex.0 as isize,
                event_handle: event.map(|h| h.0 as isize).unwrap_or(0),
            });
        }
    }

    #[cfg(not(windows))]
    {
        SingleInstanceOutcome::Primary(SingleInstanceGuard {})
    }
}

impl SingleInstanceGuard {
    /// 启动后台等待线程：当重复启动的新进程触发激活事件时，立即唤起并聚焦已有主窗口。
    pub fn spawn_activation_listener(&self, app: AppHandle) {
        #[cfg(windows)]
        {
            let raw_event = self.event_handle;
            if raw_event == 0 {
                return;
            }
            std::thread::Builder::new()
                .name("si-single-instance".into())
                .spawn(move || {
                    use windows::Win32::Foundation::{HANDLE, WAIT_OBJECT_0};
                    use windows::Win32::System::Threading::{WaitForSingleObject, INFINITE};
                    let handle = HANDLE(raw_event as *mut core::ffi::c_void);
                    loop {
                        let status = unsafe { WaitForSingleObject(handle, INFINITE) };
                        if status == WAIT_OBJECT_0 {
                            crate::tray::show_main_window(&app);
                        } else {
                            break;
                        }
                    }
                })
                .ok();
        }
        #[cfg(not(windows))]
        {
            let _ = app;
        }
    }
}

#[cfg(windows)]
impl Drop for SingleInstanceGuard {
    fn drop(&mut self) {
        use windows::Win32::Foundation::{CloseHandle, HANDLE};
        unsafe {
            if self.event_handle != 0 {
                let _ = CloseHandle(HANDLE(self.event_handle as *mut core::ffi::c_void));
            }
            if self.mutex_handle != 0 {
                let _ = CloseHandle(HANDLE(self.mutex_handle as *mut core::ffi::c_void));
            }
        }
    }
}
