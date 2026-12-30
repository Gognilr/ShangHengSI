// 在 Windows 正式发布时隐藏控制台窗口
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    #[cfg(feature = "enterprise-defaults")]
    if let Some(arg) = std::env::args_os().nth(1) {
        // 只走解包自检，不启动 WebView、更新请求或远程会话。
        let update_bundle = arg == "--check-update-bundle";
        if update_bundle || arg == "--check-enterprise-default" {
            use shangheng_si_desktop_lib::config;
            let valid = std::env::args_os().count() == 2
                && config::verify_enterprise_default()
                && (!update_bundle || config::verify_update_bundle());
            std::process::exit(if valid { 0 } else { 42 });
        }
    }
    shangheng_si_desktop_lib::run();
}
