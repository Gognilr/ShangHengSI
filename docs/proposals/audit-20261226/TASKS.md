# 商衡 SI · 生产整改任务清单

[执行规则与测试复用](PLAN.md#rules) · [接续调度提示词](KICKOFF.md) · [问题与验收追溯](TRACE.md) · [业务决定](open_questions.md) · [回执模板](reports/README.md)

**2026-12-27 调整**　保留前 6 份回执和第 7 张 B04。其后 20 张合成 9 个串行任务，共 16 个交付单元。当前断点和后续九项的第一列链接到唯一执行提示词。分项链接保留原文件范围、依赖和验收原文。

## 当前断点

| 执行任务 | 交付 | 前置 | 状态与报告 |
|---|---|---|---|
| [PRD-B04](prompts/PRD-B04.md) | [B04](PLAN.md#prd-b04) 图片区域、OCR 互斥计数、覆盖说明 | B01 | 已完成（2026-12-27，Codex /root/prd_b04，[报告](reports/PRD-B04.md)） |

接续前核对 [B04 断点与三项遗留](PLAN.md#handoff)。先收齐 B04 回执，再按下表自上而下执行。每行一个独立 Codex 会话、一份同名回执。只更新所执行行的末列。

## 后续九项

| 执行任务 | 集中交付 | 原分项顺序 | 验收组数 | 直接前置回执 | 状态与报告 |
|---|---|---|---:|---|---|
| [PRD-B05](prompts/PRD-B05.md) | 选材、规则快照与历史还原 | [B05](PLAN.md#prd-b05) → [B06](PLAN.md#prd-b06) | 4 | B01、A03 | 已完成（2026-12-28，GPT-6.2 Astra，4项隔离工程签认；两次受影响复验26/26、11/11，独立B07和现场另验，[回执](reports/PRD-B05.md)） |
| [PRD-B07](prompts/PRD-B07.md) | 外发与历史回放独立复验 | [B07](PLAN.md#prd-b07) | 1 | B01、A03、B02、B03、B04、B05 | 已完成（2026-12-28，GPT-6.2 Astra Medium，五入口同批4/4独立隔离回放，生产及现场另验，[回执](reports/PRD-B07.md)） |
| [PRD-A01](prompts/PRD-A01.md) | 持续集成、升级与恢复 | [A01](PLAN.md#prd-a01) → [A04](PLAN.md#prd-a04) | 4 | 00 | 进行中（候选已提交，6/6 定向隔离通过；真实浏览器、Q02 远端及 Q05 隔离 VM 未核验，[回执](reports/PRD-A01.md)） |
| [PRD-A05](prompts/PRD-A05.md) | 独立打印与制品许可 | [A05](PLAN.md#prd-a05) → [A06](PLAN.md#prd-a06) | 3 | 00 | 进行中（2026-12-28，隔离执行者；水印完整工程候选，原生/浏览器真验及 Q06 实物／签收待补，[回执](reports/PRD-A05.md)） |
| [PRD-C01](prompts/PRD-C01.md) | 合同覆盖、复审、引用与执行恢复 | [C01](PLAN.md#prd-c01) → [C02](PLAN.md#prd-c02) → [C03](PLAN.md#prd-c03) → [C04](PLAN.md#prd-c04) | 9 | B05 | 进行中（候选已冻结，9 项未签；见[回执](reports/PRD-C01.md)） |
| [PRD-D01](prompts/PRD-D01.md) | 招标要求、证照、严重项与人工处置 | [D01](PLAN.md#prd-d01) → [D02](PLAN.md#prd-d02) → [D03](PLAN.md#prd-d03) | 8 | 00 | 进行中（云端独立执行者，源码候选，隔离验收未运行，[报告](reports/PRD-D01.md)） |
| [PRD-D04](prompts/PRD-D04.md) | 报价横表与助手比价 | [D04](PLAN.md#prd-d04) → [D05](PLAN.md#prd-d05) | 3 | 00、B05 | 进行中（D04/D05 源码候选，D05 最小扩围已批；正式隔离测试、锁定构建/浏览器未验，[回执](reports/PRD-D04.md)） |
| [PRD-U01](prompts/PRD-U01.md) | 工作台、长文阅读与说明校正 | [U01](PLAN.md#prd-u01) → [U02](PLAN.md#prd-u02) → [U03](PLAN.md#prd-u03) | 6 | A03、B05、C01、00、A02、A01、A05、B07、D01、D04 | 未启动 |
| [PRD-Z](prompts/PRD-Z.md) | 同一候选联合验收 | [Z](PLAN.md#prd-z) | 1 | A01、A05、C01、D04、U01 | 未启动 |

表内前置按主责编号去重。同组依赖按左至右落实。B07 和 Z 各自独立验收。Z 交付后由总调度独立终审、复核必要纠偏并交付 `reports/FINAL-REVIEW.md`。工具箱单独立项。

## 已交付记录

| 任务 | 交付 | 回执提交 | 状态与报告 |
|---|---|---|---|
| [PRD-00](PLAN.md#prd-00) | 固定候选、整改范围和验证基线 | `d698b70a` | 已完成（2026-12-26，中等推理执行者，[报告](reports/PRD-00.md)） |
| [PRD-B01](PLAN.md#prd-b01) | 统一虚构样本、改前基线和评测口径 | `b2202d56` | 已完成（2026-12-26，中等推理执行者，[报告](reports/PRD-B01.md)） |
| [PRD-B02](PLAN.md#prd-b02) | 一次核对数字账号与编号文字出站 | `9735c1c1` | 已完成（2026-12-26，中等推理执行者，[报告](reports/PRD-B02.md)） |
| [PRD-B03](PLAN.md#prd-b03) | 统一保留词审批和局部放行范围 | `83d02740` | 已完成（2026-12-26，中等推理执行者，[报告](reports/PRD-B03.md)） |
| [PRD-A02](PLAN.md#prd-a02) | 闭合账号找回和历史原件授权 | `29db4853` | 已完成（2026-12-26，中等推理执行者，[报告](reports/PRD-A02.md)） |
| [PRD-A03](PLAN.md#prd-a03) | 统一外发审计、正文留存和异常日志 | `dd8a9f95` | 已完成（2026-12-26，中等推理执行者，[报告](reports/PRD-A03.md)） |

前序回执按交付时的范围保留。未决业务条件、遗留失败与后续跨项验证须逐项核实。任务完成数只反映交接进度。
