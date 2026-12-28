# 商衡 SI 远程协助 · 内网官方 CrossDesk Server 独立部署说明（SI-02B）

本目录提供方案 C 对应的独立内网官方信令服务部署包，锁定上游 `crossdesk-server@eb23af9d8d4a358a4befd5005108dc42de3e18a6`。

## 安全与隔离边界

1. **只跑信令本体与必要本地存储**：不包含 Coturn、自动更新器、管理后台、Web 远控端、公开统计与外部通知。
2. **强制零公网中继与零打洞**：`CROSSDESK_ICE_SERVERS` 显式设为 `"[]"`（留空会恢复上游公网默认值）；`signaling` 容器运行在 `internal: true` 内部网络，无公网出站能力。
3. **媒体流不经过服务端**：本服务仅在员工本机同意且商衡后端核准后，负责设备认证、一次性邀请（`once`）与连接协商；画面与获准输入仅在两台内网 Windows 电脑间加密 UDP 直传。
4. **不接触商衡主站敏感资源**：使用独立网络 `assist_internal` 与独立卷 `assist_signaling_data`，不挂载商衡数据库、原件卷、模型密钥或登录令牌，不共享任何主站凭据。
5. **双层限制接入**：Caddy 网关仅放行带受管标识头的 WSS 路径 `/ws/signal*`，阻断 `/admin*`、`/web*`、`/metrics*`、`/stats*`、`/update*` 与其余路径，同时移除 `Cookie` 与 `Authorization` 请求头；上线部署时应叠加内网防火墙策略仅允许办公内网受管主机访问本端口。

## 离线准备与证书挂载

1. **离线镜像/二进制准备（待用户授权联网拉取上游后执行）**：
   - 获取 `https://github.com/kunkundi/crossdesk-server` 提交 `eb23af9d8d4a358a4befd5005108dc42de3e18a6` 离线编译产物 `crossdesk-server-linux-amd64`，核对 SHA-256 后放入 `deploy/assist/vendor/`。
   - 离线构建信令镜像：
     ```powershell
     docker build -t shangheng-assist-crossdesk-server:eb23af9d -f deploy/assist/Dockerfile.server deploy/assist
     ```
2. **证书挂载约定**：
   - 将企业内网受信 CA 签发的站点证书与私钥放于宿主机受限目录（默认 `./certs/site.crt`、`./certs/site.key`，严禁提交到 Git 仓库）。
   - 复制 `deploy/assist/.env.example` 为 `deploy/assist/.env`，填写实际内网域名/IP、监听地址与证书路径。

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
