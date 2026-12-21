# V3.2612.13 规划：运维管理增强（通知附图、在线状态、快捷反馈、使用量统计）

> 基于基线 `3.2612.12`（最新数据库迁移 `0080_law_verification.py`）。  
> 详细技术规格见 [admin-ops-enhancements.md](design/admin-ops-enhancements.md)；已确认决策与后续新增问题记入 [open_questions.md](open_questions.md)。

---

## 0. 已确认的产品与技术边界（不可自行更改）

1. **设置页新增分页**：在 `设置 → 管理` 分组下新增两个分页：
   - `使用统计`（路由 `/settings/usage`，权限复用 `['sys.data', 'sys.audit']`）
   - `用户反馈`（路由 `/settings/feedback`，权限复用 `['sys.ops']`）
2. **图表库**：前端引入 `echarts`（仅按需注册所用模块，离线打包，无外网请求），颜色一律从 `frontend/src/styles/theme.css` 的 CSS 变量读取，禁止在 `.vue` / `.ts` 中写死十六进制颜色。
3. **在线状态口径**：统一按**页面可见时的在线心跳**判定（近 2 分钟有心跳 = 在线，否则离线）；不改动桌面端原生壳，直接通过 `sessions.device_session_id IS NOT NULL` 区分 `Windows 客户端` 与 `Web 浏览器`。
4. **权限复用**：不新增权限点；使用统计复用 `sys.data` / `sys.audit`，用户反馈管理复用 `sys.ops`，在线人员明细复用 `sys.accounts`（运维概览复用 `sys.ops`）。
5. **图片保留期**：管理员通知附图与用户反馈截图均默认保留 **180 天**，到期由后台保留期定时任务自动清理磁盘文件与图片记录（保留文字记录）。
6. **分支与提交纪律**：
   - 先从 `main` 切出独立开发分支（如 `feat/v3.2612.13-admin-ops`），**不直接提交到 `main`**。
   - 每完成一个任务包提交一次，使用 `git add <具体路径>`，提交说明以任务编号开头（英文）。
   - 不修改 `docs/SPEC.md`、`CLAUDE.md`、`AGENTS.md`（建议改动记入任务报告）。

---

## 1. 任务清单与执行顺序

> 严格按顺序执行：`01` 落地公共图片模块与 180 天清理，`02` 落地心跳与端类型口径，`03` 复用前两者，`04` 独立完成统计看板。

| 编号 | 任务名称 | 依赖 | 状态 | 详细设计章节 |
|---|---|---|---|---|
| `V3261213-01` | 公共图片安全存储 + 管理员通知附图与已读统计 + 180 天自动清理 | 无 | 已完成（2026-12-21，Antigravity，reports/V3261213-01.md） | 设计文档第 1、2 节 |
| `V3261213-02` | 在线人员实时监控与 Web / Windows 客户端识别 | 无 | 已完成（2026-12-21，Antigravity，reports/V3261213-02.md） | 设计文档第 3 节 |
| `V3261213-03` | 快捷 BUG / 功能需求反馈模块（用户端 + 管理端） | `01`, `02` | 已完成（2026-12-21，Antigravity，reports/V3261213-03.md） | 设计文档第 4 节 |
| `V3261213-04` | 管理员使用量汇总表格与 ECharts 可视化看板 | 无 | 已完成（2026-12-21，Antigravity，reports/V3261213-04.md） | 设计文档第 5 节 |

---

## 2. 执行与验证铁律

1. **后端测试一律在 Docker 容器执行**（Windows PowerShell 5.1，禁止用本机 Python 3.11，禁止 `&&` 链式命令）：
   ```powershell
   docker start aireview-test-db
   docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_migrations.py <本任务测试文件>
   ```
2. **前端检查与样式红线**：
   ```powershell
   npm --prefix frontend run build
   docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}:/srv" -w /srv/backend aireview-backend-test pytest -q tests/test_frontend_style.py
   ```
3. **测试克制原则**：按 `CLAUDE.md` “永不过度设计、过度测试”，每个任务只写少量代表性用例（核心正常流 + 关键权限/越权 404/403 + 边界校验），不写穷举矩阵。
4. **交付要求**：每个任务完成后，在 `docs/v3.2612.13/reports/<任务编号>.md` 写一页以内的短报告（改动文件、测试命令与结果、记入 `open_questions.md` 的决定、遗留项），并更新本表状态列为 `已完成（日期，执行者，reports/<任务编号>.md）`。
