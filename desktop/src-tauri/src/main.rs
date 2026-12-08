// 在 Windows 正式发布时隐藏控制台窗口
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    shangheng_si_desktop_lib::run();
}
