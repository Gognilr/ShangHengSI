# SI-02B 完成回执 · CrossDesk 组件与内网信令

- **基线与分支**：基于 `feat/si-tools-assist@0dd3ec8f`（上游 `main@1babff92`）
- **提交范围**：仅提交 `desktop/assist/`、`deploy/assist/` 及本回执；未触碰 `backend/`、`frontend/`、`desktop/src-tauri/`、`desktop/scripts/`、主站 `deploy/` 文件及工作区既有未跟踪提案文件。

## 实际变更文件与交付位置

- `desktop/assist/`（原生组件清单、协议、离线配置模板与校验器）：
  - `manifest.json`：锁定方案 C 三个上游固定提交（CrossDesk `545db6a8`、MiniRTC `6b7ea04c`、CrossDesk Server `eb23af9d`）、随包路径（`resources/assist/`）、普通用户无服务进程模型、待机零行为、全部禁止项与 SI-02A 时限对齐。当前 `build_status="pending_offline_build"`，未伪造占位程序。
  - `protocol.json`：定义桌面壳与 `shangheng-assist-agent.exe` 的 `stdio` NDJSON 契约（`--mode probe` / `--mode session`、`start_session` / `downgrade_mode` / `sync_lease` / `stop_session` 指令与 `probe_result` / `connecting` / `connected` / `mode_changed` / `capture_degraded` / `uac_or_locked` / `screen_changed` / `error` / `stopped` 事件、退出码 0/10–15）；明确一次性邀请密文仅走 `stdin` JSON，严禁进入命令行、环境变量、WebView、文件或日志。
  - `config.template.json`：离线运行时配置模板（固定内网 `wss://`、企业 CA 路径与强制证书校验、显式 `ice_servers: []`、私有网段白名单、关闭 UPnP/STUN/TURN/中继/打洞/旧端降级/文件/剪贴板/远程命令/音频/录屏/更新/遥测）。
  - `validator.py`：纯 Python 标准库零外网校验器（支持 `--require-built`），用于校验清单、配置合规性、协议载荷及 `runtime/` 二进制 SHA-256（未构建时严格返回 `component_unavailable`）。
  - `upstream/PATCHES.md`、`upstream/build-offline.ps1`、`runtime/.gitignore`、`README.md`：逐点上游裁剪索引、离线编译产物装配脚本与交接说明。
  - `tests/test_assist_component.py`：代表性单测。
- `deploy/assist/`（独立内网官方信令服务部署包）：
  - `compose.yml`：按 `crossdesk-server@eb23af9d` 裁剪，仅保留 `gateway`（`caddy:2.11.7`）与断外网 `signaling`（`assist_internal` 设为 `internal: true`）及独立本地卷 `assist_signaling_data`；显式设置 `CROSSDESK_ICE_SERVERS="[]"`，关闭后台、Web 远控、公开统计、更新检查、遥测与 Coturn，不接触商衡主站数据库、原件卷、密钥或登录令牌。
  - `Caddyfile`：关闭 `auto_https` 与 `admin off`，显式 `403` 拦截 `/admin*`、`/web*`、`/metrics*`、`/stats*`、`/api/stats*`、`/update*`，仅放行携带受管组件请求头 `X-ShangHeng-Assist-Client` 的 `/ws/signal*` WebSocket 升级并剥离 `Cookie`/`Authorization`。
  - `.env.example`（仅虚构占位值）、`Dockerfile.server`、`vendor/.gitignore`、`README.md`、`tests/test_deploy_assist.py`。

## 交给 SI-02C 的接口与装配约定

1. **随包目录**：`desktop/assist/runtime/` 内经 `validator.py --require-built` 校验的二进制与由 `config.template.json` 生成的 `assist-runtime-config.json` 打包至 Tauri `resources/assist/`。
2. **可用性上报**：桌面壳读取 `manifest.json` 并在本地校验/执行 `--mode probe`（无联网无采集）；在 `build_status != "ready"` 或二进制缺失/校验失败时，向 SI-02A `POST /api/v1/assist/presence` 如实上报 `component_ready=false`，不影响原主站功能。
3. **受管生命周期**：待机不启动会话子进程；仅在员工本机原生弹窗同意、SI-02A 核准且状态条可见后，以 `--mode session --config <assist-runtime-config.json>` 启动子进程并经 `stdin` 发送 `start_session`；每 5 秒同步 `sync_lease`，收回控制即发 `downgrade_mode`，任一终止条件即发 `stop_session` 并关闭 `stdin`。

## 验证结果

- 断网 Docker 单元测试（`aireview-backend-test`，`--network none`）：`pytest -v /srv/desktop/assist/tests /srv/deploy/assist/tests` — **7 passed**（0.71s）。
- 断网 Docker 清单与配置校验：`python /srv/desktop/assist/validator.py` — 退出码 0，`manifest_ok=true`、`config_ok=true`，未构建状态下准确输出 `runtime_availability.available=false`（`component_unavailable`）。
- 部署配置校验：`docker compose -f deploy/assist/compose.yml config --quiet` 通过；`caddy:2.11.7 caddy adapt --config /etc/caddy/Caddyfile` 通过。

## 未验事项与待授权外部下载清单

按仓库安全规范，本次未擅自联网拉取上游源码或镜像。需在用户明确授权后，于隔离构建环境获取以下固定提交完成离线编译与镜像构建，并在同一候选的 SI-Z 一轮验收中完成双机真机协助与抓包（`pktmon`/Wireshark）：

1. `https://github.com/kunkundi/crossdesk` @ `545db6a8cc44bacee61cafe74e55b479e78885a1`（按 `desktop/assist/upstream/PATCHES.md` 编译 `shangheng-assist-agent.exe`）
2. `https://github.com/kunkundi/minirtc` @ `6b7ea04c2f2de679970b514b7fea739253d271d6`（按 `PATCHES.md` 编译 `minirtc.dll` 及 MSVC 运行库）
3. `https://github.com/kunkundi/crossdesk-server` @ `eb23af9d8d4a358a4befd5005108dc42de3e18a6`（编译离线 `crossdesk-server-linux-amd64` 放入 `deploy/assist/vendor/` 并构建信令镜像）
