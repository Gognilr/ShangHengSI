// 在 Windows 正式发布时隐藏控制台窗口
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    #[cfg(feature = "enterprise-install")]
    if std::env::args_os().nth(1).as_deref() == Some(std::ffi::OsStr::new("--check-enterprise-default")) {
        // Only the packaged executable can attest to its compiled default. No Tauri or network.
        let valid = std::env::args_os().count() == 2
            && shangheng_si_desktop_lib::config::verify_enterprise_default();
        std::process::exit(if valid { 0 } else { 42 });
    }
    shangheng_si_desktop_lib::run();
}
