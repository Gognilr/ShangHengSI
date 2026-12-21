# V3.2612.13 详细技术设计：运维管理增强

本设计面向执行者直接落地，涵盖 4 个任务包（`V3261213-01` ~ `V3261213-04`）。所有时间数据库存 UTC，接口与界面按 `Asia/Shanghai` 展示；金额汇总严格用 `Decimal`（`ROUND_HALF_UP`）；日志严禁输出正文、文件名或敏感路径。

---

## 1. 公共基础设施：图片安全存储与 180 天清理（随 `V3261213-01` 落地）

### 1.1 统一图片存储模块 `backend/app/files/image_store.py`
供「管理员通知附图」与「用户反馈截图」共同复用，严禁两套重复实现。

- **允许格式与上限**：
  - 仅允许 `PNG`、`JPEG`、`WebP`（严格拒绝 `SVG`、`GIF` 及任意非图片文件，防 XSS 与畸形包）。
  - 单张大小上限：`5 * 1024 * 1024` 字节（5 MiB）；单条记录最多 `5` 张图片。
  - 最大像素防炸弹校验：设置 `Image.MAX_IMAGE_PIXELS = 25_000_000`，单边超过 `4096px` 时按比例等比缩放至 `<= 4096px`。
- **安全重编码（剥离 EXIF）**：
  - 使用 `Pillow` 打开校验真实格式 → `ImageOps.exif_transpose` 修正方向 → 转为 `RGB`/`RGBA` → 重新编码保存为 `WEBP`（`quality=85`）或 `PNG`（无 EXIF/元数据残留）。
- **落盘路径**：
  - 复用 `get_settings().files_dir`（业务文件卷），路径规范：
    - 通知附图：`{files_dir}/announcements/{announcement_id}/{image_id}.webp`
    - 反馈截图：`{files_dir}/feedbacks/{feedback_id}/{image_id}.webp`
  - 写入使用临时文件 + `os.replace` 原子落盘；数据库只存相对路径（如 `announcements/{id}/{img_id}.webp`），读取时校验路径不逃逸 `files_dir`。
- **流式下载响应头**：
  - `Content-Type`: 实际编码后的 `image/webp`（或 `image/png`）
  - `Content-Disposition`: `inline`
  - `X-Content-Type-Options`: `nosniff`
  - `Cache-Control`: `private, max-age=3600`

### 1.2 180 天自动清理（接入 `backend/app/backup/retention.py`）
- 通知附图与反馈截图表均带 `expires_at: TIMESTAMPTZ`（写入时设为 `now + timedelta(days=180)`）。
- 在 `retention.py` 的定时清理入口中新增独立辅助函数 `cleanup_expired_ops_images(db, now)`：
  - **注意**：即使管理员把 5 个业务保留期层全设为永久（`0`），图片 180 天清理也应独立触发（或每日凌晨 03:30 随定时巡检执行一次，不依赖 `any(_days(db, layer))`）。
  - 每次最多清理 500 条 `expires_at <= now` 的 `AdminAnnouncementImage` 和 `UserFeedbackImage` 记录：先安全删除磁盘文件（文件已不存在不报错），再删除数据库图片行；文字记录（`AdminAnnouncement` / `UserFeedback`）保留，前端看到 `image_count_expired` 或无图时自然展示即可。

---

## 2. `V3261213-01`：管理员通知附图与已读统计

### 2.1 数据库迁移 `0081_announcement_images.py`
新增表 `admin_announcement_images`：
- `id`: `Uuid`, PK, default `uuid.uuid4`
- `announcement_id`: `Uuid`, FK `admin_announcements.id` (`ON DELETE CASCADE`), `nullable=False`, index
- `sort_order`: `SmallInteger`, `nullable=False`, default `0`
- `content_type`: `String(40)`, `nullable=False`
- `size_bytes`: `Integer`, `nullable=False`
- `width`: `Integer`, `nullable=False`
- `height`: `Integer`, `nullable=False`
- `storage_path`: `String(255)`, `nullable=False`
- `created_at`: `TIMESTAMPTZ`, `_ts_now()`
- `expires_at`: `TIMESTAMPTZ`, `nullable=False`, index

