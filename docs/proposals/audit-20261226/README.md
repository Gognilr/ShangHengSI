# 商衡 SI · 长期生产审核与整改

**2026-12-27 接续版**　查看[任务清单](TASKS.md)确定下一项。原 27 张卡中的前 6 张已交付，第 7 张 [PRD-B04](prompts/PRD-B04.md) 保留中断现场，余下 20 张合为 9 个串行任务。原 34 个问题、53 组验收要求和 13 处说明差异逐条保留。

| 用途 | 入口 |
|---|---|
| 从当前工作区接续 | [总调度提示词](KICKOFF.md) · [B04 断点及遗留问题](PLAN.md#handoff) |
| 找到负责会话和原验收条款 | [九项任务](TASKS.md) · [53 组验收对照](TRACE.md#old-ids) |
| 判断测试复用、变更影响和交付范围 | [计划第〇节](PLAN.md#rules) · [回执模板](reports/README.md) |
| 查看原始问题和决定 | [完整审核](AUDIT.md) · [优先级索引](TRACE.md) · [待决事项](open_questions.md) |
| 查验首批成果 | [执行基线](baseline.md) · [评测分母](quality-baseline.md) · [账号恢复矩阵](recovery-policy.md) |
| 独立工具箱 | [另案计划](toolbox/PLAN.md)，排除在本次主线之外 |

每个主责编号只派发一次。以 PRD-C01 为例，同一个执行者依次处理 C01～C04，按原编号分开记录 9 组结论，共用长合同样本、改前结果、修改后的聚焦回归和一份回执。总调度只核实交接及变更影响，独立复验与整仓验收分别由 B07、Z 负责。

## 基线与边界

- 原审查基于 [Gognilr/ShangHengSI · cc44a99a](https://github.com/Gognilr/ShangHengSI/tree/cc44a99a2ad6f2c12b1357960d1e1aedc7a55d9f)。整理时本地分支 `main` 位于 `a6305db1`，本地远端跟踪引用为审查提交。差异是 `CLA.md`、`COMMERCIAL_LICENSE.md`、`LICENSE`、三份 README 和 `TRADEMARK.md`。文档交付分支从审查提交创建，没有重新进行线上审查。
- 计划提交 `f34d549fc27d9ca1503d15f0320b90eee88d2b25`，独立分支 `work/production-remediation-20261226`。开发和测试仅限隔离环境。远端设置、真实材料、模型、OA、签发、发布及生产操作各有授权边界。
- 本次按用户要求整合未启动任务，延续原定串行顺序、独立 Codex 复验和人工确认条件。只以实际回执、提交、输入和测试结果判定完成。
