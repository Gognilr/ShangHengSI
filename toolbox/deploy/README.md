# 商衡 SI 匿名工具箱 · 独立离线部署说明

本目录（`toolbox/deploy/`）完全独立于商衡主站 `deploy/`，优先部署在独立内网 VM（推荐 2 vCPU、6 GiB 内存，其中服务与 1 GiB 临时内存盘合计不超过 4 GiB）。

## 目录与交接约定

- 静态页面根目录：固定挂载 `toolbox/web/dist` 到 Caddy 容器 `/srv/toolbox-web`（由 SI-01B 构建）。
- 匿名 API 前缀：同源 `/api/toolbox/v1/*`，仅转发到内部 `api:8000`。
- PDF 断网容器：`network_mode: none`，固定 `Stirling-PDF v0.46.2`，与 `api` 仅通过 1 GiB `tmpfs` 内存盘 `/spool` 与 `/spool/ipc/secret.sock` 交互。

## 离线准备与启动

1. 在获准联网的离线构建机准备 `Stirling-PDF v0.46.2` 最小 JAR，放置到 `toolbox/pdf/vendor/Stirling-PDF-0.46.2.jar` 并核对 SHA-256。
2. 准备内网站点证书，放入 `toolbox/deploy/certs/site.crt` 与 `site.key`。
3. 复制环境变量并修改内网域名与绑定 IP：
   ```powershell
   copy toolbox\deploy\.env.example toolbox\deploy\.env
   ```
4. 构建并启动：
   ```powershell
   docker compose -f toolbox/deploy/compose.yml up -d --build
   docker compose -f toolbox/deploy/compose.yml ps
   ```

## 独立停用

停止匿名工具箱不影响商衡主站任何审查、登录或发票功能：

```powershell
docker compose -f toolbox/deploy/compose.yml down
```

仅停用内网 PDF 处理（保留前端本机 CAD 看图与本机发票打印）：

```powershell
docker compose -f toolbox/deploy/compose.yml stop pdf
```
