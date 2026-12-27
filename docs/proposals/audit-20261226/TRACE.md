# 商衡 SI · 审核问题与整改任务对照

[报告全文](AUDIT.md) · [计划规则](PLAN.md#rules) · [主线状态表](TASKS.md) · [待决事项](open_questions.md) · [工具箱](toolbox/TASKS.md)

按问题号查看原始证据，按原分项查看实施边界，按主责编号定位新回执。只派发[任务清单](TASKS.md)中的当前任务。B07 跨项复验、U03 校正说明、Z 全局收口均保留独立结论。旧编号见[合并对照](#old-ids)。问题完成须有主责卡与适用联验的证据，未获准执行的确认项留在待决表。

## P1 · 生产阻断或重大数据风险（15 项）

| 问题 | 审核发现 | 原分项 | 主责任务 |
|---|---|---|---|
| [P1-01](AUDIT.md#p1-01) | 独立纯数字账号可能漏过不确定项识别 | [PRD-B02](PLAN.md#prd-b02) | [PRD-B02](reports/PRD-B02.md) |
| [P1-02](AUDIT.md#p1-02) | DOCX 自动编号中的自由文字可能在脱敏后重新加入正文 | [PRD-B02](PLAN.md#prd-b02) | [PRD-B02](reports/PRD-B02.md) |
| [P1-03](AUDIT.md#p1-03) | 两人的术语保留决定自动影响其他用户 | [PRD-B03](PLAN.md#prd-b03) | [PRD-B03](reports/PRD-B03.md) |
| [P1-04](AUDIT.md#p1-04) | 针对一个位置的发送确认可能扩大为全任务同值豁免 | [PRD-B03](PLAN.md#prd-b03) | [PRD-B03](reports/PRD-B03.md) |
| [P1-05](AUDIT.md#p1-05) | 外发审计长期存储请求和响应正文，普通审计权限可读取 | [PRD-A03](PLAN.md#prd-a03) | [PRD-A03](reports/PRD-A03.md) |
| [P1-06](AUDIT.md#p1-06) | 只选择部分文件审核，范本、校验和报告仍可能混入其他材料 | [PRD-B05](PLAN.md#prd-b05) | [PRD-B05](prompts/PRD-B05.md) |
| [P1-07](AUDIT.md#p1-07) | 长合同分段漏答可能在合并后消失，最终显示审核完成 | [PRD-C01](PLAN.md#prd-c01)、[PRD-C02](PLAN.md#prd-c02) | [PRD-C01](prompts/PRD-C01.md) |
| [P1-08](AUDIT.md#p1-08) | 同类实质性要求共用第一条参数，顺序可能改变否决判断 | [PRD-D01](PLAN.md#prd-d01) | [PRD-D01](prompts/PRD-D01.md) |
| [P1-09](AUDIT.md#p1-09) | 多文件章节状态串用，要求去重丢失比较符号和小数点 | [PRD-D01](PLAN.md#prd-d01) | [PRD-D01](prompts/PRD-D01.md) |
| [P1-10](AUDIT.md#p1-10) | 重复模型补查漏答时，旧提示可能升级为严重项 | [PRD-D02](PLAN.md#prd-d02) | [PRD-D01](prompts/PRD-D01.md) |
| [P1-11](AUDIT.md#p1-11) | 同一对投标人的新增证据会继承旧排除决定 | [PRD-D03](PLAN.md#prd-d03) | [PRD-D01](prompts/PRD-D01.md) |
| [P1-12](AUDIT.md#p1-12) | 账号管理员可自行指定临时密码，可能以任务所有者身份读取原件 | [PRD-A02](PLAN.md#prd-a02) | [PRD-A02](reports/PRD-A02.md) |
| [P1-13](AUDIT.md#p1-13) | 有升级工作流，当前主线缺少可核验的持续集成结果 | [PRD-A01](PLAN.md#prd-a01) | [PRD-A01](prompts/PRD-A01.md) |
| [P1-14](AUDIT.md#p1-14) | 两条升级路径的包来源验证和备份要求不一致 | [PRD-A04](PLAN.md#prd-a04) | [PRD-A01](prompts/PRD-A01.md) |
| [P1-15](AUDIT.md#p1-15) | 产品许可声明互相冲突，商业分发前缺少按实际制品核对的依赖清单 | [PRD-A06](PLAN.md#prd-a06) | [PRD-A05](prompts/PRD-A05.md) |

## P2 · 功能与结果缺陷（17 项）

| 问题 | 审核发现 | 原分项 | 主责任务 |
|---|---|---|---|
| [P2-01](AUDIT.md#p2-01) | 新增材料可能改变历史轮次的还原结果 | [PRD-B06](PLAN.md#prd-b06) | [PRD-B05](prompts/PRD-B05.md) |
| [P2-02](AUDIT.md#p2-02) | DOCX 内嵌图片识别失败也可能计入成功提示 | [PRD-B04](PLAN.md#prd-b04) | [PRD-B04](prompts/PRD-B04.md) |
| [P2-03](AUDIT.md#p2-03) | 应用日志已有保护，服务器及数据库异常仍缺少端到端验证 | [PRD-A03](PLAN.md#prd-a03) | [PRD-A03](reports/PRD-A03.md) |
| [P2-04](AUDIT.md#p2-04) | “引文已核实”的判定宽于提示词要求，定位可能指向错误位置 | [PRD-C03](PLAN.md#prd-c03) | [PRD-C01](prompts/PRD-C01.md) |
| [P2-05](AUDIT.md#p2-05) | 排队期间规则变化可能导致执行版本与报告版本不同 | [PRD-B06](PLAN.md#prd-b06) | [PRD-B05](prompts/PRD-B05.md) |
| [P2-06](AUDIT.md#p2-06) | 增量复审可能把移位并修改的条款描述为“文字未改” | [PRD-C02](PLAN.md#prd-c02) | [PRD-C01](prompts/PRD-C01.md) |
| [P2-07](AUDIT.md#p2-07) | 超长单元格可能突破分段预算，跨段矛盾缺少统一核查 | [PRD-C01](PLAN.md#prd-c01)、[PRD-C03](PLAN.md#prd-c03) | [PRD-C01](prompts/PRD-C01.md) |
| [P2-08](AUDIT.md#p2-08) | 并发配额缺少原子预占，任务恢复时可能重复发送 | [PRD-C04](PLAN.md#prd-c04) | [PRD-C01](prompts/PRD-C01.md) |
| [P2-09](AUDIT.md#p2-09) | 流式审核首帧仅含空白时可能误报响应异常并重试 | [PRD-C04](PLAN.md#prd-c04) | [PRD-C01](prompts/PRD-C01.md) |
| [P2-10](AUDIT.md#p2-10) | 报价横表可能将不同分项或计价口径配在一起，超过 300 项时静默截断 | [PRD-D04](PLAN.md#prd-d04) | [PRD-D04](prompts/PRD-D04.md) |
| [P2-11](AUDIT.md#p2-11) | 证照短页保底条件不可达，模型与本地证书严重项门槛不统一 | [PRD-D02](PLAN.md#prd-d02) | [PRD-D01](prompts/PRD-D01.md) |
| [P2-12](AUDIT.md#p2-12) | 工作台智能比价未充分校验价格代号的来源归属 | [PRD-D05](PLAN.md#prd-d05) | [PRD-D04](prompts/PRD-D04.md) |
| [P2-13](AUDIT.md#p2-13) | 独立发票打印工具仍将水印内容拼接为 HTML | [PRD-A05](PLAN.md#prd-a05) | [PRD-A05](prompts/PRD-A05.md) |
| [P2-14](AUDIT.md#p2-14) | 评测命中条件宽松，无法据现有分数判断严重误报、漏报和还原质量 | [PRD-B01](PLAN.md#prd-b01) | [PRD-B01](reports/PRD-B01.md) |
| [P2-15](AUDIT.md#p2-15) | 升级成功判据偏向端口可达，回退缺少业务一致性验证 | [PRD-A04](PLAN.md#prd-a04) | [PRD-A01](prompts/PRD-A01.md) |
| [P2-16](AUDIT.md#p2-16) | “模型看到的”可能显示当前映射重建内容，读取失败时可能显示原文 | [PRD-U01](PLAN.md#prd-u01) | [PRD-U01](prompts/PRD-U01.md) |
| [P2-17](AUDIT.md#p2-17) | 超长节点整段展开、表格与 PDF 跳转仍有卡顿和错失定位的风险 | [PRD-U02](PLAN.md#prd-u02) | [PRD-U01](prompts/PRD-U01.md) |

## P3 · 可读性与效率优化（2 项）

| 问题 | 审核发现 | 原分项 | 主责任务 |
|---|---|---|---|
| [P3-01](AUDIT.md#p3-01) | 工作台操作提示字号偏小、对比度不足，现有样式检查不能识别 | [PRD-U01](PLAN.md#prd-u01) | [PRD-U01](prompts/PRD-U01.md) |
| [P3-02](AUDIT.md#p3-02) | 标书历史摘要与结果页使用不同的计数口径 | [PRD-D03](PLAN.md#prd-d03) | [PRD-D01](prompts/PRD-D01.md) |

<a id="doc-diff"></a>
## 文档差异与负责卡

W01–W13 按[报告 A7 的 13 行顺序](AUDIT.md#a7)编号。由 [PRD-U03](PLAN.md#prd-u03) 一次登记与核定，在 PRD-U01 回执中按负责分项实际结论校正可改说明。受保护文件交 [PRD-Z](PLAN.md#prd-z) 提交建议，保留审批停点。

| 差异 | 文档主题 | 证据分项 | 验收所需判断 | 责任任务 |
|---|---|---|---|---|
| W01 | AGENTS 当前阶段与分支 | [PRD-00](PLAN.md#prd-00)、[PRD-U03](PLAN.md#prd-u03) | 记录实际候选和已批准的开发线，旧规则移交负责人处理 | [PRD-00](reports/PRD-00.md)、[PRD-U01](prompts/PRD-U01.md) |
| W02 | CLAUDE 与 SPEC 版本、迁移 | [PRD-00](PLAN.md#prd-00)、[PRD-U03](PLAN.md#prd-u03)、[PRD-Z](PLAN.md#prd-z) | 核对真实 head 和发行物，保留受保护文档修订建议 | [PRD-00](reports/PRD-00.md)、[PRD-U01](prompts/PRD-U01.md)、[PRD-Z](prompts/PRD-Z.md) |
| W03 | 桌面源码及已发行版本 | [PRD-U03](PLAN.md#prd-u03)、[PRD-Z](PLAN.md#prd-z) | 核对安装包、源码版本和三语用户说明 | [PRD-U01](prompts/PRD-U01.md)、[PRD-Z](prompts/PRD-Z.md) |
| W04 | 文本框、图片及非正文边界 | [PRD-B04](PLAN.md#prd-b04)、[PRD-B07](PLAN.md#prd-b07) | 按来源验证外发和未覆盖提示 | [PRD-B04](prompts/PRD-B04.md)、[PRD-B07](prompts/PRD-B07.md) |
| W05 | 系统提示词版本 | [PRD-B06](PLAN.md#prd-b06) | 按实际模板摘要和排队版确认 | [PRD-B05](prompts/PRD-B05.md) |
| W06 | 分段上限、跨段核对 | [PRD-C01](PLAN.md#prd-c01)、[PRD-C03](PLAN.md#prd-c03) | 修正上限实现，新增一致性能力独立披露 | [PRD-C01](prompts/PRD-C01.md) |
| W07 | 会话审核只用所选文件 | [PRD-B05](PLAN.md#prd-b05)、[PRD-B07](PLAN.md#prd-b07) | 范围贯穿正文、检索、校验、回执、历史报告 | [PRD-B05](prompts/PRD-B05.md)、[PRD-B07](prompts/PRD-B07.md) |
| W08 | 证照短页保底 | [PRD-D02](PLAN.md#prd-d02) | 完整入口和证据门槛联验 | [PRD-D01](prompts/PRD-D01.md) |
| W09 | 跨家线索严重度和人工状态 | [PRD-D03](PLAN.md#prd-d03) | 记录实际人工处置与重算规则 | [PRD-D01](prompts/PRD-D01.md) |
| W10 | Word、Excel 和澄清导出 | [PRD-D04](PLAN.md#prd-d04)、[PRD-D03](PLAN.md#prd-d03) | 按产物核对实际权限、范围和统计 | [PRD-D04](prompts/PRD-D04.md)、[PRD-D01](prompts/PRD-D01.md) |
| W11 | 非所有者隔离及账号恢复 | [PRD-A02](PLAN.md#prd-a02)、[PRD-A03](PLAN.md#prd-a03) | 区分直接访问控制、身份恢复与审计查阅 | [PRD-A02](reports/PRD-A02.md)、[PRD-A03](reports/PRD-A03.md) |
| W12 | 升级备份、快照与站点配置 | [PRD-A04](PLAN.md#prd-a04) | 人工快照确认与自动签名检查分列，按 VM 实测补说明 | [PRD-A01](prompts/PRD-A01.md) |
| W13 | 授权声明、关于页与 FFmpeg | [PRD-A06](PLAN.md#prd-a06)、[PRD-U03](PLAN.md#prd-u03) | 以权利人确认和实际清单为准，按制品交付 | [PRD-A05](prompts/PRD-A05.md)、[PRD-U01](prompts/PRD-U01.md) |

## 三个月原始预算分解

每项预算只算一次。表中保留原分项对应关系。R22 的游客工具箱单独立项、单独验收，未获批准时不占主线关键路径。

| 路线 | 交付目标 | 周次 | 人日 | 对应任务 |
|---|---|---|---:|---|
| <a id="r01"></a>R01 | 冻结验收基线 | 1–2 | 2 | [PRD-00](PLAN.md#prd-00) |
| <a id="r02"></a>R02 | 建立默认分支和 PR 检查 | 1–2 | 3–5 | [PRD-A01](PLAN.md#prd-a01) |
| <a id="r03"></a>R03 | 账号找回与外发审计分权 | 1–2 | 5–7 | [PRD-A02](PLAN.md#prd-a02)、[PRD-A03](PLAN.md#prd-a03) |
| <a id="r04"></a>R04 | 签名升级、配置保护与恢复 | 1–2 | 4–6 | [PRD-A04](PLAN.md#prd-a04) |
| <a id="r05"></a>R05 | 独立水印及许可清单 | 1–2 | 2–3 | [PRD-A05](PLAN.md#prd-a05)、[PRD-A06](PLAN.md#prd-a06) |
| <a id="r06"></a>R06 | 数字与编号全链路检查 | 3–5 | 5–7 | [PRD-B02](PLAN.md#prd-b02) |
| <a id="r07"></a>R07 | 保留词审批和单次确认 | 3–5 | 3–4 | [PRD-B03](PLAN.md#prd-b03) |
| <a id="r08"></a>R08 | 统一审核范围与历史还原 | 3–5 | 7–10 | [PRD-B05](PLAN.md#prd-b05)、[PRD-B06](PLAN.md#prd-b06) |
| <a id="r09"></a>R09 | 图片区域和 OCR 覆盖 | 3–5 | 4–6 | [PRD-B04](PLAN.md#prd-b04) |
| <a id="r10"></a>R10 | 虚构样本、异常记录和回放 | 3–5 | 4–6 | [PRD-A03](PLAN.md#prd-a03)、[PRD-B01](PLAN.md#prd-b01)、[PRD-B07](PLAN.md#prd-b07) |
| <a id="r11"></a>R11 | 引用分级与原文核实 | 6–8 | 4–6 | [PRD-C03](PLAN.md#prd-c03) |
| <a id="r12"></a>R12 | 分段预算与缺口继承 | 6–8 | 5–7 | [PRD-C01](PLAN.md#prd-c01)、[PRD-C02](PLAN.md#prd-c02) |
| <a id="r13"></a>R13 | 固定规则与识别移位改字 | 6–8 | 4–6 | [PRD-B06](PLAN.md#prd-b06)、[PRD-C02](PLAN.md#prd-c02) |
| <a id="r14"></a>R14 | 跨段合同事实核对 | 6–8 | 6–8 | [PRD-C03](PLAN.md#prd-c03) |
| <a id="r15"></a>R15 | 调用配额与中断恢复 | 6–8 | 4–6 | [PRD-C04](PLAN.md#prd-c04) |
| <a id="r16"></a>R16 | 逐文件、逐要求提取及判定 | 9–10 | 4–6 | [PRD-D01](PLAN.md#prd-d01) |
| <a id="r17"></a>R17 | 补查、证照和人工排除 | 9–10 | 5–7 | [PRD-D02](PLAN.md#prd-d02)、[PRD-D03](PLAN.md#prd-d03) |
| <a id="r18"></a>R18 | 报价对齐、覆盖及智能比价 | 9–10 | 6–9 | [PRD-D04](PLAN.md#prd-d04)、[PRD-D05](PLAN.md#prd-d05) |
| <a id="r19"></a>R19 | 统一历史、结果与报告计数 | 9–10 | 3–4 | [PRD-D03](PLAN.md#prd-d03) |
| <a id="r20"></a>R20 | 结果信息层级与可读性 | 11–12 | 3–5 | [PRD-U01](PLAN.md#prd-u01) |
| <a id="r21"></a>R21 | 长正文、大表与 PDF 定位 | 11–12 | 4–6 | [PRD-U02](PLAN.md#prd-u02) |
| <a id="r22"></a>R22 | 工具箱独立试点预算 | 11–12 | 5–8 | [TB-00 至 TB-Z，独立十卡](toolbox/TASKS.md) |
| <a id="r23"></a>R23 | 联合验收、说明校正与放行决策 | 11–12 | 5–7 | [PRD-U03](PLAN.md#prd-u03)、[PRD-Z](PLAN.md#prd-z) |

## 联合复核时如何销项

1. 从问题号打开原审查证据，回读主责卡报告，核对原始反例、正常对照和改后实测是否对应同一语义。
2. 外发与历史回放另看 [B07](PLAN.md#prd-b07)。评测分母与严格评分看 [B01](PLAN.md#prd-b01)。对照实际模拟请求、已授权范围和历史导出。
3. 将问题分为已证实修复、候选原已满足、有条件限制、未验或阻断。记录范围和依据，不靠已完成卡数推断风险清零。
4. 在 [Z](PLAN.md#prd-z) 分别核对内网使用、外发、模型与人工判断、商业分发、升级恢复和现场条件。工具箱只使用[独立验收](toolbox/PLAN.md#tb-z)。

<a id="old-ids"></a>
## 原 53 组验收去向

每行都保留原分项和该分项内的序号。末列为唯一主责回执编号。已交付的 6 项保留原回执，B04 接续，余下 20 项归入 9 个任务。

| 原卡号 | 原交付内容 | 原分项 | 验收序号 | 主责回执 |
|---|---|---|---:|---|
| PRD-00 | 固定候选与验收边界 | [PRD-00](PLAN.md#prd-00) | 1 | [PRD-00](reports/PRD-00.md) |
| PRD-A-01 | 让默认分支与合并请求有可核验的检查 | [PRD-A01](PLAN.md#prd-a01) | 1 | [PRD-A01](prompts/PRD-A01.md) |
| PRD-A-02 | 确定账号找回与历史原件的信任边界 | [PRD-A02](PLAN.md#prd-a02) | 1 | [PRD-A02](reports/PRD-A02.md) |
| PRD-A-03 | 取消可被管理员掌握的替代登录凭据 | [PRD-A02](PLAN.md#prd-a02) | 2 | [PRD-A02](reports/PRD-A02.md) |
| PRD-A-04 | 分离外发统计权限与正文读取权限 | [PRD-A03](PLAN.md#prd-a03) | 1 | [PRD-A03](reports/PRD-A03.md) |
| PRD-A-05 | 保护外发记录并处理存量与到期清理 | [PRD-A03](PLAN.md#prd-a03) | 2 | [PRD-A03](reports/PRD-A03.md) |
| PRD-A-06 | 约束日志、异常与失败返回的内容 | [PRD-A03](PLAN.md#prd-a03) | 3 | [PRD-A03](reports/PRD-A03.md) |
| PRD-A-07 | 让实际服务器升级入口强制核验签名 | [PRD-A04](PLAN.md#prd-a04) | 1 | [PRD-A01](prompts/PRD-A01.md) |
| PRD-A-08 | 保留站点定制并明确配置冲突处理 | [PRD-A04](PLAN.md#prd-a04) | 2 | [PRD-A01](prompts/PRD-A01.md) |
| PRD-A-09 | 把升级成功绑定到可用性与恢复演练 | [PRD-A04](PLAN.md#prd-a04) | 3 | [PRD-A01](prompts/PRD-A01.md) |
| PRD-A-10 | 统一独立发票工具的水印文本渲染 | [PRD-A05](PLAN.md#prd-a05) | 1 | [PRD-A05](prompts/PRD-A05.md) |
| PRD-A-11 | 校正关于页和分发包的许可说明 | [PRD-A06](PLAN.md#prd-a06) | 1 | [PRD-A05](prompts/PRD-A05.md) |
| PRD-A-12 | 为每类实际交付物建立许可证据 | [PRD-A06](PLAN.md#prd-a06) | 2 | [PRD-A05](prompts/PRD-A05.md) |
| PRD-B-01 | 固定虚构样本与端到端评测分母 | [PRD-B01](PLAN.md#prd-b01) | 1 | [PRD-B01](reports/PRD-B01.md) |
| PRD-B-02 | 补上独立数字账号和金额的识别路径 | [PRD-B02](PLAN.md#prd-b02) | 1 | [PRD-B02](reports/PRD-B02.md) |
| PRD-B-03 | 使自动编号自由文字进入统一脱敏 | [PRD-B02](PLAN.md#prd-b02) | 2 | [PRD-B02](reports/PRD-B02.md) |
| PRD-B-04 | 停止未审批术语跨用户自动保留 | [PRD-B03](PLAN.md#prd-b03) | 1 | [PRD-B03](reports/PRD-B03.md) |
| PRD-B-05 | 把一次发送确认约束到具体位置和版本 | [PRD-B03](PLAN.md#prd-b03) | 2 | [PRD-B03](reports/PRD-B03.md) |
| PRD-B-06 | 保留图文来源并统一非正文区域边界 | [PRD-B04](PLAN.md#prd-b04) | 1 | [PRD-B04](prompts/PRD-B04.md) |
| PRD-B-07 | 按真实 OCR 结果显示覆盖和签章待核 | [PRD-B04](PLAN.md#prd-b04) | 2 | [PRD-B04](prompts/PRD-B04.md) |
| PRD-B-08 | 统一选中文件、检索和引文的可用范围 | [PRD-B05](PLAN.md#prd-b05) | 1 | [PRD-B05](prompts/PRD-B05.md) |
| PRD-B-09 | 按轮冻结本地检查和导出依据 | [PRD-B05](PLAN.md#prd-b05) | 2 | [PRD-B05](prompts/PRD-B05.md) |
| PRD-B-10 | 按请求还原主体、金额和日期 | [PRD-B06](PLAN.md#prd-b06) | 2 | [PRD-B05](prompts/PRD-B05.md) |
| PRD-B-11 | 核验最终请求、原件和历史还原的一致性 | [PRD-B07](PLAN.md#prd-b07) | 1 | [PRD-B07](prompts/PRD-B07.md) |
| PRD-C-01 | 固定排队时的规则、提示词和公司要求 | [PRD-B06](PLAN.md#prd-b06) | 1 | [PRD-B05](prompts/PRD-B05.md) |
| PRD-C-02 | 分开逐字、近似、歧义与未找到的引文 | [PRD-C03](PLAN.md#prd-c03) | 1 | [PRD-C01](prompts/PRD-C01.md) |
| PRD-C-03 | 按完整请求预算切分超长单元格 | [PRD-C01](PLAN.md#prd-c01) | 1 | [PRD-C01](prompts/PRD-C01.md) |
| PRD-C-04 | 按要求和分段保存漏答与失败范围 | [PRD-C01](PLAN.md#prd-c01) | 2 | [PRD-C01](prompts/PRD-C01.md) |
| PRD-C-05 | 增量复审继承尚未补齐的缺口 | [PRD-C02](PLAN.md#prd-c02) | 1 | [PRD-C01](prompts/PRD-C01.md) |
| PRD-C-06 | 区分纯移动与移动后修改条款 | [PRD-C02](PLAN.md#prd-c02) | 2 | [PRD-C01](prompts/PRD-C01.md) |
| PRD-C-07 | 用两端可回查的合同事实复核跨段冲突 | [PRD-C03](PLAN.md#prd-c03) | 2 | [PRD-C01](prompts/PRD-C01.md) |
| PRD-C-08 | 为并发请求原子预占轮次配额 | [PRD-C04](PLAN.md#prd-c04) | 1 | [PRD-C01](prompts/PRD-C01.md) |
| PRD-C-09 | 按分组和分段恢复中断的审核 | [PRD-C04](PLAN.md#prd-c04) | 3 | [PRD-C01](prompts/PRD-C01.md) |
| PRD-C-10 | 容忍流式首帧空白和半个起始标记 | [PRD-C04](PLAN.md#prd-c04) | 2 | [PRD-C01](prompts/PRD-C01.md) |
| PRD-C-11 | 修正一对一评测和严重误判指标 | [PRD-B01](PLAN.md#prd-b01) | 2 | [PRD-B01](reports/PRD-B01.md) |
| PRD-D-01 | 按文件重置章节并单列覆盖分母 | [PRD-D01](PLAN.md#prd-d01) | 1 | [PRD-D01](prompts/PRD-D01.md) |
| PRD-D-02 | 保留阈值语义和全部要求出处 | [PRD-D01](PLAN.md#prd-d01) | 2 | [PRD-D01](prompts/PRD-D01.md) |
| PRD-D-03 | 按投标人和要求逐条计算响应 | [PRD-D01](PLAN.md#prd-d01) | 3 | [PRD-D01](prompts/PRD-D01.md) |
| PRD-D-04 | 按本次补查预期单元格验收模型结果 | [PRD-D02](PLAN.md#prd-d02) | 2 | [PRD-D01](prompts/PRD-D01.md) |
| PRD-D-05 | 按具体证据继承人工排除决定 | [PRD-D03](PLAN.md#prd-d03) | 1 | [PRD-D01](prompts/PRD-D01.md) |
| PRD-D-06 | 让证照短页保底在真实准备入口生效 | [PRD-D02](PLAN.md#prd-d02) | 1 | [PRD-D01](prompts/PRD-D01.md) |
| PRD-D-07 | 统一本地与模型的证书严重项门槛 | [PRD-D02](PLAN.md#prd-d02) | 3 | [PRD-D01](prompts/PRD-D01.md) |
| PRD-D-08 | 按规格、标段和计价口径对齐报价 | [PRD-D04](PLAN.md#prd-d04) | 1 | [PRD-D04](prompts/PRD-D04.md) |
| PRD-D-09 | 显示所有投标人的独有项及第 301 行之后的报价 | [PRD-D04](PLAN.md#prd-d04) | 2 | [PRD-D04](prompts/PRD-D04.md) |
| PRD-D-10 | 校验智能比价代号的文件与产品行归属 | [PRD-D05](PLAN.md#prd-d05) | 1 | [PRD-D04](prompts/PRD-D04.md) |
| PRD-D-11 | 统一历史、待办、结果与导出的计数 | [PRD-D03](PLAN.md#prd-d03) | 2 | [PRD-D01](prompts/PRD-D01.md) |
| PRD-U-01 | 区分本地原文、当前脱敏预览与本轮发送记录 | [PRD-U01](PLAN.md#prd-u01) | 1 | [PRD-U01](prompts/PRD-U01.md) |
| PRD-U-02 | 在命中处展开长段并保持大表位置 | [PRD-U02](PLAN.md#prd-u02) | 1 | [PRD-U01](prompts/PRD-U01.md) |
| PRD-U-03 | 让 PDF 远页优先并取消过时定位 | [PRD-U02](PLAN.md#prd-u02) | 2 | [PRD-U01](prompts/PRD-U01.md) |
| PRD-U-04 | 提高关键操作提示的对比度与阅读效率 | [PRD-U01](PLAN.md#prd-u01) | 2 | [PRD-U01](prompts/PRD-U01.md) |
| PRD-U-05 | 逐条裁决版本、产品承诺和运维说明差异 | [PRD-U03](PLAN.md#prd-u03) | 1 | [PRD-U01](prompts/PRD-U01.md) |
| PRD-U-06 | 按已验收结果校正文档与发行说明 | [PRD-U03](PLAN.md#prd-u03) | 2 | [PRD-U01](prompts/PRD-U01.md) |
| PRD-Z | 同一候选联合验收与发布判断 | [PRD-Z](PLAN.md#prd-z) | 1 | [PRD-Z](prompts/PRD-Z.md) |