### 2.2 后端接口（`backend/app/ops/announcements.py`）
1. **`POST /api/v1/admin/ops/announcements`**（权限：`sys.ops`，状态码 `201`）：
   - 同时兼容两种提交方式（防止破坏现有测试）：
     - 原有 `application/json`（`id`, `title`, `message`）；
     - 新增 `multipart/form-data`（表单字段 `id`, `title`, `message` + 文件字段 `images: list[UploadFile] = []`，最多 5 张）。
   - 保留原有幂等逻辑：同一 `id` 且 `title`/`message` 一致时直接返回已创建记录；冲突返回 `409 ANNOUNCEMENT_CONFLICT`。
   - 图片保存失败时回滚数据库并清理本次已落盘图片，不留孤儿文件。
   - 响应 `AnnouncementOut` 扩展字段：
     ```json
     {
       "id": "...",
       "title": "...",
       "message": "...",
       "published_at": "...",
       "images": [
         { "id": "...", "width": 1280, "height": 720, "size_bytes": 84321, "url": "/api/v1/auth/announcements/{id}/images/{image_id}" }
       ]
     }
     ```
2. **`GET /api/v1/admin/ops/announcements`**（权限：`sys.ops`，新增）：
   - 返回最近 20 条已发布通知，每条附带 `image_count: int`、`read_count: int`（`admin_announcement_receipts` 计数）、`total_active_users: int`（当前 `status='active'` 账号数）。
3. **`GET /api/v1/auth/announcements/next`**（登录态）：
   - 保持现有逻辑，返回的 `AnnouncementOut` 带上 `images` 列表（按 `sort_order` 排序）。
4. **`GET /api/v1/auth/announcements/{identifier}/images/{image_id}`**（登录态）：
   - 校验记录存在且归属该通知，否则返回 `404`；调用 `image_store.stream_image(...)` 返回图片。

### 2.3 前端改动
- **`frontend/src/api/announcements.ts`**：
  - `send` 支持传入 `File[]`，有图时发 `FormData`；新增 `listAdmin()` 与图片元数据字段 `images`。
- **`frontend/src/components/ops/SendAnnouncement.vue`**：
  - 对话框内正文下方增加附图上传区：支持**点击选图、拖拽上传、以及在弹窗内 `Ctrl+V` 直接粘贴剪贴板截图**；最多 5 张，显示缩略图网格、单张删除与文件大小校验提示（超 5 MB 或非 PNG/JPEG/WebP 即时拦截）。
  - 在 `SettingSection` 下方展示「近期已发布通知」轻量表格（标题、含图标记、发布时间、已读进度 `read_count / total_active_users`），发送成功后自动刷新列表。
- **`frontend/src/components/AdminAnnouncement.vue`**：
  - 正文下方用自适应网格展示 `current.images`，每张图使用 `<el-image :src="img.url" :preview-src-list="previewUrls" :initial-index="idx" fit="cover" preview-teleported />` 实现大图灯箱预览与切换。

### 2.4 主要改动文件与测试
- 后端：`backend/app/files/image_store.py`（新建）、`backend/app/db/models.py`、`backend/app/db/alembic/versions/0081_announcement_images.py`、`backend/app/ops/announcements.py`、`backend/app/backup/retention.py`
- 前端：`frontend/src/api/announcements.ts`、`frontend/src/components/ops/SendAnnouncement.vue`、`frontend/src/components/AdminAnnouncement.vue`
- 测试：`backend/tests/test_migrations.py`、`backend/tests/test_announcements.py`（验证无图兼容、带图发布与鉴权下载、非法格式/超限拦截、180 天清理、已读统计）

---

## 3. `V3261213-02`：在线人员实时监控与 Web / Windows 客户端识别

### 3.1 数据库迁移 `0082_session_heartbeat.py`
- `sessions` 表新增列：
  - `last_heartbeat_at`: `TIMESTAMPTZ`, `nullable=True`
  - 索引：`ix_sessions_user_id_last_heartbeat_at` (`user_id`, `last_heartbeat_at DESC`)
