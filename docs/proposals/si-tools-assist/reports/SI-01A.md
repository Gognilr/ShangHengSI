# SI-01A 完成回执 · 匿名隔离与 PDF 服务

- **基线与分支**：基于 `main@1babff92`，独立开发分支 `feat/si-tools-assist`
- **提交范围**：仅提交 `toolbox/` 下 SI-01A 负责路径及本回执，未修改商衡主站任何文件，未触碰工作区既有未跟踪提案文件。

## 实际变更文件

- `toolbox/api/`：`app.py`、`jobs.py`、`limits.py`、`cleanup.py`、`spool_client.py`、`Dockerfile`、`requirements.txt`、`requirements-dev.txt`、`tests/test_toolbox_api.py`
- `toolbox/pdf/`：`adapter.py`、`settings.yml`、`entrypoint.sh`、`Dockerfile`、`vendor/.gitignore`、`tests/test_adapter.py`
- `toolbox/deploy/`：`compose.yml`、`Caddyfile`、`.env.example`、`README.md`

## 交给 SI-01B 的最终接口与部署约定

1. **静态目录与 API 前缀**
   - 静态产物目录固定为 `toolbox/web/dist/`（Compose 挂载至 Caddy `/srv/toolbox-web:ro`，SPA 回落 `/index.html`）。
   - 匿名 API 固定前缀：`/api/toolbox/v1`（同源转发，禁用代理缓冲落盘，响应统一 `Cache-Control: no-store`）。
2. **匿名短会话与任务凭据**
   - 首次调用 `GET /api/toolbox/v1/capabilities` 或 `POST /api/toolbox/v1/jobs` 自动签发同域 `HttpOnly` Cookie：`si_tb_sid`（默认 3600 秒，仅用于工具箱匿名归属，不读不发主站凭据）。
   - `POST /api/toolbox/v1/jobs` 返回 `job_id` 与一次性 `job_token`（前端仅存页面内存，切勿写入 URL / `localStorage`）。
   - 受保护端点（`POST /jobs/{id}/input`、`GET /jobs/{id}`、`GET /jobs/{id}/result`、`DELETE /jobs/{id}`）须同时携带 Cookie `si_tb_sid` 与请求头 `X-Toolbox-Job-Token`，任一不匹配一律返回 `404`。
3. **接口一览**
   - `GET /api/toolbox/v1/health`：返回 `status`、`pdf_available`、`cleanup_degraded`、`reason`。
   - `GET /api/toolbox/v1/capabilities`：返回 `service`（`pdf_available` 等）、`session`、12 项白名单 `operations` 及 `limits`（含 `pdf`、`cad`、`invoice` 三类上限，前端直接读取不另行硬编码）。
   - `POST /api/toolbox/v1/jobs`：请求体 `{"operation", "file_count", "total_bytes_estimate"}`，返回任务状态（`upload_ready` 或 `waiting` + `queue_position`）、`job_token` 与各阶段到期时间。
   - `POST /api/toolbox/v1/jobs/{id}/input`：`multipart/form-data`，字段 `files`（有序）、`params`（JSON 字符串）、可选 `password` / `owner_password`（仅内存中经 Unix Socket 一次性交付，不落盘）。
   - `GET /api/toolbox/v1/jobs/{id}`：状态流转 `waiting` → `upload_ready` → `processing` → `ready` → `cleaned`（终态含 `failed` / `cancelled` / `expired`）。就绪时返回 `result`（`output_mime`、`output_extension`、`output_bytes`、`input_bytes`、`page_count`，压缩另附 `compression_reduced`）。
   - `GET /api/toolbox/v1/jobs/{id}/result`：单次下载流，下载完成或断流立即销毁结果。
   - `DELETE /api/toolbox/v1/jobs/{id}`：取消处理或删除待取结果并立即清理。
4. **12 项白名单操作与主要参数**
   - `merge`、`rearrange`（`page_numbers`）、`remove_pages`（`page_numbers`）、`rotate`（`angle`: ±90/±180/±270）、`split_pages`（`page_numbers`）、`split_by_count`（`pages_per_file`）、`compress`（`optimize_level`: 1-9）、`watermark`（`watermark_type`: `text`/`image`、`watermark_text`、`font_size`、`rotation`、`opacity`、`color`）、`add_password`（表单 `password`）、`remove_password`（表单 `password`）、`pdf_to_img`（`image_format`: `png`/`jpeg`、`dpi`: 72-300）、`img_to_pdf`（`fit_option`）。
5. **主要错误分类（`{"error": {"code", "message"}}`）**
   - 隔离/状态：`job_not_found`(404)、`invalid_job_state`(409)、`result_not_ready`(409)
   - 限流/排队：`rate_limited`(429)、`session_busy`(429)、`ip_busy`(429)、`queue_full`(429)、`ip_bandwidth_exceeded`(429)、`pdf_service_unavailable`(503)
   - 文件/业务：`single_file_too_large`(413)、`batch_size_exceeded`(413)、`page_limit_exceeded`(413)、`image_pixels_exceeded`(413)、`image_total_pixels_exceeded`(413)、`unsupported_file`(400)、`signed_pdf_readonly`(422)、`encrypted_pdf_requires_decrypt`(422)、`wrong_password`、`output_size_exceeded`

## 验证结果

- **断网 Docker 测试**（`aireview-backend-test`，`--network none`）：`pytest -v /srv/toolbox/api/tests /srv/toolbox/pdf/tests` — **9 passed**（6.78s），覆盖：`/capabilities` 与隔离头、同 IP 双会话防串件、3 页+2 页合并与按每份 2 页拆分 ZIP 及下载即删、其余 10 项白名单操作、口令经真实 Unix Domain Socket 取走即焚且绝不落盘、错密即停、已签章 PDF 只读保护、超限拒收、取消/3 分钟过期自动清理、清理异常暂停接单（503）、适配器回环限制与超输出中止。
- **部署配置校验**：`docker compose -f toolbox/deploy/compose.yml config --quiet` 通过；`caddy:2.11.7 caddy adapt` 校验 `toolbox/deploy/Caddyfile` 通过。

## 未验项与遗留

1. **真实 Stirling-PDF v0.46.2 离线镜像构建与真容器回归**：按仓库“联网下载前需取得用户同意”规则，本次未擅自联网下载 `Stirling-PDF-0.46.2.jar` 与 `eclipse-temurin:21-jre-noble` 基础镜像；待用户授权联网下载离线 JAR 后，放入 `toolbox/pdf/vendor/Stirling-PDF-0.46.2.jar` 完成镜像构建并用同一组虚构 PDF 跑真实容器端到端复验（发布前不能以回环桩测试替代真引擎验证）。
2. **完整站点联调**：`toolbox/web/dist/` 由 SI-01B 产出后，再与本套 `compose.yml` + `Caddyfile` 联合验证。
