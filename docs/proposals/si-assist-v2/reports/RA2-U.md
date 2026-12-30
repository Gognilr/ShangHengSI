# RA2-U　Windows 正式装配与自动更新

2026-12-30，Codex 开发及自审。用户要求提交并推送，服务器升级另交发布方。基线 `b8e27309`，客户端 `3.2612.16` 代码 `cd769e99`，后续仅补说明与回执。未改主站、员工授权、原生协议和签名算法。

**交付**　[正式打包](../../../../desktop/ENTERPRISE.md) 使用 `-UpdateChannel`，复用企业默认值与原有签名更新。只有通过解包自检的更新版才使用主站接受的文件名。手动版仍禁用更新，文件名带 `-MANUAL-`。源码清单保留等待装配，构建时从本地 `desktop/assist/runtime/release/` 读取固定实物，核对上游、组件和信令，重建包内清单与配置。Linux 信令不入 Windows 包。

**本机验证**　PowerShell 7.7，日志及同名 `.exit` 在 `.codex-tmp/RA2-U-b8e27309/`。`$p` 为 `desktop/assist/runtime/.ra2-02/ra2-10` 的绝对路径。均用虚构公钥、测试公开根和自建窗口。

| 输入 | 结果 |
|---|---|
| `python -B desktop/assist/validator.py --require-built`，下行同输入改前运行 | 模板未装配退出 2，原脚本缺少更新选项退出 1。新脚本去掉隔离选项，用测试材料走正式入口拒绝出包，`reject-fixtures` 退出 1，符合预期 |
| `pwsh -NoProfile -File desktop/scripts/build-enterprise.ps1 -UpdateChannel -IsolatedAssistTest -ServerUrl https://127.0.0.1:8444 -SiteCaPath "$p/test-ca.crt" -UpdaterPublicKeyPath "$p/test-public.pem" -TauriCli "$p/cli/node_modules/.bin/tauri.cmd" -SevenZip "C:\Program Files\xmake\winenv\bin\7z.exe" -OutDir "$p/ra2-u-cd769e99"` | 退出 0。解包默认来源错误 42、正确 0，更新及组件探针 0，缺件时普通配置仍 0、更新包探针 42。9 项库测试及 1 项实包测试通过，含签名篡改拒绝、忙态延后、员工窗口、两模式、屏幕、五项附加能力、越权与过期拒绝 |
| `cargo test --locked --offline --release --manifest-path desktop/src-tauri/Cargo.toml --target x86_64-pc-windows-msvc --features enterprise-install --lib -- enterprise_feature_disables_app_updates_flag config::enterprise_url::` | 已删除工作树的旧缓存引用失效，首次 101。切到 `desktop/src-tauri/target/ra2-package` 同输入两项通过，`manual-new` 退出 0 |

**实物**　`$p/ra2-u-cd769e99/private-receipt.json` 记录全摘要及 `isolated-test-only`、`updates_disabled=false`、`ready`。隔离安装包 SHA-256 `ae95744ea70f85dc5ccc630cad319fe640104efe31c5f025fe281c9efba9ebe3`，组件 `ff22dd20d223167fa4988140d767b12c495f357fdaba8befae25fcac5f96927f`，信令 `9823fcafb9d446ed6c6c0e381a0d94b97edbf6cb4c0b41bc43c34ba669175b3b`。

**待验**　测试包禁止发布。正式内网地址和证书出包、签发、全新账户登录、从在用版本更新及真实双端验收交发布方。未部署、未跑整仓、未动旧 34 项。