- 历史/新建会话说明：创建新会话时将 `last_heartbeat_at` 初始化为 `now`。

### 3.2 后端设计
- **在线判定常量**：`ONLINE_WINDOW = timedelta(seconds=120)`（近 2 分钟内有心跳且 `sessions.expires_at > now` 判定为在线）。
- **端类型判定**：
  - `sessions.device_session_id IS NOT NULL` → `kind = "windows"`，左连接 `device_sessions` 读取 `device_name` 与 `client_version`；
  - `sessions.device_session_id IS NULL` → `kind = "web"`。
- **核心红线（绝对不能错）**：
  - 心跳接口 `POST /api/v1/auth/heartbeat` **必须使用 `load_session(db, token, touch=False)`**！
  - 只执行 `UPDATE sessions SET last_heartbeat_at = now WHERE token_hash = ...`，**绝不修改 `last_seen_at` 或 `expires_at`**，确保 8 小时空闲自动登出机制不受心跳影响。
  - 返回轻量 JSON：`{"ok": true, "has_unread_feedback_reply": bool}`（供任务 03 复用红点提示，任务 02 可先固定返回 `false` 或省略，任务 03 再补齐查询）。
- **管理端账号列表扩展**（`backend/app/admin/users.py`，权限 `sys.accounts`）：
  - `UserRow` 新增字段（保留原 `online: int` 字段避免破坏兼容，含义改为近 2 分钟在线活跃会话数）：
    - `is_online: bool`
    - `last_active_at: Optional[datetime]`（取该用户所有会话中 `GREATEST(last_heartbeat_at, last_seen_at)` 的最大值，无会话时回退 `last_login_at`）
    - `active_clients: list[ActiveClient]`：
      ```json
      {
        "session_id": "uuid",
        "kind": "web" | "windows",
        "device_name": "DESKTOP-XXXX | null",
        "client_version": "3.2612.12 | null",
        "ip": "172.16.x.x",
        "last_heartbeat_at": "..."
      }
      ```
  - 新增单设备踢出接口：`DELETE /api/v1/admin/users/{user_id}/sessions/{session_id}`（权限 `sys.accounts`，禁止踢出管理员自己当前正在用的会话；若该会话关联了 `device_session_id`，只删除该条 `Session` 还是连带设备会话？——**连带删除其关联的 `DeviceSession`**，避免桌面端自动免密恢复，与“强制下线”语义一致，写审计日志 `admin_kick_session`）。
- **运维状态接口扩展**（`backend/app/ops/service.py` / `router.py`，权限 `sys.ops`）：
  - `GET /api/v1/admin/ops/status` 响应新增 `online_summary`：
    ```json
    { "online_users": 12, "web_users": 5, "windows_users": 8, "total_active_users": 45 }
    ```
    （注：同一人同时登录 Web 和 Windows 时，两项分别计 1，`online_users` 按去重人数计）。

### 3.3 前端改动
- **心跳接入**（`frontend/src/layouts/MainLayout.vue`）：
  - 在现有的 60 秒 `waitTimer` 和 `onVisible` 回调中（`!document.hidden` 且已登录时）调用 `authApi.heartbeat()`；首次进入主布局也立即发一次心跳。
  - 静默吞掉短时网络异常，不影响主业务。
- **`frontend/src/views/settings/Users.vue`**：
  - 顶部筛选区增加状态分段/快捷筛选：`全部` / `在线（N）` / `离线` / `Web 端` / `Windows 客户端`。
  - 表格新增「在线与终端」列：
    - 在线时显示绿点（用 `--si-ok`）+ 端徽标（`Web`、`Windows` + 版本号），离线时显示灰点（用 `--si-ink-4`）+ 最近活跃相对时间。
  - 账号详情抽屉新增「当前在线终端」清单，展示每条活跃会话的端类型、设备名、客户端版本、IP、最近心跳时间，并提供单条「下线」按钮（二次确认）。
- **`frontend/src/views/settings/Ops.vue`**：
  - 在「公司服务器运行状态」指标网格中增加「当前在线人员」指标项（如 `12 / 45 人（Web 5 · 客户端 8）`），若当前管理员具备 `sys.accounts` 权限，附带链接一键跳转 `/settings/users?online=1`（`Users.vue` 读取 query 初始化在线筛选）。

