# RA2-Z　独立复核回执

2026-12-30，未参与开发的独立 Codex，`feat/si-assist-v2`。**复核完成，候选未通过。** 受检提交 `f865d697fb2c9b45fda1480ef8d5fbb8f5379129`，开工和全量结束时树干净。后续回执提交仅含报告、计划状态和问题表。无产品改动或改后复验。

**退回来源卡**　[RA2Q-24 至 27](../open_questions.md) 列出位置、触发条件和最小复验。05/04 在首帧显示后、接通回执前中断，可能误报未共享或未获准。06/08 多窗口争用同一还原热键，注册失败无提示。03/05 本机失联先报结束时，原因可能记为连接失败。三项来自源码，未做现场复现。

**整仓一次**　按[工程规范](../../../ENGINEERING.md) 挂整仓至 `/srv`，Docker Python 3.12、`aireview-db:dev`，在 `/srv/backend` 执行 `pytest -q`，退出 **1**。4,586 项中 3,008 通过、1,550 失败、24 错误、4 跳过，1 警告。协助 6、迁移 21、样式和脚本各 1 通过。我在启动前漏核模型文件。缺 6 个 NER 文件直接导致 1,508 失败及 24 错误，另缺 2 个向量模型文件。按 SI-Z 分组和混合缓存筛出的 38 个可比节点中，14 个停在 NER，24 个另有失败。其余 18 个失败待归因。缺历史逐项日志，不能确认同因，未重跑或豁免。

| 独立核对 | 命令、结果和复用依据 |
|---|---|
| 管理端与[原稿](../页面对照册.html) | 38 张原稿摘要相符，核对各卡等尺寸图。[10](RA2-06/10-restored.png) 为还原后，[24](RA2-08/24-multi.png) 分窗取图，未验任务栏。`6a7c2425` 后前端无差异，[08](RA2-08.md) 的 `npm --prefix frontend run build` 和浏览器 3 项均退出 0。 |
| 宿主与原生窗 | 指定包内组件，`cargo test --offline --locked --manifest-path desktop/src-tauri/Cargo.toml --lib assist` 默认及加 `--features enterprise-install` 均 14 过、3 忽略、退出 0。另核 [10](RA2-10.md) 员工窗、[09](RA2-09.md) 媒体窗及本次 `--exact assist::native_ui::window::tests::clipboard_permissions --ignored --test-threads=1`，均退出 0。 |
| 受管程序 | 断网 pytest 补 `test_manifest_pins_upstream_and_blocks_idle_activity`，1 过、退出 0。`frame-offline.ps1 -Build … -ViewerDirectory …` 首次临时目录报 D8018（cl 2、脚本 1），恢复默认临时目录后退出 0。虚构帧和自建窗口共 19 图与原输出同摘要。 |
| 信令与装配 | [三份源码及 gitlink](../CONTRACT.md) 相符。09 重链后组件源码、`eb53f2d1` 后 Windows 构建输入、`1c0afa11` 后网关逻辑未变。[实包摘要](RA2-10/SHA256SUMS) 29/29、资源 17/17 相符。重链、解包自检、Caddy 双 TLS 回环签发、撤销查空和重邀消费均退出 0。 |

**权限和停点**　管理员须有 `sys_admin`、`sys.accounts` 和有效设备。员工本机同意、状态条可见后才可采集。协议 2 每台单屏仅查看，多目标分会话。控制、剪贴板与传输、多屏、音频和系统显示调整仅核隔离适配范围，实际启用后置。内网 WSS 与直连限制已核源码。测试包未签发，需预装 WebView2。双机登录与托盘、真实首帧和网络观测、持续操作跨 30 分钟、空闲与主动终止、重邀、一管两端、扩展屏和跨 DPI、分发材料及人工验收待核。到此停止。

**本机证据**　`desktop/assist/runtime/.ra2-02/ra2-z-f865d697/` 内有 `commands.txt`、日志及退出码、`outcomes.csv`、`comparison.txt`、`reuse.log`、`windows.csv` 和 `SHA256SUMS`。全量日志 SHA-256 为 `57faed3e5bc240781de2ff27c32b882e9852e7b653ebcd12f3649206291956a6`。
