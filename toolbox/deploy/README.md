# 商衡 SI 匿名工具箱 · 独立离线部署说明

本目录（`toolbox/deploy/`）完全独立于商衡主站 `deploy/`，优先部署在独立内网 VM（推荐 2 vCPU、6 GiB 内存，其中服务与 1 GiB 临时内存盘合计不超过 4 GiB）。

## 目录与交接约定

- 静态页面根目录：固定挂载 `toolbox/web/dist` 到 Caddy 容器 `/srv/toolbox-web`（由前端卡构建）。旧静态包默认调用 `GET /api/toolbox/v1/capabilities`（`api_version=1`，仅暴露原 12 项），TB2-04 新静态包通过 `?api_version=2` 与新版 API 同步切换，确保旧包在过渡期不暴露未适配的操作。
- 匿名 API 前缀：同源 `/api/toolbox/v1/*`，仅转发到内部 `api:8000`。
- PDF 断网容器：`network_mode: none`，固定 `Stirling-PDF v0.46.2`，与 `api` 仅通过 1 GiB `tmpfs` 内存盘 `/spool`（`in/work/ready/ipc`）与 `/spool/ipc/secret.sock` 交互。
- 后续引擎扩展片段挂接约定（共守同一 1 GiB `toolbox_spool` 总预算，不得各自重复领取 1 GiB）：
  - **TB2-02 Office 引擎**：新增 `toolbox/deploy/compose.office.yml` 片段，声明 `network_mode: none`、`read_only: true`、同组 `gid=10001`、挂载 `toolbox_spool:/spool` 并仅消费 `/spool/office/{in,work,ready}` 与心跳 `/spool/office/office-worker.alive`；启用时设置 `TOOLBOX_OFFICE_ENABLED=1` 并通过 `docker compose -f toolbox/deploy/compose.yml -f toolbox/deploy/compose.office.yml up -d` 启动。
  - **TB2-03 识别与文档输出引擎**：新增 `toolbox/deploy/compose.ocr.yml` 片段，声明 `network_mode: none`、`read_only: true`、同组 `gid=10001`、挂载 `toolbox_spool:/spool` 并仅消费 `/spool/ocr/{in,work,ready}` 与心跳 `/spool/ocr/ocr-worker.alive`；启用时设置 `TOOLBOX_OCR_ENABLED=1` 并叠加 `-f toolbox/deploy/compose.ocr.yml` 启动。
  - 未启用扩展片段时，仅启动 `toolbox/deploy/compose.yml` 即可完整运行第一批 PDF 办公与本机工具，未装引擎不会在 `/capabilities` 宣告可用。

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