### 3.4 主要改动文件与测试
- 后端：`backend/app/db/models.py`、`backend/app/db/alembic/versions/0082_session_heartbeat.py`、`backend/app/security/sessions.py`、`backend/app/auth/router.py`、`backend/app/admin/users.py`、`backend/app/ops/service.py`、`backend/app/ops/router.py`
- 前端：`frontend/src/api/auth.ts`、`frontend/src/api/admin.ts`、`frontend/src/api/ops.ts`、`frontend/src/layouts/MainLayout.vue`、`frontend/src/views/settings/Users.vue`、`frontend/src/views/settings/Ops.vue`
- 测试：`backend/tests/test_migrations.py`、`backend/tests/test_online_status.py`（重点验证：心跳不顺延 `expires_at`、2 分钟窗口边界、Web 与 Windows 客户端识别准确、单会话踢出连带撤销设备会话）

---

## 4. `V3261213-03`：快捷 BUG / 功能需求反馈模块

### 4.1 数据库迁移 `0083_user_feedbacks.py`
1. **`user_feedbacks` 表**：
   - `id`: `Uuid` PK
   - `user_id`: `Uuid`, FK `users.id`, `nullable=False`, index
   - `category`: `String(16)`, `nullable=False`, `enum_check("category", ["bug", "feature"])`
   - `title`: `String(100)`, `nullable=False`
   - `description`: `Text`, `nullable=False`
   - `status`: `String(16)`, `nullable=False`, default `'open'`, `enum_check("status", ["open", "in_progress", "resolved", "wontfix"])`, index
   - `context_json`: `JSONB`, `nullable=True`（白名单字段：`route`, `client_kind`, `client_version`, `user_agent`）
   - `admin_reply`: `Text`, `nullable=True`
   - `admin_note`: `Text`, `nullable=True`（仅管理员可见，用户接口绝不返回）
   - `handled_by`: `Uuid`, FK `users.id`, `nullable=True`
   - `replied_at`: `TIMESTAMPTZ`, `nullable=True`
   - `user_read_reply_at`: `TIMESTAMPTZ`, `nullable=True`
   - `created_at`: `TIMESTAMPTZ`, `_ts_now()`, index
   - `updated_at`: `TIMESTAMPTZ`, `_ts_updated()`
2. **`user_feedback_images` 表**：
   - 同 `admin_announcement_images` 结构，外键 `feedback_id -> user_feedbacks.id (ON DELETE CASCADE)`，含 `expires_at`（默认 180 天，纳入 `retention.py` 自动清理）。

### 4.2 后端接口（新建 `backend/app/feedback/` 模块并在 `main.py` 挂载）
1. **用户侧（任意已登录账号）**：
   - `POST /api/v1/feedback`（`multipart/form-data`，状态码 `201`）：
     - 字段：`category` (`bug` | `feature`)、`title` (1–100)、`description` (1–2000)、`include_context` (bool, 默认 true)、`route` (可选，正则校验仅保留站内路径且去 query 敏感参数)、`images` (最多 5 张，复用 `image_store.py`)。
     - 后端自动从当前 `AuthContext.session` 补齐 `client_kind` (`web` / `windows`) 与 `client_version`（若关联 `DeviceSession`），以及截断后的 `User-Agent`。
   - `GET /api/v1/feedback/mine`（分页，默认近 50 条）：仅返回 `user_id == ctx.user.id` 的记录，**严格不返回 `admin_note`**，带 `has_unread_reply: bool`（`replied_at is not None and (user_read_reply_at is None or user_read_reply_at < replied_at)`）。
   - `POST /api/v1/feedback/{feedback_id}/read-reply`（`204`）：校验 `owner_id == ctx.user.id`（非本人返回 `404`），将 `user_read_reply_at = now`。
   - `GET /api/v1/feedback/{feedback_id}/images/{image_id}`：仅提交人本人或拥有 `sys.ops` 权限的管理员可访问，**其余用户一律返回 `404`**。
