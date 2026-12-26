# 商衡 SI · 长期生产整改验证基线

**任务卡**　PRD-00 · **固定日期**　2026-12-26 · **状态**　已核对并通过（隔离环境就绪，无前置阻断）  
[审核报告](AUDIT.md) · [主线计划](PLAN.md#rules) · [任务清单](TASKS.md) · [问题对照](TRACE.md) · [待决事项](open_questions.md)

## 1. 获准候选、分支与工作区差异

| 项目 | 实测值 / 获准口径 | 核查命令与结果 |
|---|---|---|
| 原审核固定提交（`origin/main`） | `cc44a99a2ad6f2c12b1357960d1e1aedc7a55d9f` | `git rev-parse origin/main`（退出码 0） |
| 整改执行起始 SHA（`HEAD`） | `f34d549fc27d9ca1503d15f0320b90eee88d2b25` | `git rev-parse HEAD`（退出码 0） |
| 本地 `main` 对照 SHA | `a6305db105548cbe32cec622968e7a8be21c6d0b`（落后 `origin/main` 1 提交） | `git rev-parse main`（退出码 0） |
| 获准独立开发分支 | `work/production-remediation-20261226`（从 `docs/production-audit-20261226` 切出） | `git branch -vv`（退出码 0） |
| 工作区状态 | 干净（零未跟踪、零未提交改动） | `git status -sb`（退出码 0） |
| 业务源码差异（`cc44a99a..f34d549f`） | **0 处业务源码差异**；仅新增 `docs/proposals/audit-20261226/` 下 48 个提案文档（+4,056 行） | `git diff --stat cc44a99a..HEAD`（退出码 0） |
| 许可文件差异（`a6305db1..cc44a99a`） | 仅 7 个根许可与说明文件：`CLA.md`、`COMMERCIAL_LICENSE.md`、`LICENSE`、`README.ja.md`、`README.md`、`README.zh-CN.md`、`TRADEMARK.md`（+701 / -128 行） | `git diff --stat a6305db1..cc44a99a`（退出码 0） |
| 数据库迁移头（Alembic head） | `0083 (head)`（最新迁移 `0083_user_feedbacks.py`） | 容器内 `alembic -c /srv/backend/alembic.ini heads`（退出码 0） |
| 系统提示词版本 | `2026.11-11`（`backend/resources/prompts/system.md:2`） | 只读回读（退出码 0） |
| 桌面客户端源码版本 | `3.2612.12`（`desktop/src-tauri/tauri.conf.json`、`Cargo.toml`） | 只读回读（退出码 0） |
| 独立发票打印工具版本 | `3.7.1`（`fapiao-print-master/package.json`） | 只读回读（退出码 0） |

**基线变动文件摘要（`cc44a99a..f34d549f`）**：全部 48 个新增文件均位于 `docs/proposals/audit-20261226/`（含 `AUDIT.md`、`PLAN.md`、`TASKS.md`、`TRACE.md`、`open_questions.md`、`KICKOFF.md`、`README.md`、`reports/README.md`、27 份主线 `prompts/PRD-*.md` 及 `toolbox/` 下 13 份独立工具箱计划文档），对应用代码、测试、依赖、迁移、构建配置与运行时零影响。

## 2. 整改范围、负责人与签收边界

| 维度 | 获准决定（详见 [Q01](open_questions.md#q01)） |
|---|---|
| 执行范围 | 27 张主线任务卡（`PRD-00` 至 `PRD-Z`）严格串行执行；排除 `toolbox/` 与全部 TB 卡；禁止拆回旧 53 卡。 |
| 独立执行与总调度 | 独立任务卡由平台中等推理模型档位逐卡串行执行；总调度由高推理模型档位统筹派发并在全部完成后执行独立终审（`reports/FINAL-REVIEW.md`）。 |
| 工程验收与最终签收 | 工程联合验收由 `PRD-Z` 执行并经总调度复核；最终用户验收、合并 `main`、打标签、企业密钥签发与生产部署须由用户本人另行裁决与授权。 |
| 授权操作 | 允许在隔离环境执行计划内开发、隔离验证、维护进度与报告、以及 `work/production-remediation-20261226` 分支上的本地小步 Git 提交（`git add <具体路径>`）。 |
| 受保护文档边界 | 不直接修改仓库根 `CLAUDE.md`、`AGENTS.md`、`docs/SPEC.md` 及设计文档；修订建议留待 `PRD-U03` / `PRD-Z` 汇总交用户确认。 |

## 3. 隔离验证环境与依赖实测

以下均为 2026-12-26 在本机隔离环境下实测结果（未执行任何外部拉取或下载）：

| 组件 | 实测版本 / 标识 | 状态 | 核查证据 |
|---|---|---|---|
| 宿主机与 Shell | Windows / PowerShell 5.1 | 可用 | 遵循分号串行与 `$LASTEXITCODE` 回读 |
| Docker Engine | `29.9.3`（build `5457199`） | 可用 | `docker --version`（退出码 0） |
| 后端测试镜像 | `aireview-backend-test:latest`（ID `2da877d9cc7e`，4.26 GB） | 可用 | 容器内 `Python 3.12.15`、`pytest 9.1.1`（退出码 0） |
| 隔离测试网络 | `aireview-test`（bridge） | 可用 | `docker network ls`（退出码 0） |
| pgvector 测试库 | 容器 `aireview-test-db`（PostgreSQL `16.15`，`vector 0.8.7` 可用） | 可用 | `docker start` + `pg_isready` + `psql` 查 `pg_available_extensions` + 跨容器 `psycopg` `SELECT 1` 均退出码 0 |
| 配套离线/开发镜像 | `aireview-db:dev`（`978ac8079bb2`）、`aireview-converter:dev`（`811d7336efbd`）、`aireview-transcriber:dev`（`14f01276b598`）、`aireview-translator:dev`（`4d1cf95a93e0`）、`aireview-backend:dev`（`68d6193ff225`）、`aireview-web:dev`（`36c15ae9c4fd`） | 已就绪 | `docker images`（退出码 0） |
| 前端运行时与构建 | `Node v24.14.1`、`npm 11.11.0`、`vue-tsc 5.9.3`、`vite 8.3.4`、`frontend/node_modules` 已安装 | 可用 | `node -v`、`npm -v`、`npm --prefix frontend exec`（退出码 0） |
| 前端浏览器回归入口 | `frontend/tests/`（含 `.cjs` / `.mjs` 脚本） | 就绪（本卡未运行） | `Get-ChildItem frontend\tests`（退出码 0） |
| 本机 Python | `Python 3.11.9` | 仅作记录，禁止用于后端测试 | `python --version`（退出码 0） |
| 本地模型清单 | `deploy/models.yaml` 存在 | 已登记（本卡未跑真实模型推理） | `Test-Path deploy\models.yaml` = `True` |
| 隔离虚拟机（VM） | 本机未在 PRD-00 启动一次性升级 VM | **未测**（留待 PRD-A04 / PRD-Z） | 按计划仅在升级与恢复卡使用 |
| 低配办公机 / 真实 WebView2 桌面端 | 本机为开发机，未执行低配实机与签名桌面实测 | **未测**（留待 PRD-U02 / Q14 现场验收） | 不以开发机代替现场 |

## 4. 数据、外联边界与可用回滚副本

- **数据边界**：全程仅使用虚构材料与模拟模型（`backend/tests/fixtures/` 与模拟 HTTP/网关替身）。严禁在代码、日志、报告、截图中出现真实合同、真实标书、真实姓名/证件号、真实金额、企业密钥或内网地址。
- **外联边界**：严禁调用真实云端大模型、执行外部下载/拉取、触碰生产服务器、真实 OA、企业签名私钥或执行远端推送/PR/合并/打标签/部署。代码层仅保留 `backend/app/llm/gateway.py` 与默认关闭的 `backend/app/lawsync/client.py` 两处既有受控出口；`converter`、`transcriber`、`translator` 保持 `--network none` 隔离。
- **可用回滚副本**：
  - **代码基线**：原审核提交 `cc44a99a`（`origin/main`）、文档分支 `docs/production-audit-20261226`（`f34d549f`）及历史发布标签（最近标签 `v3.2612.8`、`v3.2612.1`、`v3.9.0`、`v3.8.0`）完整保存在本地 Git 对象库中，随时可零损耗回退。
  - **本地隔离镜像与环境**：既有 `aireview-*:dev` 与 `aireview-*:3.2612.13` 等镜像已在本地 Docker 留存；本地隔离目录 `deploy/backup/` 与开发用 `deploy/secrets/master_key` 存在（未读取密钥内容，不进入仓库）。
  - **生产回滚副本**：本轮不触碰生产主机，生产备份与快照状态标为**未测（现场负责）**。

## 5. 六域验证矩阵

| 域 | 对应审核章节与卡号 | 隔离验证入口（均用虚构样本与模拟模型） | 当前状态 / 停点 |
|---|---|---|---|
| 1. 脱敏与还原 | A1 · B01–B07 | `aireview-backend-test` + `aireview-test-db`；`redaction_golden`、`test_a03_outbound.py`、离线评测工具 | 环境就绪；B01 需先冻结样本与分母（Q07）；B03 需 Q08 策略 |
| 2. 合同审核 | A2 · B05、B06、C01–C04 | `aireview-backend-test` + `aireview-test-db`；分段/引用/增量/配额/流式聚焦测试 | 环境就绪；规则/范围/配额涉及 Q09–Q11 |
| 3. 招投标与报价 | A3 · D01–D05 | `aireview-backend-test` + `aireview-test-db`；标书提取/补查/证照/报价/智能比价测试 | 环境就绪；判定与报价口径涉及 Q12–Q13 |
| 4. 安全与权限 | A4 · A02、A03、A05 | 后端权限/会话/审计/日志测试 + 独立发票打印工具回归（`fapiao-print-master`） | 环境就绪；A02 实现待 Q03 签认；A03 存量清理待 Q04/Q05 |
| 5. 工程、CI、许可与部署 | A5 · A01、A04、A06、U03、Z | 本地命令核验、隔离 VM 升级/恢复演练、制品依赖清单核对、整仓回归（仅 Z） | A01 远端 CI 待 Q02；A04 正式签发与恢复目标待 Q05；A06 商业分发待 Q06 |
| 6. 前端 UI 与长文档 | A6 · U01、U02（及跨卡前端） | Node 24 `npm --prefix frontend run build` + 浏览器验证（澄明二版「衡线」规范） | 构建环境就绪；低配实机与真实 WebView2 留待 Q14 现场 |

## 6. 34 项审核问题在 `f34d549f` 基线下的复核判定

因 `cc44a99a..f34d549f` 仅新增提案文档、业务源码零差异，经逐项核对，原审核报告 34 项问题（P1 15 项、P2 17 项、P3 2 项）在 `f34d549f` 上**无一已由候选自动消除**，全部保持“基线未修复 · 待主责卡复现并整改”判定。

| 编号 | 审核发现摘要 | `f34d549f` 基线判定 | 判定依据与差异影响 | 主责卡 | 关联停点 |
|---|---|---|---|---|---|
| P1-01 | 独立纯数字账号可能漏过不确定项识别 | 基线未修复 · 待整改 | 业务源码相对 `cc44a99a` 零改动，原证据有效 | PRD-B02 | Q07 |
| P1-02 | DOCX 自动编号自由文字脱敏后重拼入正文 | 基线未修复 · 待整改 | 同上 | PRD-B02 | Q07 |
| P1-03 | 两人术语保留自动影响第三方用户 | 基线未修复 · 待整改 | 同上 | PRD-B03 | Q08 |
| P1-04 | 单位置发送确认扩大为全任务同值豁免 | 基线未修复 · 待整改 | 同上 | PRD-B03 | Q08 |
| P1-05 | 外发审计明文留存且普通审计可读 | 基线未修复 · 待整改 | 同上 | PRD-A03 | Q04、Q05 |
| P1-06 | 选部分文件时范本/校验/报告混入他材 | 基线未修复 · 待整改 | 同上 | PRD-B05 | Q09 |
| P1-07 | 长合同分段漏答合并后消失且显示完成 | 基线未修复 · 待整改 | 同上 | PRD-C01、C02 | Q10 |
| P1-08 | 同类实质性要求共用首条参数随序变判 | 基线未修复 · 待整改 | 同上 | PRD-D01 | Q12 |
| P1-09 | 多文件章节状态串用且去重丢符号小数点 | 基线未修复 · 待整改 | 同上 | PRD-D01 | Q12 |
| P1-10 | 重复补查漏答时旧提示升级为严重项 | 基线未修复 · 待整改 | 同上 | PRD-D02 | Q12 |
| P1-11 | 同对投标人新增证据继承旧排除决定 | 基线未修复 · 待整改 | 同上 | PRD-D03 | Q12 |
| P1-12 | 账号管理员自设临时密码可间接读取原件 | 基线未修复 · 待整改 | 同上 | PRD-A02 | Q03 |
| P1-13 | 当前主线缺少可核验的持续集成结果 | 基线未修复 · 待整改 | 同上，`.github/workflows/` 无变化 | PRD-A01 | Q02 |
| P1-14 | 两条升级路径包来源验证与备份不一致 | 基线未修复 · 待整改 | 同上 | PRD-A04 | Q05 |
| P1-15 | 许可声明冲突且缺按制品核对的依赖清单 | 基线未修复 · 待整改 | `cc44a99a` 已将根许可切换为 AGPL-3.0-only + 商业双授权，`AboutDialog.vue` 与 `THIRD-PARTY.txt` 仍含旧 FSL 表述，差异仍在 | PRD-A06 | Q06 |
| P2-01 | 新增材料可能改变历史轮次还原结果 | 基线未修复 · 待整改 | 业务源码零改动，原证据有效 | PRD-B06 | Q04、Q09 |
| P2-02 | DOCX 内嵌图片识别失败仍计入成功提示 | 基线未修复 · 待整改 | 同上 | PRD-B04 | Q07 |
| P2-03 | 服务器与数据库异常日志缺端到端验证 | 基线未修复 · 待整改 | 同上 | PRD-A03 | Q04、Q05 |
| P2-04 | “引文已核实”判定过宽且快照指错位置 | 基线未修复 · 待整改 | 同上 | PRD-C03 | Q09、Q10 |
| P2-05 | 排队期规则变更致执行与报告版本不一 | 基线未修复 · 待整改 | 同上 | PRD-B06 | Q09 |
| P2-06 | 增量复审将移位改字条款标为“文字未改” | 基线未修复 · 待整改 | 同上 | PRD-C02 | Q10 |
| P2-07 | 超长单元格破预算且缺跨段矛盾核查 | 基线未修复 · 待整改 | 同上 | PRD-C01、C03 | Q10 |
| P2-08 | 并发配额无原子预占且中断恢复重发 | 基线未修复 · 待整改 | 同上 | PRD-C04 | Q11 |
| P2-09 | 流式审核首帧仅空白时误报异常并重试 | 基线未修复 · 待整改 | 同上 | PRD-C04 | Q11 |
| P2-10 | 报价横表错配异规格且超 300 项静默截断 | 基线未修复 · 待整改 | 同上 | PRD-D04 | Q13 |
| P2-11 | 证照短页保底不可达且严重项门槛不一 | 基线未修复 · 待整改 | 同上 | PRD-D02 | Q12 |
| P2-12 | 智能比价未充分校验价格代号来源归属 | 基线未修复 · 待整改 | 同上 | PRD-D05 | Q13 |
| P2-13 | 独立发票打印工具水印仍拼接为 HTML | 基线未修复 · 待整改 | 同上 | PRD-A05 | 无新增业务停点 |
| P2-14 | 评测命中宽松无法计量严重误报与还原 | 基线未修复 · 待整改 | 同上 | PRD-B01 | Q07 |
| P2-15 | 升级成功偏重端口可达且回退缺业务校验 | 基线未修复 · 待整改 | 同上 | PRD-A04 | Q05 |
| P2-16 | “模型看到的”重建现映射且失败回退原文 | 基线未修复 · 待整改 | 同上 | PRD-U01 | Q04、Q14 |
| P2-17 | 超长节点展开、大表与 PDF 跳转有卡顿风险 | 基线未修复 · 待整改 | 同上 | PRD-U02 | Q14 |
| P3-01 | 工作台提示字号小、对比度不足 | 基线未修复 · 待整改 | 同上 | PRD-U01 | Q14 |
| P3-02 | 标书历史摘要与结果页计数口径不一致 | 基线未修复 · 待整改 | 同上 | PRD-D03 | Q12 |

（注：A7 所列 13 条文档差异 `W01–W13` 同步在本基线确认仍全部存在，由 `PRD-U03` 集中登记并在对应实现验收后校正或汇总建议至 `PRD-Z`。）

## 7. 可复用证据定义与失效条件

1. **可复用条件**：仅当以下五项全部满足时，前序任务卡的实测证据可直接被下游或 `PRD-Z` 复用——① 原报告明确给出完整 SHA、运行命令、退出码与虚构输入编号；② 验证环境（Docker 镜像 ID、PostgreSQL/pgvector 版本、Node 24 版本）未发生实质漂移；③ 涉及的业务代码、Alembic 迁移链、提示词模板及依赖清单未在原报告 SHA 之后发生修改；④ 验收标准与业务停点（Q01–Q14）未发生变更；⑤ 复用时在当前报告中写明原报告路径与复用范围。
2. **失效条件（满足任一条即失效，须重验受影响范围）**：
   - 修改了共享核心路径（如 `backend/app/llm/gateway.py`、`backend/app/review/job.py`、`backend/app/redaction/engine.py`、`backend/app/bid/conclusion.py`、`frontend/src/components/ConfirmCanvas.vue` 等），其下游联验或回归证据失效；
   - 新增或修改 Alembic 迁移（`head` 超过 `0083`）导致数据库结构变化，迁移与持久化相关证据须在新 `head` 上重验；
   - 重建了 `aireview-backend-test`、`aireview-db:dev` 或更新了 `frontend/package-lock.json` 依赖；
   - 对应业务决定（Q02–Q14）由待定转为新口径，改变了原预期结论；
   - 仅通过静态阅读、历史阶段报告（如 V3.9/V3.9.5/V3.2612.13）或非本分支提交得到的结论，**不可**直接作为本轮 `work/production-remediation-20261226` 候选的通过证据。
3. **整仓回归原则**：整仓后端全量与最终候选联验集中在 `PRD-Z` 对同一冻结 SHA 执行一次，中途各卡仅跑受影响聚焦测试并如实回读退出码。

## 8. 前置阻断检查结论

- **分支与起始 SHA**：已锁定 `work/production-remediation-20261226` @ `f34d549fc27d9ca1503d15f0320b90eee88d2b25`，工作区干净。
- **验收与签收链路**：已在 Q01 明确工程验收、总调度复核与用户最终验收边界。
- **隔离验证环境**：Docker `aireview-backend-test`（Python 3.12.15 / pytest 9.1.1 / Alembic `0083`）、`aireview-test` 网络、`aireview-test-db`（PostgreSQL 16.15 + pgvector 0.8.7）及本机 Node `v24.14.1`（vue-tsc 5.9.3 / vite 8.3.4）全部实测连通可用。
- **结论**：**无前置阻断，PRD-00 验收通过**，允许按总调度串行次序推进后续依赖已满足的任务卡（建议按 `PLAN.md` 窗口推进 `PRD-B01`）。各卡涉及的 Q02–Q14 业务与外部停点继续按各自约定执行。
