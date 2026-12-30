# 商衡 SI 远程协助 · 内网官方 CrossDesk Server 独立部署说明（SI-02B）

本目录提供方案 C 对应的独立内网官方信令服务部署包，锁定上游 `crossdesk-server@eb23af9d8d4a358a4befd5005108dc42de3e18a6`。

## 安全与隔离边界

1. **只跑信令本体与必要本地存储**：不包含 Coturn、自动更新器、管理后台、Web 远控端、公开统计与外部通知。
2. **强制零公网中继与零打洞**：`CROSSDESK_ICE_SERVERS` 显式设为 `"[]"`（留空会恢复上游公网默认值）；`signaling` 容器运行在 `internal: true` 内部网络，无公网出站能力。
3. **媒体流不经过服务端**：本服务仅在员工本机同意且商衡后端核准后，负责设备认证、一次性邀请（`once`）与连接协商；画面与获准输入仅在两台内网 Windows 电脑间加密 UDP 直传。
4. **不接触商衡主站敏感资源**：使用独立网络 `assist_internal` 与独立卷 `assist_signaling_data`，不挂载商衡数据库、原件卷、模型密钥或登录令牌，不共享任何主站凭据。
5. **双层限制接入**：Caddy 网关仅放行带受管标识头的 WSS 路径 `/ws/signal*`，阻断 `/admin*`、`/web*`、`/metrics*`、`/stats*`、`/update*` 与其余路径，同时移除 `Cookie` 与 `Authorization` 请求头；上线部署时应叠加内网防火墙策略仅允许办公内网受管主机访问本端口。

## 离线准备与证书挂载

1. **离线镜像与二进制准备**：
   - 按下节编译 `crossdesk-server-linux-amd64`。装配阶段另行核准版本及 SHA-256 后放入 `deploy/assist/vendor/`。RA2-02 不覆盖原件、不启动部署栈。
   - 离线构建信令镜像：
     ```powershell
     docker build -t shangheng-assist-crossdesk-server:eb23af9d -f deploy/assist/Dockerfile.server deploy/assist
     ```
2. **证书挂载约定**：
   - 将企业内网受信 CA 签发的站点证书与私钥放于宿主机受限目录（默认 `./certs/site.crt`、`./certs/site.key`，严禁提交到 Git 仓库）。
   - 复制 `deploy/assist/.env.example` 为 `deploy/assist/.env`，填写实际内网域名/IP、监听地址与证书路径。

## RA2-02 信令离线重建和本机验证

使用本地 CrossDesk Server 锁定检出。仅在一次性容器内复制、编译。原工程的 `build-server-clean.sh` 用 `--ldflags=-static`，另一个历史脚本曾就地改副本的 xmake.lua。本次沿用前者，保持上游文件不变。原构建机的 Alpine 构建镜像标签已删除，已从该构建的 BuildKit 记录恢复 Linux amd64 清单、配置及三层，按各自 SHA-256 核验。镜像内为 xmake 3.0.9、GCC 15.2.0、musl 1.2.6。不要用浮动镜像替代。

本次隔离工作目录为 `desktop/assist/runtime/.ra2-02`，不入库。若构建镜像缺失，用该目录的 `builder.tar` 离线导入（SHA-256 `6feecb0fdfde5a2431879666ddcc081561d596d493d93f232484b56752bb306d`）。在 `server/source/repo.tar` 保留以本机 xmake-repo 提交 `91168dbc70d644308c06e9660c40babc594f7a69` 执行 `git archive --format=tar` 导出的配方。将原 `xmake-cache-alpine/.xmake/cache/packages/2612` 中的七个归档按文件名放到 `server/packages/`。文件名及实测摘要见 [server-inputs.lock](server-inputs.lock)。只挂本地输入，确认不用联网安装。xmake 会在输出中显示原下载 URL，容器只有回环接口。

