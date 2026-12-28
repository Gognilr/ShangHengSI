# SI-02A 完成回执 · 协助授权、在线设备与审计

- **基线与分支**：基于 `feat/si-tools-assist@80aa7189`（上游 `main@1babff92`）
- **提交范围**：仅提交 `backend/app/assist/`、`backend/app/main.py`、`backend/app/security/csrf.py`、`backend/app/db/models.py`、`backend/app/db/alembic/versions/0088_remote_assist.py`、`backend/tests/test_assist.py`、`backend/tests/test_migrations.py` 及本回执；未触碰 `app/assistant/`、`toolbox/`、`frontend/`、`desktop/`、`deploy/` 及工作区既有未跟踪提案文件。

## 实际变更文件

- `backend/app/assist/`：
  - `__init__.py`、`schemas.py`（请求/响应模型与枚举约束）、`notify.py`（进程内按 `device_session_id` 的有界长轮询唤醒器，等待期间不持有数据库连接）
  - `service.py`（`sys_admin ∩ sys.accounts` 交集校验、不顺延登录的 `touch=False` 设备令牌校验、在线登记与状态切换、30 秒原生确认令牌签发与单次消费、会话状态机与惰性超时结算、幂等结束与审计记录）
  - `router.py`（`/api/v1/assist/*` 路由定义）
- `backend/app/main.py`：在 `build_api_router()` 下挂载 `app.assist.router`。
- `backend/app/security/csrf.py`：对纯 Bearer 设备令牌接口（`/assist/presence`、`/assist/device/confirm`、`/assist/sessions/{id}/decision`、`/assist/sessions/{id}/heartbeat`）及带 Bearer 头的 `/assist/sessions/{id}/end` 豁免 Cookie CSRF；管理员发起 `POST /api/v1/assist/sessions` 与 Cookie 撤回仍严格校验 CSRF。
- `backend/app/db/models.py`、`backend/app/db/alembic/versions/0088_remote_assist.py`：新增 `assist_presences` 与 `assist_sessions` 表及 CHECK 约束（迁移版本 `0088`，`down_revision = "0087"`）。
- `backend/tests/test_assist.py`、`backend/tests/test_migrations.py`：代表性鉴权/流转/可控时钟测试与 0088 迁移升级/约束/回滚测试。

## 交付接口与交接契约（供 SI-02B / SI-02C 使用）

统一前缀 `/api/v1/assist`，错误体沿用 `{"code", "message"}`。

| 接口 | 鉴权方式 | 作用与关键规则 |
|---|---|---|
| `POST /presence` | Bearer 设备令牌（`touch=False`） | Rust 后台报到（建议 20s，60s 过期，不顺延登录），支持 `wait_seconds` (`0..25`) 有界长轮询，等待期释放 DB 连接。返回 `pending_invite`、`active_session`、`recent_ended`。实例变化/换 IP/锁屏即终止旧会话 |
| `POST /device/confirm` | Bearer 设备令牌（`touch=False`） | 管理员原生端对本次发起签发 30s 一次性 `confirm_token`（库中仅存 SHA-256，绑定 `target_device_session_id`/`requested_mode`/`reason_category`/`instance_id`），令牌不暴露设备凭据给 WebView2 |
| `GET /devices` | Cookie 登录 + `sys_admin ∩ sys.accounts` | 按 `username`（模糊）或 `ip`（完整 IP）筛选在线设备，返回 `device_session_id`、`assist_status`（`available`/`busy`/`locked`/`component_unavailable`/`offline`）、`unavailable_reason`、`can_assist` |
| `POST /sessions` | Cookie + CSRF + `sys_admin ∩ sys.accounts` + 绑定 Windows 设备 + 原生 `confirm_token` | 管理员发起邀请，创建 `pending` 会话（60s 有效），拒绝对自己发起、任一方忙碌、目标离线/锁屏/组件不可用 |
| `GET /sessions/{id}` | Cookie 或 Bearer（仅参与者，非本人 404） | 惰性结算超时与权限/设备有效性后返回当前会话状态 |
| `POST /sessions/{id}/decision` | Bearer 设备令牌（仅目标设备） | 员工决定 `reject` / `view_only` / `control` + 必填 `screen_id`；`requested_mode=view_only` 时拒收 `control`（422 `ASSIST_MODE_EXCEEDS_REQUEST`）；过期/已关闭返回 409 `ASSIST_INVITE_CLOSED` 不复活；同意后 `accepted` 并设 20s 建连窗与 30m 总上限 |
| `POST /sessions/{id}/heartbeat` | Bearer 设备令牌（双端原生端，`touch=False`） | 上报 `state=connecting|connected`（`connected` 推进为 `active`）、员工可传 `downgrade_to_view_only=true` 立即降权为 `view_only`、锁屏立即终止。返回 `granted_mode`、`remaining_seconds`、`should_stop`、`end_reason`（5s 续期，15s 失联断开） |
| `POST /sessions/{id}/end` | Bearer 设备令牌或 Cookie+CSRF（仅参与者） | 管理员撤回或双端主动结束；幂等，重复结束返回 `already_ended=true` 且只写一次审计 |
| `GET /audit` | Cookie 登录 + `sys.audit` | 按会话分页查询协助记录；同时所有关键事件均已通过 `audit.service.record` 同事务写入 `audit_logs`（`action`：`assist_invite`/`assist_cancel`/`assist_reject`/`assist_accept`/`assist_connect`/`assist_downgrade`/`assist_end`，`target_type="assist_session"`），复用 `/api/v1/admin/audit-logs` |

**主要错误码**：`ASSIST_FORBIDDEN`（403 缺内置 `sys_admin` 或 `sys.accounts`）、`ASSIST_DESKTOP_REQUIRED`（403 非绑定桌面会话）、`ASSIST_NATIVE_CONFIRM_REQUIRED`（403 缺失/无效原生确认）、`ASSIST_SELF_TARGET` / `ASSIST_ADMIN_BUSY` / `ASSIST_TARGET_OFFLINE` / `ASSIST_TARGET_LOCKED` / `ASSIST_TARGET_BUSY` / `ASSIST_TARGET_UNAVAILABLE` / `ASSIST_INVITE_CLOSED` / `ASSIST_DEVICE_CHANGED` / `ASSIST_IP_CHANGED`（409）、`ASSIST_MODE_EXCEEDS_REQUEST` / `ASSIST_SCREEN_REQUIRED`（422）。

## 验证结果

- `docker run ... pytest -q tests/test_assist.py tests/test_migrations.py -k "test_assist or test_models_match_migration or test_0088"`：**6 passed**（覆盖交集鉴权、网页/伪造确认拦截、报到不延长登录、用户名与 IP 筛选、完整状态流转、权限不越界、降权为只看、幂等结束与审计查询、可控时钟下 60s/20s/15s/30m 超时与换 IP/撤权失效，以及 ORM 与 0088 迁移零差异和升降级）。
- `docker run ... pytest -q tests/test_auth.py`：**30 passed**（原认证、设备会话与 CSRF 零回归）。

## 未验项与交接说明

- **本任务无开发遗留缺口**；后端接口与迁移已就绪。
- 与 Rust 桌面壳、CrossDesk 原生组件及两台 Windows 真机的端到端联调与抓包验证，按计划在 SI-02B、SI-02C 与 SI-Z 阶段完成。
