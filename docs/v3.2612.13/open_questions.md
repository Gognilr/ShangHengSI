# V3.2612.13 问题与决策记录

## 已确认决策（2026-12-21）

- **V3261213Q-01（设置页导航）**：在 `设置 → 管理` 下新增「使用统计」与「用户反馈」两个独立分页，不新增一级业务侧栏菜单；用户反馈快捷入口放在侧栏底部账号区旁。
- **V3261213Q-02（图表库选型）**：前端引入 `echarts`（按需注册模块，离线打包，不访问外网），所有配色动态读取 `theme.css` CSS 变量。
- **V3261213Q-03（在线状态口径）**：统一只按页面可见时的心跳（近 2 分钟）判定在线/离线，不改桌面端原生壳；通过 `sessions.device_session_id IS NOT NULL` 区分 Windows 客户端与 Web 浏览器；心跳必须 `touch=False` 不顺延 8 小时空闲过期。
- **V3261213Q-04（权限复用）**：不新增权限点。「使用统计」复用 `sys.data` / `sys.audit`，「用户反馈」复用 `sys.ops`，在线人员列表复用 `sys.accounts`（运维概览复用 `sys.ops`）。
- **V3261213Q-05（图片保留期）**：管理员通知附图与用户反馈截图均默认保留 180 天，超期由后台保留期定时任务自动清理磁盘文件与图片记录，文字记录保留。

## 执行中新增记录

- **V3261213Q-06（图片清理调度与格式，`V3261213-01`）**：为不破坏 `retention.run_retention` 既有返回字典契约与 `test_retention.py` 断言，`cleanup_expired_ops_images` 通过独立定时任务 `register_periodic("ops_image_retention", ..., 3600)` 每小时轻扫一次（走 `expires_at` 索引，不依赖 5 个业务保留期层配置）；通知附图统一经 Pillow 修正 EXIF 方向并重编码为无元数据 WebP（`quality=85`，支持透明通道）。
- **V3261213Q-07（心跳 CSRF 与不顺延守卫，`V3261213-02`）**：全局 `csrf_guard` 默认调用 `resolve_auth(..., touch=True)` 会顺延会话空闲过期；为在保持严格 CSRF 校验的同时满足心跳 `touch=False` 红线，在 `backend/app/security/csrf.py` 新增 `NO_TOUCH_PATHS = frozenset({"/api/v1/auth/heartbeat"})` 并为 `resolve_auth` 增加可选 `touch` 参数。
- **V3261213Q-08（使用统计发票时间列与组织筛选项，`V3261213-04`）**：`invoice_sources` 表无 `created_at` 列，统计本地发票归档（`source_kind='local'` 且 `owner_id IS NOT NULL`）改按服务器首收时间 `received_at`（不可被离线补送改写）分桶；另由于 `/admin/organization` 仅允许 `sys.accounts` 访问，在 `/admin/usage/summary` 响应中附带仅含 `id`/`name` 的 `org_options`，确保仅持 `sys.data`/`sys.audit` 的管理员可正常使用公司/部门筛选。
- **V3261213Q-09（设置导航收拢至「系统运维」统一页签，2026-12-21 用户确认；已被 Q-10 取代）**：曾将「运行状态与通知」「在线人员」「使用统计」「用户反馈」合并至 `设置 → 系统运维`（`/settings/ops`）顶部 4 个页签。
- **V3261213Q-10（运维 4 个页签拆回「设置 → 管理」独立菜单项，2026-12-21 用户确认）**：取消 `系统运维` 顶部页签合并，在 `设置 → 管理` 下按权限独立展示 4 项：`系统运维`（`/settings/ops`，`sys.ops`/`sys.data`）、`在线人员`（`/settings/online-users`，`sys.accounts`）、`使用统计`（`/settings/usage`，`sys.data`/`sys.audit`）、`用户反馈`（`/settings/feedback`，`sys.ops`，待处理反馈角标挂回该项）；运维页「查看在线人员」链接指向 `/settings/online-users`。
