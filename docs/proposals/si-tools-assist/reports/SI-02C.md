# SI-02C 完成回执 · 商衡桌面接入与企业包

- **基线与分支**：基于 `feat/si-tools-assist@4464547e`（上游 `main@1babff92`）
- **提交范围**：仅提交 `desktop/src-tauri/`、`desktop/scripts/build-enterprise.ps1`、`desktop/ENTERPRISE.md`、`frontend/src/api/assist.ts`、`frontend/src/platform/`、`frontend/src/components/ops/OnlineUsersPanel.vue`、`frontend/src/components/DesktopUpdateNotice.vue`、`frontend/src/views/settings/Data.vue`、`frontend/src/utils/labels.ts` 及本回执；未触碰 `backend/`、`toolbox/`、`frontend/src/components/invoice/`、`desktop/assist/`、`deploy/assist/` 及工作区既有未跟踪提案文件。

## 实际变更文件与交付位置

- **Rust 桌面原生远程协助子系统**（`desktop/src-tauri/src/assist/`）：
  - `component.rs`：按 `desktop/assist/manifest.json` 离线校验随包 `resources/assist/`（`build_status == "ready"`、SHA-256 与离线 `--mode probe`），未构建或缺失时如实返回 `available=false` 且不影响主站；按 `protocol.json` 管理 `shangheng-assist-agent.exe --mode session` 的 `stdio` NDJSON 双向通道（`start_session` / `downgrade_mode` / `sync_lease` / `stop_session`），一次性邀请上下文仅走 `stdin` JSON，绝不进命令行、环境变量、WebView、文件或日志。
  - `native_ui.rs`：纯 Windows 原生 Win32 界面（不依赖 WebView2，主窗口隐藏或二级销毁仍可收件）：员工确认弹窗（管理员/设备/IP/原因/权限、60 秒倒计时、显示器编号与分辨率下拉、无缩略图、拒绝/仅允许查看/允许查看和操作按钮、仅申请查看时隐藏控制按钮、关窗/Esc/超时均自动拒绝、不记住同意）、顶置持续状态条（显示协助人、权限、屏幕、剩余时间、收回控制、结束协助，对端不可隐藏）、5 分钟空闲后 30 秒确认弹窗，以及显示器枚举与锁屏/UAC 安全桌面检测（`OpenInputDesktop`）。
  - `mod.rs`：托盘后台有界长轮询 `POST /api/v1/assist/presence`（20 秒一轮、不顺延登录）、员工弹窗决策上报、5 秒续期心跳、15 秒失联断开、本机先降权再通知对端、退出/注销/切服/锁屏立即停机；向 WebView 仅暴露管理员最小类型化命令（`desktop_assist_status`、`desktop_assist_confirm_invite`、`desktop_assist_end_session`），不向 WebView 暴露设备令牌或员工决策入口。
- **桌面壳接入与企业包更新停用**：
  - `desktop/src-tauri/src/session.rs`：新增同源严格验签 WinHTTP 端点 `assist_request`（白名单 `/api/v1/assist/*`，校验 UUID 防路径注入）。
  - `desktop/src-tauri/src/lib.rs`、`build.rs`、`tray.rs`、`Cargo.toml`：注册协助运行态与最小命令白名单；退出/注销/切换服务器时立即 `stop_all`；在 `enterprise-install` 特性下置 `DesktopAppInfo.updatesDisabled=true`，隐藏托盘「检查更新」、停用后台自动巡检并拒绝在线更新命令。
- **前端管理端与审计接入**：
  - `frontend/src/api/assist.ts`：封装 SI-02A 接口与原因/状态/权限/结束原因中文映射。
  - `frontend/src/platform/{contracts,desktop,web,index}.ts`：新增最小 `PlatformAssist` 契约，Web 端零远控调用路径并明确提示仅 Windows 桌面端可用。
  - `frontend/src/components/ops/OnlineUsersPanel.vue`：保留原在线人数、终端筛选与下线能力，新增「可协助」卡片与筛选胶囊、支持姓名/用户名/内网 IP 搜索、展示每台 Windows 电脑协助状态与不可用原因、多机须在终端抽屉手选、发起弹窗默认「仅查看」并先取本机原生 `confirm_token`、顶部展示等待回应倒计时/撤回与协助状态条。
  - `frontend/src/views/settings/Data.vue`、`frontend/src/utils/labels.ts`：复用 `sys.audit` 展示「远程协助记录」分页表格与审计动作/对象中文标签。
  - `frontend/src/components/DesktopUpdateNotice.vue`：检测到企业包 `updatesDisabled=true` 时停止检查并不渲染更新提醒。
- **企业打包与离线装配**：
  - `desktop/src-tauri/tauri.conf.json`、`desktop/scripts/build-enterprise.ps1`、`desktop/ENTERPRISE.md`：随包纳入 `resources/assist/manifest.json`；企业打包脚本支持 `-AssistSignalingUrl`、`-AssistAllowedCidrs`、`-AssistRuntimeDir`、`-WebView2InstallerPath`、`-RequireAssistBuilt`，在仓库外生成 `assist-runtime-config.json` 并校验组件 SHA-256，汇总 `updates_disabled=true` 与组件状态/摘要写入 `private-receipt.json`。

## 统一验收候选与验证结果（真实与模拟范围）

- **已验证（本候选仓库内实测）**：
  - Rust 默认特性单元测试：`cargo test --manifest-path desktop/src-tauri/Cargo.toml --lib` — **52 passed**（含 `assist::component` 未构建降级与协议序列化、`assist::tests` 运行态与标签测试）。
  - Rust 企业特性单元测试：`cargo test --manifest-path desktop/src-tauri/Cargo.toml --features enterprise-install --lib assist` — **5 passed**（含 `enterprise_feature_disables_app_updates_flag` 验证企业包停用更新标志）。
  - 前端类型检查与生产构建：`npm --prefix frontend run build`（`vue-tsc --noEmit && vite build`）— **通过**。
  - 前端样式规范检查：`pytest -q tests/test_frontend_style.py` — **1 passed**（零硬编码十六进制色，遵守「衡线」令牌规范）。
  - 后端与组件回归（Docker）：`pytest -q tests/test_assist.py /srv/desktop/assist/tests /srv/deploy/assist/tests` — **11 passed**（覆盖发起、拒绝/同意、权限不越界、降权、幂等结束、超时与审计）。
  - 企业打包脚本静态语法检查：`build-enterprise.ps1` PowerShell AST 解析通过（`PS1_SYNTAX_OK`）。
- **未验事项与待现场项（如实留待 SI-Z 与现场验收，未用模拟代签）**：
  1. SI-02B 上游固定提交（CrossDesk `545db6a8` / MiniRTC `6b7ea04c` / CrossDesk Server `eb23af9d`）仍处 `pending_offline_build`（待用户授权联网在隔离构建机离线编译并回填 SHA-256）。当前桌面壳如实上报 `component_ready=false`，主站功能不受影响。
  2. 完成上述离线编译与 WebView2 离线包准备后，需运行 `desktop/scripts/build-enterprise.ps1 -RequireAssistBuilt ...` 产出实包，在两台内网 Windows 电脑上执行双机实测（发起→拒绝→重邀同意→操作空白文档→收回控制→结束）并同步 `pktmon`/Wireshark 抓包验证零外联。
  3. 匿名工具箱（SI-01A/SI-01B）的真 Stirling-PDF v0.46.2 离线 JAR 联调与 CAD 纸样 100 mm 校尺亦留待同一候选现场验收。
