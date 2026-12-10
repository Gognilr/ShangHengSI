# V39-Z · Web / Windows 共用版本更新说明（V39Q-28）

- **用户入口**：公司服务器切到明确公告版本后，登录并改密完成，首次进入空闲工作台才弹出。录音、上传下载、审核会话、已有弹窗、输入草稿或离线时不抢占。「知道了」、关闭或 Esc 均记为本人已读；另一端下次进入工作台即使用同一回执。「设置 → 个人 → 版本更新」可回看，不需要管理权限。
- **内容与版本**：唯一清单 `backend/app/auth/release_notes.json`。每版写确切服务器版本、短标题与 3–5 条已交付变化；Windows 专属条目标 `surface: "windows"`。一般补丁省略 `announce` 或填 `false`，只在历史显示。仅 `announce: true` 且实际版本完全相同才弹，不把预发布、未来或未知版本当正式更新。客户端安全另存需配套版本；不表示签名包已发布或真实 OA 已启用。
- **升级与回执**：应用按现有流程从 `0069` 迁到 `0070`；仅新增空表 `release_note_receipts`（本账号、版本联合主键），不回填、不读取业务文件。`GET /api/v1/auth/release-notes` 和带 CSRF 的 `POST /api/v1/auth/release-notes/{version}/ack` 按当前会话隔离。回执失败可正常关闭，但可能再次提醒。降级只丢弃回执，不改业务记录；无部署操作。
- **验证**：`npm --prefix frontend run build` 通过。实际构建的 Chromium 隔离走查涵盖普通 Web、模拟 Windows 桥、已读跨端不再弹、不同账号独立、设置回看、ESC、补丁、审核深链、强制改密、工作台输入及断网；390 × 844 窄屏实测弹窗宽 358 px、两侧留 16 px，「知道了」在屏内；截图来自真实 Vue，不是现场原生 Windows。后端专项为 `tests/test_release_notes.py` 和 `tests/test_migrations.py`，须在 Docker Python 3.12 + pgvector 对最终候选执行。本机云端工作区无 Docker，不能用模拟接口当作数据库验证。

**联调补验**：[固定业务提交 684992c8](https://github.com/Gognilr/ShangHengSI/actions/runs/48573930200) 的真实 Vue 构建与合成浏览器回归完成；Docker Python 3.12.15 / PostgreSQL 16 + pgvector 真库通过，含说明读写及模型/迁移一致性，并验证从 0064 升到 0070 保留虚构旧账号和任务。390px 下的弹窗正文和确认按钮可见。此证据不等于生产签发或办公机验收。
