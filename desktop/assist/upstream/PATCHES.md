# CrossDesk / MiniRTC / CrossDesk Server 上游受控裁剪索引（SI-02B）

本文档记录方案 C 所锁定的三个上游仓库提交及其必须落实的受控裁剪点。
按商衡 SI 仓库安全规则，**未获用户明确授权前不联网拉取上游源码**；待获准后在隔离构建环境按本清单应用裁剪并产出离线二进制，再将摘要回填至 `desktop/assist/manifest.json`。

## 1. 锁定上游版本

| 组件 | 上游仓库 | 固定提交 |
|---|---|---|
| CrossDesk 客户端 | `https://github.com/kunkundi/crossdesk` | `545db6a8cc44bacee61cafe74e55b479e78885a1` |
| MiniRTC 传输库 | `https://github.com/kunkundi/minirtc` | `6b7ea04c2f2de679970b514b7fea739253d271d6` |
| CrossDesk Server | `https://github.com/kunkundi/crossdesk-server` | `eb23af9d8d4a358a4befd5005108dc42de3e18a6` |

## 2. CrossDesk 客户端裁剪点（`crossdesk@545db6a8`）

1. **移除公网默认地址与切服入口**
   - 位置：`apps/desktop/src/config_center/config_center.h`（L294–L319）
   - 要求：清空所有公网默认信令/中继地址；禁止读取或保存手填服务器地址；只从企业包固化的 `assist-runtime-config.json` 与 `start_session` 载荷读取唯一内网 `wss://` 地址与受信企业 CA 路径；强制开启 TLS 证书校验。
2. **彻底移除版本检查与外联探测**
   - 位置：`apps/desktop/src/version_checker/version_checker.cpp`（L190–L233）、`apps/desktop/src/config_center/config_center.h`（L319 `roughtime_enabled_`）
   - 要求：编译期与运行期双禁用版本检查、自动更新、外部 NTP/roughtime 校时、遥测、诊断与崩溃上报，确保进程生命周期内零公网 DNS/TCP/UDP 尝试。
3. **无常驻 UI 与待机零行为**
   - 要求：以普通用户权限（`asInvoker`）独立子进程 `shangheng-assist-agent.exe` 启动，不安装 Windows 服务、不注册开机自启、不创建托盘图标或独立登录窗。
   - `--mode probe` 仅返回组件版本与本机显示器列表元数据（编号、分辨率、缩放比例、主屏标记），不联网、不截屏、不生成缩略图、不监听端口。
   - `--mode session` 启动后阻塞读取 `stdin` NDJSON；在收到合法 `start_session` 指令且员工端确认状态条已显示前，不连接官方信令、不初始化采集与输入模块；`stdin` 关闭（EOF）时立即停止并退出（退出码 15）。
4. **移除非必要远控能力与强制员工优先权**
   - 禁用无人值守、固定密码登录、自动重连、远程命令和录屏。剪贴板、文件、系统声音、麦克风、显示调整默认关闭，按本次授权分别启用。仅查看可单独批准系统声音。
   - 构建直接引用锁定版 Windows 复制、文件承诺、落点、WASAPI 进程回环、显示查询调整、私有文件和恢复模块。剪贴板与 DPI 两个源文件只提取所需原函数，排除监听、驱动安装。WinMM 适配本机输入输出，不引入原版 SDL 主循环。
   - 员工端（`role=target`）输入注入层强约束：
     - `granted_mode=view_only` 时直接丢弃一切远端键鼠事件；
     - 收到 `downgrade_mode` 指令后，先在本地输入通道原子置为只看并立即生效，再向壳回报 `mode_changed`；
     - 禁止任何对端指令隐藏状态条、禁用本机键鼠输入或操作确认/结束窗口。
5. **Windows 获准屏幕、高分屏缩放与安全桌面约束**
   - 只为管理员申请、员工接受且服务端核准的屏幕建立流。沿用原版 CaptureDib、光标、键鼠库及 libyuv。计划内调整暂停输入和采集，核对设备和新模式再重建映射。未知变化清帧停采并上报 `screen_changed`。
   - 2K/4K 或低配机输出码流等比缩放至 1080p（或降级 720p），保持原桌面分辨率与物理坐标映射；若坐标映射校验异常，立即降级为 `view_only` 并上报 `capture_degraded`。
   - 检测到 UAC 安全桌面、锁屏或切换用户（`OpenInputDesktop` 切换/会话锁屏）时，立即清空最后一帧、停止采集与输入并上报 `uac_or_locked` 退出（退出码 14）；不提权操作安全桌面。
6. **结束与资源释放**
   - 收到 `stop_session`、续期返回 `should_stop=true`、续期失联达到 15 秒 时：立即停采集、停输入、清空画面缓冲、若存在未消费的一次性官方邀请则匹配代次撤销并等候成功回执和后续查空、关闭所有 socket 并上报 `stopped`。

## 3. MiniRTC 网络策略收紧点（`minirtc@6b7ea04c`）

1. **ICE 候选与传输限制**
   - 位置：`src/ice/ice_agent.cpp`（L350–L434）
   - 要求：
     - 强制忽略任何非空外部 STUN/TURN 列表，结合配置 `ice_servers: []` 仅收集本地 `host` 候选；
     - 严格过滤 `host` 候选地址：只允许属于 `allowed_cidrs` 且匹配商衡核准的 `local_expected_ip` / `peer_expected_ip` 的内网地址；
     - 彻底关闭 UPnP 端口映射、`srflx`/`prflx` 公网打洞、中继转发（TURN relay）与旧版协议降级；
     - 仅在获准两台内网电脑之间执行本地连通性检查与加密 UDP 直传；直连不通时直接失败退出（退出码 13），禁止回退中继或公网探测。

2. **信令 WSS 自定义企业 CA 与受管握手头（`minirtc@6b7ea04c`）**
   - 位置：`src/ws/ws_client.cpp`（L891–L995）
   - 要求：支持从 `trusted_ca_pem_path` 加载独立企业 CA PEM 证书进行 TLS 校验，并在 WebSocket 握手请求中附加 `X-ShangHeng-Assist-Client` 受管标识头；静态库 + 静态 CRT（`MT`）链接进单二进制 `shangheng-assist-agent.exe`。

## 4. CrossDesk Server 内网部署配置点（`crossdesk-server@eb23af9d`）

1. **单次邀请与撤销复用**
   - 参考：`src/signal_negotiation.cpp`（L1300–L1396，含 `once` 模式 L1340–L1391）。
   - 官方 `once` 模式默认有效期 10 分钟；商衡不在信令层放宽时长，而是由受管组件与商衡后端强制 20 秒建连窗口，超时或取消立即调用官方撤销逻辑。
2. **显式空 ICE 列表**
   - 参考：`docs/DEPLOYMENT.md`（L85–L99）。
   - 必须在 `deploy/assist/compose.yml` 中显式设置 `CROSSDESK_ICE_SERVERS="[]"`（留空会恢复上游默认公网地址）。
3. **关闭后台、Web 控制端、公开统计与 Coturn / Updater**
   - 参考：`compose.yaml`（L50–L87）、`docs/NATIVE.md`（L61–L70）、`docs/DEPLOYMENT.md`（L160–L172）、`docs/UPDATES.md`（L19–L25）。
   - 仅部署信令服务本体与必要本地存储；不部署 Coturn、升级程序、管理后台、Web 控制端和公开统计接口；通过前置 Caddy TLS 仅放行受管桌面组件 WSS 路径并校验受管标识头。
