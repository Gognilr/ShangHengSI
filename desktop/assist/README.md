# 商衡 SI 远程协助原生组件契约与装配（SI-02B）

本目录定义商衡 Windows 桌面端（SI-02C）与方案 C 受管 CrossDesk 原生组件之间的固定接口、离线配置边界、随包路径与构建装配流程。

## 目录结构

- `manifest.json`：锁定上游版本（CrossDesk `545db6a8`、MiniRTC `6b7ea04c`、CrossDesk Server `eb23af9d`）、随包路径、产物 SHA-256 与功能禁用清单。
- `protocol.json`：商衡 Tauri 桌面壳与 `shangheng-assist-agent.exe` 之间的 `stdio` NDJSON 协议契约（一次性邀请密文仅走 `stdin` JSON，严禁进入命令行、环境变量、WebView、文件或日志）。
- `config.template.json`：离线运行时配置模板（固定内网 `wss://`、企业受信 CA、显式空 ICE 列表 `[]`、私有内网 CIDR 白名单、关闭全部外联与非授权功能）。
- `validator.py`：零外网、纯 Python 标准库校验器，用于核对清单、配置合规性及 `runtime/` 二进制 SHA-256。
- `upstream/PATCHES.md`：三个上游仓库的逐点裁剪说明。
- `upstream/build-offline.ps1`：离线编译产物装配与 SHA-256 回填脚本（脚本本身不联网）。
- `runtime/`：离线编译产物放置目录（二进制不进 Git）。

## 交给 SI-02C（桌面壳与企业包）的接入约定

1. **随包路径**：打包阶段将 `desktop/assist/runtime/` 内经校验的文件与由 `config.template.json` 实例化生成的 `assist-runtime-config.json` 收入 Tauri `resources/assist/` 目录。
2. **可用性上报**：桌面壳启动及定期向 SI-02A `POST /api/v1/assist/presence` 报到前，应检查 `resources/assist/shangheng-assist-agent.exe` 与 `manifest.json` 的可用状态并可执行 `--mode probe`（纯离线，不联网不采集）。当 `manifest.build_status != "ready"` 或二进制缺失/校验失败时，必须如实上报 `component_ready=false`（管理端将显示“组件不可用”），且不影响商衡主站登录、审查与发票打印功能。
3. **获准后建连**：
   - 待机期间不启动会话子进程、不连接官方信令、不采集、不监听。
   - 仅当员工在商衡原生确认窗接受邀请、选定屏幕且 SI-02A 返回核准结果、员工端状态条已显示后，壳进程再以 `--mode session --config <assist-runtime-config.json>` 启动子进程，并经 `stdin` 写入 `start_session` 指令。
4. **续期、降权与停止**：
   - 每 5 秒将 SI-02A `POST /api/v1/assist/sessions/{id}/heartbeat` 结果经 `sync_lease` 同步给子进程；员工在状态条点击“收回控制”时立即发 `downgrade_mode`（`granted_mode="view_only"`），先本机生效再上报后端。
   - 任一停止条件触发（员工/管理员结束、锁屏/UAC/换屏、续期失联 15s、空闲超时、30m 上限、壳退出）时发送 `stop_session` 并关闭 `stdin`，子进程须立即停采集停输入清帧并退出。

## 离线构建前提（待用户授权联网获取上游源码）

按仓库安全规范，本任务未擅自联网下载上游源码。需在用户确认同意后，于隔离构建环境拉取以下 3 个固定提交：

1. `https://github.com/kunkundi/crossdesk` @ `545db6a8cc44bacee61cafe74e55b479e78885a1`
2. `https://github.com/kunkundi/minirtc` @ `6b7ea04c2f2de679970b514b7fea739253d271d6`
3. `https://github.com/kunkundi/crossdesk-server` @ `eb23af9d8d4a358a4befd5005108dc42de3e18a6`

按 `upstream/PATCHES.md` 完成裁剪编译后，运行 `upstream/build-offline.ps1 -ArtifactsDir <输出目录> -UpdateManifest` 完成装配与校验。
