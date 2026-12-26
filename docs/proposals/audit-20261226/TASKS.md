# 商衡 SI · 生产整改任务清单

[集中整改计划](PLAN.md#rules) · [审核报告](AUDIT.md) · [旧卡编号对照](TRACE.md#old-ids) · [待决事项](open_questions.md) · [独立工具箱](toolbox/TASKS.md)

**主线由 53 张调整为 27 张，均待确认。** 当前只按本表派发。点击编号看范围，点击提示词交给一个执行者。同一张卡内的多个问题集中实施，每一条结果单独记录。旧卡号仅供查询。

建议先做 [PRD-00](prompts/PRD-00.md)，随后先固定 [B01 的标注和分母](prompts/PRD-B01.md)，尽早处理 B02、B03、A02 和 A03。默认串行，表内顺序便于查找，[建议窗口](PLAN.md#rules)给出实际派工次序。依赖栏省略 PRD 前缀，列完成整卡所需的直接前置结果。能提前做的部分见各卡“开工与次序”，不能提前将整卡标为通过。

[总调度开工提示词](KICKOFF.md)规定每卡新建一个独立执行任务，采用 GPT-6.3 Astra · medium。总调度使用 GPT-6.3 Astra · Ultra，全部完成后统一复核。量级指改动面，不是人日。正式执行时只在本表回写进度，一卡一份报告。新发现重叠先核依赖、授权和实测依据，按计划第〇节合并到原负责卡，避免重复派发。

| 序 | 编号 | 交付 | 依赖 | 量级 | 执行任务 | 总调度与终审 | 可以验收的结果 | 执行 | 状态与报告 |
|---:|---|---|---|---|---|---|---|---|---|
| 01 | [PRD-00](PLAN.md#prd-00) | 固定候选、整改范围和验证基线 | 无 | 小 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 34 项均有基线处置，分支和授权明确 | [提示词](prompts/PRD-00.md) | 已完成（2026-12-26，中等推理执行者，[报告](reports/PRD-00.md)） |
| 02 | [PRD-A01](PLAN.md#prd-a01) | 补齐主线和 PR 的可核验 CI | 00 | 中 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 检查与提交逐一对应，失败能阻断 | [提示词](prompts/PRD-A01.md) | 待确认，未启动 |
| 03 | [PRD-A02](PLAN.md#prd-a02) | 闭合账号找回和历史原件授权 | 00 | 大 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 本人可恢复，管理员不能单方接管 | [提示词](prompts/PRD-A02.md) | 已完成（2026-12-26，中等推理执行者，[报告](reports/PRD-A02.md)） |
| 04 | [PRD-A03](PLAN.md#prd-a03) | 统一外发审计、正文留存和异常日志 | 00 | 大 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 非本人无正文，存量可清理，失败不回显 | [提示词](prompts/PRD-A03.md) | 已完成（2026-12-26，中等推理执行者，[报告](reports/PRD-A03.md)） |
| 05 | [PRD-A04](PLAN.md#prd-a04) | 统一升级预检、配置保护和业务恢复 | 00 | 大 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 缺条件先停，假健康不报成功，能恢复 | [提示词](prompts/PRD-A04.md) | 待确认，未启动 |
| 06 | [PRD-A05](PLAN.md#prd-a05) | 修复独立发票工具水印渲染 | 00 | 小 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 水印按文字显示，预览和打印一致 | [提示词](prompts/PRD-A05.md) | 待确认，未启动 |
| 07 | [PRD-A06](PLAN.md#prd-a06) | 核准制品许可并校正随包声明 | 00 | 大 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 每类制品有一致声明和分发判断 | [提示词](prompts/PRD-A06.md) | 待确认，未启动 |
| 08 | [PRD-B01](PLAN.md#prd-b01) | 统一虚构样本、改前基线和评测口径 | 00 | 中 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 错位、漏答与重复命中能被分别计量 | [提示词](prompts/PRD-B01.md) | 已完成（2026-12-26，中等推理执行者，[报告](reports/PRD-B01.md)） |
| 09 | [PRD-B02](PLAN.md#prd-b02) | 一次核对数字账号与编号文字出站 | B01 | 中 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 数字与编号均无未授权原值，条号可回查 | [提示词](prompts/PRD-B02.md) | 已完成（2026-12-26，中等推理执行者，[报告](reports/PRD-B02.md)） |
| 10 | [PRD-B03](PLAN.md#prd-b03) | 统一保留词审批和局部放行范围 | B01 | 大 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 个人决定不跨人，单点确认不跨位置 | [提示词](prompts/PRD-B03.md) | 已完成（2026-12-26，中等推理执行者，[报告](reports/PRD-B03.md)） |
| 11 | [PRD-B04](PLAN.md#prd-b04) | 让图片区域、OCR 计数和覆盖说明一致 | B01 | 中 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 图文不越区，已识别和待核对得上 | [提示词](prompts/PRD-B04.md) | 待确认，未启动 |
| 12 | [PRD-B05](PLAN.md#prd-b05) | 让所选文件约束检索、校验和历史报告 | B01 | 大 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 只选 A 不混 B，追加 C 不改旧报告 | [提示词](prompts/PRD-B05.md) | 待确认，未启动 |
| 13 | [PRD-B06](PLAN.md#prd-b06) | 冻结排队规则与实际请求的还原依据 | A03、B05 | 大 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 规则不漂移，历史代号不被新材料改写 | [提示词](prompts/PRD-B06.md) | 待确认，未启动 |
| 14 | [PRD-B07](PLAN.md#prd-b07) | 独立复验最终请求、权限和历史还原 | B01、A03、B02、B03、B04、B05、B06 | 中 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 模拟实收、拦截、授权和回放逐项对应 | [提示词](prompts/PRD-B07.md) | 待确认，未启动 |
| 15 | [PRD-C01](PLAN.md#prd-c01) | 统一请求分段预算与逐要求覆盖 | B05、B06 | 大 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 请求不超预算，漏答不被合并成通过 | [提示词](prompts/PRD-C01.md) | 待确认，未启动 |
| 16 | [PRD-C02](PLAN.md#prd-c02) | 让增量复审继承缺口并复评移位改字 | C01 | 中 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 未补不销项，移位改字触发复评 | [提示词](prompts/PRD-C02.md) | 待确认，未启动 |
| 17 | [PRD-C03](PLAN.md#prd-c03) | 核实引文位置和跨段冲突依据 | B05、C01 | 大 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 逐字核实有唯一依据，冲突能回查两端 | [提示词](prompts/PRD-C03.md) | 待确认，未启动 |
| 18 | [PRD-C04](PLAN.md#prd-c04) | 贯通请求配额、流式解析和中断恢复 | B06、C01 | 大 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 抢额只发一次，空白帧不重试，重启不重发 | [提示词](prompts/PRD-C04.md) | 待确认，未启动 |
| 19 | [PRD-D01](PLAN.md#prd-d01) | 从多份招标材料提取要求并逐条判定 | 00 | 大 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 交换文件和要求顺序，提取及判定不变 | [提示词](prompts/PRD-D01.md) | 待确认，未启动 |
| 20 | [PRD-D02](PLAN.md#prd-d02) | 核准证照候选、补查完整性和严重项依据 | 00 | 大 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 短页可召回，漏答不升级，缺证不定严重 | [提示词](prompts/PRD-D02.md) | 待确认，未启动 |
| 21 | [PRD-D03](PLAN.md#prd-d03) | 统一证据处置、待核计数和导出 | D01、D02 | 大 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 新增证据重新待核，历史和导出数字一致 | [提示词](prompts/PRD-D03.md) | 待确认，未启动 |
| 22 | [PRD-D04](PLAN.md#prd-d04) | 统一报价横表对齐、全量范围和导出 | 00 | 大 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 不可比不混算，第 301 行和独有项可查 | [提示词](prompts/PRD-D04.md) | 待确认，未启动 |
| 23 | [PRD-D05](PLAN.md#prd-d05) | 核对工作台比价代号的文件与行归属 | B05 | 中 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 跨家或跨行换码不产生确定排名 | [提示词](prompts/PRD-D05.md) | 待确认，未启动 |
| 24 | [PRD-U01](PLAN.md#prd-u01) | 把审核范围、实发记录和关键提示放在同一工作台核对 | A03、B06、C01 | 大 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 三种视图区分清楚，提示对比度达标 | [提示词](prompts/PRD-U01.md) | 待确认，未启动 |
| 25 | [PRD-U02](PLAN.md#prd-u02) | 集中优化长正文、大表和 PDF 定位 | 00 | 大 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 最后一次跳转准确，返回不漂移，有前后实测 | [提示词](prompts/PRD-U02.md) | 待确认，未启动 |
| 26 | [PRD-U03](PLAN.md#prd-u03) | 逐项核定并校正 13 处说明差异 | A02、A04、A06、B07、C01、C03、D03、D04 | 中 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 13 项各有依据、处置和未决责任人 | [提示词](prompts/PRD-U03.md) | 待确认，未启动 |
| 27 | [PRD-Z](PLAN.md#prd-z) | 冻结同一候选并联合验收 | A01、A05、C02、C04、D05、U01、U02、U03 | 大 | GPT-6.3 Astra · medium | GPT-6.3 Astra · Ultra | 主线有逐项放行判断，未测与阻断清晰 | [提示词](prompts/PRD-Z.md) | 待确认，未启动 |