2. **管理侧（权限复用 `sys.ops`）**：
   - `GET /api/v1/admin/feedback`：支持筛选 `category`、`status`、`user_id`、`q`（匹配标题/描述）、`from`/`to`（按 `Asia/Shanghai` 自然日）、分页；同时返回各状态计数 `counts: { open, in_progress, resolved, wontfix, total }`。
   - `PATCH /api/v1/admin/feedback/{feedback_id}`：更新 `status`、`admin_reply`、`admin_note`；若 `admin_reply` 内容发生变化，刷新 `replied_at = now` 并记录 `handled_by = admin.id`；写审计日志 `feedback_updated`（`detail` 仅记录变更字段名与新状态，**不写正文与回复内容**）。
3. **心跳联动**：
   - 更新 `POST /api/v1/auth/heartbeat`，返回 `has_unread_feedback_reply`（以及对 `sys.ops` 管理员返回 `open_feedback_count` 供导航角标使用）。

### 4.3 前端改动
- **侧栏快捷入口与弹窗**：
  - 在 `frontend/src/layouts/MainLayout.vue` 侧栏底部账号区上方/右侧增加轻图标按钮「反馈」（使用 Lucide `MessageSquarePlus` 图标，不新增一级业务菜单；有未读回复时显示小圆点）。
  - 新建 `frontend/src/components/FeedbackDialog.vue`：
    - 双标签：`提交反馈` / `我的反馈`。
    - 提交页：分段切换 `BUG 反馈` / `功能需求`、标题、详细说明、图片上传（支持点击、拖拽、`Ctrl+V` 贴图，最多 5 张）、勾选「附带当前页面与客户端版本信息（不含文档原文）」、底部固定安全提示“系统不会自动附带文档原文，请勿在截图中包含涉密原文”。
    - 我的反馈页：按时间倒序展示本人历史反馈、状态徽标、附图灯箱、管理员回复内容（展开或点击后自动调 `read-reply` 消红点）。
- **管理端页面**：
  - 路由与权限：
    - `frontend/src/utils/permissions.ts`：`SETTING_TABS` 在 `ops` 后新增 `{ name: 'feedback', label: '用户反馈', search: '用户反馈（BUG 反馈、功能需求、截图查看）', perms: ['sys.ops'] }`。
    - `frontend/src/views/settings/SettingsLayout.vue`：`ICONS` 注册 `feedback: MessageSquareWarning`，`GROUPS[1].names` 在 `'ops'` 后加入 `'feedback'`。
    - `frontend/src/router/index.ts`：新增 `{ path: 'feedback', name: 'settings-feedback', component: () => import('@/views/settings/Feedback.vue') }`。
  - 新建 `frontend/src/views/settings/Feedback.vue`：
    - 顶部状态统计胶囊 + 类型/状态/时间/关键词筛选条。
    - 表格展示类型徽标、标题（含图数标记）、提交人及公司/部门、来源端（`Web` / `Windows v...`）、状态、提交时间。
    - 右侧详情抽屉：完整描述、附图灯箱预览、环境上下文信息、状态切换、公开回复输入框、仅管理员可见的内部备注输入框、保存按钮。

### 4.4 主要改动文件与测试
- 后端：`backend/app/db/models.py`、`backend/app/db/alembic/versions/0083_user_feedbacks.py`、`backend/app/feedback/`（新建）、`backend/app/main.py`、`backend/app/backup/retention.py`、`backend/app/auth/router.py`
- 前端：`frontend/src/api/feedback.ts`（新建）、`frontend/src/components/FeedbackDialog.vue`（新建）、`frontend/src/views/settings/Feedback.vue`（新建）、`frontend/src/layouts/MainLayout.vue`、`frontend/src/utils/permissions.ts`、`frontend/src/views/settings/SettingsLayout.vue`、`frontend/src/router/index.ts`
- 测试：`backend/tests/test_migrations.py`、`backend/tests/test_feedback.py`（验证提报含图、本人查看隔离、非本人看图 404、`sys.ops` 审阅回复与 `admin_note` 绝不泄漏给用户）

---

