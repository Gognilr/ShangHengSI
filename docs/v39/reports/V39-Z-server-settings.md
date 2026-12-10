# V39-Z · Windows 服务器设置窗口修复

2026-12-10 · Codex。本机复现点击「服务器设置」后窗口只显示标题栏且不能关闭。Windows 上同步 WebView2 回调内创建新 WebView 会阻塞初始化。主界面命令改为异步，托盘事件将同一命令交给 Tauri 异步运行时。

* [异步建窗命令](../../../desktop/src-tauri/src/lib.rs#L337)及[托盘入口](../../../desktop/src-tauri/src/tray.rs#L130)。
* 本机 Windows 在未配置服务器和企业根证书的条件下，以实际 WebView2 界面分别从主界面和系统托盘打开设置。两个入口均连续两次显示地址字段、证书指纹状态及「核验指纹」「保存并切换」按钮，两次均用窗口关闭按钮关闭，关闭后确认窗口消失。
* 本机 `cargo build --offline --locked` 和 `cargo test --offline --locked --lib` 均退出 0，桌面库 41 项测试通过。复测用调试 EXE 的 SHA-256 为 `7f368a599e6d6c62c2fd80cd18fcda231bd601893258610dd7ead6238cd61b6e`。
* 本轮验证覆盖设置窗口生命周期，保存并切换服务器、企业连接及 NSIS 安装包另行验证。无新增产品决策。