```powershell
$si = (Resolve-Path deploy/assist).Path
$src = 'E:\GitHub\商衡SI-assist-sources\crossdesk_server-eb23af9d'
$work = (Resolve-Path desktop/assist/runtime/.ra2-02/server).Path
$out = (New-Item -ItemType Directory -Path "$work\rebuild-$([guid]::NewGuid())").FullName
$image = 'sha256:d077a88897d1d880948465b4a1ec0ca0f0d786c9888fe1db21721990e3f019f3'
docker run --pull=never --network none --rm -v "$work\source:/offline/source:ro" -v "$work\packages:/offline/packages:ro" -v "${out}:/out" -v "${src}:/upstream:ro" -v "${si}:/si:ro" $image sh /si/build-server.sh
if ($LASTEXITCODE) { throw '离线编译或上游测试未通过' }
pwsh -NoProfile -File "$si\tests\once-loopback.ps1" -Server "$out\crossdesk-server-linux-amd64"
```

- [构建入口](build-server.sh) 核对八个输入，从隔离容器移除与 ninja 参数不兼容的 samurai，使用本地包编译信令和原版协商、TURN 凭据、在线状态、传输管理四项测试。全部成功后导出静态 ELF 并打印实际摘要。TURN 单测不启动中继。
- [回环验证](tests/once-loopback.mjs) 还需本机 `node:24.14.1-slim`。测试容器使用普通用户、只读根、临时证书与临时库，严格验证 TLS，不发布端口。只连同一容器内新启动的信令，使用 Node 自带 WebSocket 和临时 Ed25519 设备身份。检查单次签发、按代撤销并查状态、新邀、消费回执与双方标识。没有使用企业设备、密钥或用户桌面。此测试不经过 Caddy、Windows 宿主、商衡授权和媒体通道。
- 上游根 LICENSE 为 LGPL v3 文本。静态依赖包括 OpenSSL 3.3.2、SQLite 3.49.0、spdlog 1.14.1、nlohmann/json 3.11.3、带原版补丁的 Asio 1.32.0 和 websocketpp 0.8.2，Ninja 仅用于构建。交付前保留各自版权、许可文本、对应源码及原版依赖配方和补丁，核实静态分发材料。跨平台构建与分发审查分开记录。

## RA2-10 隔离网关实测

Windows 测试包和信令分开交付。候选信令为 RA2-02 的 `server/final/crossdesk-server-linux-amd64`，SHA-256 `9823fcafb9d446ed6c6c0e381a0d94b97edbf6cb4c0b41bc43c34ba669175b3b`。它不进入 Windows 包，本次未替换 vendor 实物、构建部署镜像或启动 Compose。

本机从已缓存的 `caddy:2.11.7` 提取 `/usr/bin/caddy` 到下述 `$e\caddy`。只运行原版 C++ 临时设备握手用例的网关路径。Caddy 与官方信令同在 `--network none` 容器，只有回环，未映射宿主端口。网关读取本树 Caddyfile，将内部服务名 `signaling` 指向容器回环。测试客户端使用 NSIS 实包解出的 WSS 地址、路径和受管头。Connection 按完整的 upgrade 令牌匹配，大小写不影响升级。受管头 `ShangHeng-Assist-Managed/0.1` 沿用原值，独立于壳协议 2。

```powershell
$base = (Resolve-Path desktop/assist/runtime/.ra2-02).Path
$e = Join-Path $base 'ra2-10'
node desktop/assist/tests/pairing-loopback.mjs "$base\ra2-03\final\pairing-loopback.exe" "$base\server\final\crossdesk-server-linux-amd64" "$e\caddy" "$e\pkg1\verify\resources\assist\assist-runtime-config.json"
```

两跳均使用隔离容器新生成的临时证书，内层校验名为 `signaling`。未使用包内测试根做在线握手。现场需核对站点根、内层根、证书名称及可读权限。当前 Caddy 内层默认校验名 `api.crossdesk.cn`，实际反代目标为内部服务 `signaling:9090`。网关头只用于筛选请求，不能替代设备授权。主站 Compose 默认 `APP_WORKERS=1`，后端镜像直接启动默认两个 worker。一次邀请在单个进程内存中交接，跨进程或进程重启不会续接。未验证现场进程和网络拓扑。

## 启停与独立停用

```powershell
# 校验配置语法
docker compose -f deploy/assist/compose.yml config --quiet

# 启动独立内网信令服务
docker compose -f deploy/assist/compose.yml --env-file deploy/assist/.env up -d

# 查看状态
docker compose -f deploy/assist/compose.yml ps

# 独立停用（不影响商衡主站审查、登录、发票与匿名工具箱）
docker compose -f deploy/assist/compose.yml down
```