## 5. `V3261213-04`：管理员使用量汇总表格与 ECharts 可视化看板

### 5.1 统计口径与安全红线
- **权限**：复用 `require("sys.data", "sys.audit")`。
- **绝对红线**：所有 SQL 与响应中**严禁出现 `task.title`、文档名、原文、脱敏正文或任何用户消息**；只做计数、`SUM(tokens_*)`、`SUM(cost)`（`Decimal`）与时间戳聚合。
- **时区口径**：所有日/周/月分桶在 PostgreSQL 中使用 `AT TIME ZONE 'Asia/Shanghai'` + `date_trunc('day'|'week'|'month', ...)`，保证与前端北京时间完全一致。
- **业务模块归类口径**（基于 `tasks` 表 `kind` + `purpose`）：
  - `review`：`kind = 'review'`（文件审核/合同对比）
  - `bid`：`kind = 'bid'`（标书初审）
  - `assistant`：`kind = 'assistant' AND purpose = 'chat'`（工作台对话）
  - `meeting`：`kind = 'assistant' AND purpose = 'meeting'`（会议纪要）
  - `translate`：`kind = 'assistant' AND purpose = 'translate'`（翻译）
  - （可选追加 `invoice`：按 `invoice_sources.created_at` / `owner_id` 聚合发票归档/核验件数，使统计覆盖全部核心功能）

### 5.2 后端接口（新建 `backend/app/admin/usage.py` 并注册到 admin router）
1. **`GET /api/v1/admin/usage/summary`**
   - 查询参数：`granularity=day|week|month`（默认 `day`）、`from` / `to`（`YYYY-MM-DD`，默认按粒度给近 14 天 / 近 12 周 / 近 12 月）、`company_id`、`department_id`、`user_id`。
   - 返回结构：
     - `kpi`：`total_tasks`、`prev_total_tasks`（上一等长周期，用于环比）、`active_users`、`total_users`、`llm_calls`、`tokens_in`、`tokens_out`、`tokens_cached`、`total_cost`（字符串化 Decimal，如 `"12.3450"`）、`error_or_blocked_calls`。
     - `series`：按完整连续时间桶补齐 0 值后的数组，每桶含 `bucket`（如 `"2026-12-21"` / `"2026-W51"` / `"2026-12"`）、`by_module: { review, bid, assistant, meeting, translate, invoice }`、`total_tasks`、`active_users`、`tokens_total`、`cost`。
     - `module_share`：各模块累计任务量占比。
     - `top_users`：前 10 名用户排行（支持 `rank_by=tasks|tokens|cost`）。
     - `heatmap`：`7 × 24`（周一到周日 × 0–23 点）任务活跃频次矩阵（按 `Asia/Shanghai`）。
2. **`GET /api/v1/admin/usage/users`**
   - 同筛选参数 + `sort_by=total_tasks|tokens_total|cost|llm_calls|last_active_at` + `order=desc|asc` + `q`（姓名/用户名搜索）+ `page` / `page_size`（默认 20）。
   - 返回每个用户在所选周期内的：用户信息（`user_id`, `display_name`, `username`, `company_name`, `department_name`）、`total_tasks`、`by_module` 分项数、`llm_calls`、`tokens_in`、`tokens_out`、`tokens_cached`、`cost`、`last_active_at`。
3. **`GET /api/v1/admin/usage/users/{user_id}/trend`**
   - 返回指定用户在所选粒度与时间范围内的连续时间桶序列（用于点击行打开的个人趋势抽屉）。
4. **`GET /api/v1/admin/usage/export`**
   - 按当前筛选条件在内存中生成 UTF-8 BOM CSV 文件流（`StreamingResponse`），`Content-Disposition: attachment; filename="usage-YYYYMMDD-YYYYMMDD.csv"`，不落盘，不泄漏任务内容；写审计日志 `usage_exported`（仅记筛选条件与行数）。

