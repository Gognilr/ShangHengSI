# PRD-00 回执 · 固定候选、整改范围和验证基线

**卡号与交付**　PRD-00 · 结论：**已完成**（隔离环境就绪，无前置阻断；适用范围：本机隔离研发与验证） · 日期：2026-12-26 · 执行者：独立单卡执行者（中等推理模型档位；总调度为高推理模型档位）。

**基线**　批准分支 `work/production-remediation-20261226`；原审核提交 `cc44a99a2ad6f2c12b1357960d1e1aedc7a55d9f`（`origin/main`），改前执行起始 SHA `f34d549fc27d9ca1503d15f0320b90eee88d2b25`，`baseline.md` 提交 SHA `43539407326b03618d6916db38182e9de53d601c`；本地 `main` 对照 `a6305db105548cbe32cec622968e7a8be21c6d0b`（落后 1 提交，仅 7 个根许可/说明文件差异）；`cc44a99a..f34d549f` 仅新增 `docs/proposals/audit-20261226/` 下 48 个提案文档（业务源码零差异）。环境：Windows PowerShell 5.1、Docker `29.9.3`、`aireview-backend-test:latest`（ID `2da877d9cc7e`，Python `3.12.15` / pytest `9.1.1` / Alembic `0083 (head)`）、`aireview-test` 网络、`aireview-test-db`（PostgreSQL `16.15` + `vector 0.8.7`）、Node `v24.14.1` / npm `11.11.0` / `vue-tsc 5.9.3` / `vite 8.3.4`。依赖报告：无。对应问题：全局（34 项基线复核）· R01；决定：Q01。

**改前与改后**　改前缺少书面化且经实测校验的整改基线文档，Q01 仍为待确认状态，`aireview-test-db` 容器处于退出状态（Exited 255）。本卡不改任何业务代码、测试或运行配置；新增 [baseline.md](../baseline.md) 锁定两个完整 SHA、差异文件、隔离环境版本、六域验证矩阵、34 项问题逐条基线判定及可复用证据失效条件，更新 [open_questions.md](../open_questions.md)（仅 Q01）与 [TASKS.md](../TASKS.md)（仅 PRD-00 行），并启动验证 `aireview-test-db`。对业务数据与迁移零影响，无需额外恢复步骤。

| 验收项 | 输入及实际环境 | 预期与实测 | 证据、命令和退出码 | 判定 |
|---|---|---|---|---|
| 1. 两个完整 SHA、分支与工作区差异 | 本地 Git 仓库（`work/production-remediation-20261226`） | 预期：明确 `cc44a99a` 与 `f34d549f` 完整 SHA、工作区干净、业务零差异。实测：完全吻合，仅 48 个提案文档差异。 | `git status -sb; git branch -vv; git diff --stat cc44a99a..HEAD; git rev-parse HEAD main origin/main` → 退出码 `0` | 通过 |
| 2. 隔离后端环境与 pgvector 连通 | Docker `29.9.3`、`aireview-backend-test`、`aireview-test`、`aireview-test-db` | 预期：Python 3.12、pytest、Alembic head、PostgreSQL+pgvector 实测连通。实测：Python `3.12.15`、pytest `9.1.1`、`0083 (head)`、PG `16.15` + `vector 0.8.7`，跨容器 `SELECT 1` 返回 `(1,)`。 | `docker start aireview-test-db`（`0`）、`pg_isready` + `psql` 查 `pg_available_extensions`（`0`）、容器内 `python`/`pytest`/`alembic heads`（`0`）、跨容器 `psycopg` 连通（`0`） | 通过 |
| 3. 前端与附属源码版本核对 | 本机 Node 24、仓库只读文件 | 预期：Node 24 与构建工具可用，核对桌面与发票工具版本。实测：Node `v24.14.1`、`vue-tsc 5.9.3`、`vite 8.3.4`、`node_modules` 就绪；桌面 `3.2612.12`、独立发票工具 `3.7.1`、提示词 `2026.11-11`。 | `node -v; npm -v`（`0`）、`npm --prefix frontend exec -- vue-tsc/vite --version`（`0`）、只读版本文件检查（`0`） | 通过 |
| 4. 34 项问题判定与可复用证据定义 | `AUDIT.md` 34 项对照 `cc44a99a..f34d549f` 差异 | 预期：逐项判定且定义复用/失效条件。实测：34 项均因业务源码零差异判为“基线未修复 · 待整改”，已完整写入 `baseline.md` 第 6–7 节。 | [baseline.md](../baseline.md) 第 1–8 节人工复核 | 通过 |

**风险与交接**　未测项：一次性升级 VM 演练（留待 PRD-A04/PRD-Z）、低配办公机与真实 WebView2 桌面实测（留待 PRD-U02/Q14）、生产备份副本（禁止触碰生产，由现场核对）。留存停点：Q02–Q14 业务与外部停点均保持原约束，本卡未触碰外网、真实模型、生产或受保护文档。范围外发现：无。下一可执行卡：依赖已满足的卡包括 `PRD-B01`、`PRD-A01`–`PRD-A06`、`PRD-D01`、`PRD-D02`、`PRD-D04`、`PRD-U02`；按 `PLAN.md` 建议窗口，推荐下一张派发 **`PRD-B01`**（中等推理模型档位），先行固定虚构样本与评测分母。
