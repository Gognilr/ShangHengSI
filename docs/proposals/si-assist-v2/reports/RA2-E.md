# RA2-E　远程协助二期接入与自审

2026-12-30，Codex 同会话开发及自审。基线 `9c6d492f`，功能提交 `f7bad2a5`，帧率修正和最终装配候选 `8019c95e`。回执单独提交。用户授权合入本地 main，保留人工验收。

**交付**　保留既有界面、单次确认、在场员工同意、状态条、收回和内网直连。默认仅查看主屏。双方须有 0.2.1-ra2 组件，按本次申请选择屏幕、操作和五项权限。只看可另申请系统声音。复用 CrossDesk Windows 缓冲、光标、输入、复制及文件承诺、拖放、WASAPI 回环、显示恢复和原版帧率表（30、60、120、144 为目标值），沿用 MiniRTC、原信令及 libyuv。WinMM 适配音频设备。系统声音需 Windows 20348+，麦克风转发需员工端已有 VB-Audio Virtual Cable，不装驱动。

**复验**　以下同名日志和退出码在 `desktop/assist/runtime/.ra2-02/ra2-enable-9c6d492f/`，未改动的检查复用本轮结果。

| 检查 | 实测及退出码 |
|---|---|
| Docker `pytest -q -p no:cacheprovider --tb=short` | `before` 双屏操作与文件申请返回 409，退出 1。改后 `tests/test_assist.py` 与 `/srv/desktop/assist/tests/test_assist_component.py` 共 13 通过，含单次凭据篡改、禁用项与降权，`after` 退出 0 |
| `npm --offline --prefix frontend run build` 和 `node --test --test-name-pattern="管理员按双方\|管理员从列表选屏" frontend/tests/online-users-browser.cjs` | `frontend1`、`invite` 均 0，两个虚构场景通过 |
| `cargo test --offline --locked --manifest-path desktop/src-tauri/Cargo.toml --lib -- assist::tests:: assist::component::tests::` | `shell1` 15 通过，退出 0。最终组件探针随包复验 |
| `clipboard-offline.ps1`、同一程序 `--media` 和 `--multi` | `adapters`、`media`、`multi`、焦点修正后 `multi-final` 均 0。虚构文件、模拟设备和自建窗口，未操作真实设备 |
| 本机锁定库增量编译、`build-enterprise.ps1 -IsolatedAssistTest -RequireAssistBuilt` | 首次原版整文件链接、SDK 头文件各退出 1，剔除常驻监听及驱动安装并补齐定义后 `inc1`、`final-link`、`package` 退出 0。自审按原版替换不支持的 24 帧，`rates-link.ps1`、`rates-package-command.json` 对应退出 0。解包、组件缺失、越权及过期启动、员工窗口通过。错误来源探针按预期退出 42，正确来源退出 0 |

**实物**　同级 `ra2-10/enable-8019c95e/private-receipt.json` 记录全部摘要及隔离来源。组件 SHA-256 `ff22dd20d223167fa4988140d767b12c495f357fdaba8befae25fcac5f96927f`，未签发安装包 `67865233775fe6bf0275ff8ee32187b68d054da1f48512d0efa58add7047365f`。组件与解包件一致，桌面壳、信令、清单和协议摘要已核。仅限本机回环，不分发。

**待验**　干净账户首登仍待验。隔离数据不代表真实双端。内网首帧、输入和双向拖放、实体多屏与 DPI 恢复、实际帧率、音频设备、真实时长和网络观测仍需现场验收。按用户要求未动旧 34 项，未跑全仓。