### 5.3 前端设计与 ECharts 规范
- **依赖安装**：`npm --prefix frontend install echarts`（仅在 `frontend/package.json` 新增 `echarts`，严禁引入其他图表库或外网 CDN）。
- **公共组件 `frontend/src/components/ui/SiChart.vue`**：
  - 使用 ECharts **按需引入**（`echarts/core` + `BarChart`, `LineChart`, `PieChart`, `HeatmapChart` + `GridComponent`, `TooltipComponent`, `LegendComponent`, `VisualMapComponent` + `CanvasRenderer`），控制打包体积。
  - 自动响应容器尺寸（`ResizeObserver`）与主题切换（监听 `document.documentElement` 的 `data-shell` 属性变化，重新通过 `getComputedStyle(document.documentElement).getPropertyValue(...)` 读取色值重绘）。
  - **严格遵守 `test_frontend_style.py` 配色规范**：组件与页面中**零十六进制颜色**，全部读取 `theme.css` 令牌：
    - 模块色：`--si-m-review`（文件审核）、`--si-m-bid`（标书初审）、`--si-ai`（工作台对话）、`--si-m-meet`（会议纪要）、`--si-m-trans`（翻译）、`--si-m-inv`（发票管家）
    - 坐标轴与文字：`--si-ink-2`、`--si-ink-3`、`--si-hair`、`--si-surface-pop`、`--si-brand`
- **导航与页面**：
  - `permissions.ts`：`SETTING_TABS` 在 `data` 前或后新增 `{ name: 'usage', label: '使用统计', search: '使用统计（任务量、Token、费用、图表排行）', perms: ['sys.data', 'sys.audit'] }`。
  - `SettingsLayout.vue`：`ICONS` 注册 `usage: BarChart3`，`GROUPS[1].names` 加入 `'usage'`。
  - `router/index.ts`：新增 `{ path: 'usage', name: 'settings-usage', component: () => import('@/views/settings/Usage.vue') }`。
  - `frontend/src/views/settings/Usage.vue`：
    1. 顶部工具栏：粒度切换（`按日` / `按周` / `按月`）、快捷时间范围 + 日期选择器、公司/部门筛选、`导出 CSV` 按钮。
    2. 4 格 KPI 概览卡（总任务量含环比、活跃用户占比、Token 消耗含缓存命中率、估算费用）。
    3. 主趋势图（堆叠柱状 + 双轴折线，折线可切「活跃人数 / Token / 费用」）。
    4. 双列副图：左「Top 10 用户排行条形图」（可切任务量/Token/费用），右「业务模块占比环形图 / 活跃时段热力图」双标签切换。
    5. 「用户使用量汇总明细表」：含搜索、多列排序、分页，点击某用户行弹出右侧「个人趋势抽屉」（展示该用户的日/周/月柱线图 + 模块拆分）。

### 5.4 主要改动文件与测试
- 后端：`backend/app/admin/usage.py`（新建）、`backend/app/main.py`
- 前端：`frontend/package.json`、`frontend/package-lock.json`、`frontend/src/api/usage.ts`（新建）、`frontend/src/components/ui/SiChart.vue`（新建）、`frontend/src/views/settings/Usage.vue`（新建）、`frontend/src/utils/permissions.ts`、`frontend/src/views/settings/SettingsLayout.vue`、`frontend/src/router/index.ts`
- 测试：`backend/tests/test_admin_usage.py`（验证日/周/月分桶与补零、公司/部门筛选、`Decimal` 费用精确汇总、无权限返回 403、CSV 导出无任务标题/原文泄漏）、`tests/test_frontend_style.py`、`npm --prefix frontend run build`

---

## 6. 交付前防踩坑自查清单（所有任务通用）

1. 数据库变更均通过 Alembic 迁移完成，且 `tests/test_migrations.py` 通过。
2. 心跳接口未修改 `sessions.expires_at` / `last_seen_at`。
3. 通知图片与反馈图片均经 Pillow 重编码、拒绝 SVG、走鉴权接口返回，且纳入 180 天清理。
4. 反馈详情对普通用户绝不返回 `admin_note`；使用统计接口绝不返回 `task.title` 或原文。
5. 前端无硬编码十六进制颜色，通过 `npm --prefix frontend run build` 与 `tests/test_frontend_style.py`。
6. 所有时间界面按 `Asia/Shanghai` 显示，所有文案为简体中文。
