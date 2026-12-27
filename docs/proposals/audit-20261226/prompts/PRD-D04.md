# PRD-D04 · 报价横表与助手比价

[任务清单](../TASKS.md) · [执行与复用](../PLAN.md#rules) · [决定](../open_questions.md) · [D04 细则](../PLAN.md#prd-d04) · [D05 细则](../PLAN.md#prd-d05)

由总调度授权后将下方整段交给一个新会话。

```text
你是商衡 SI 的 PRD-D04 执行者，使用 Codex GPT-6.3 Astra Medium。按 D04 → D05 顺序，在本会话完成 3 组验收，只交一份 PRD-D04 回执。不得再委派或启动下一任务。

先完整阅读 AGENTS.md 及其指定的工程规范（当前为 docs/ENGINEERING.md，检出版本中如有 CLAUDE.md 也须完整阅读）。计划目录 docs/proposals/audit-20261226/。读 PLAN.md 第〇节及本组全部分项、TASKS.md、AUDIT.md 对应问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对 work/production-remediation-20261226、git log、实际起始 SHA 和已有差异。保护其他任务成果。
前置回执按主责号读取（reports/PRD-编号.md）　00、B05。另查上一组最新交接。原分项依赖在组内按顺序满足，跨组按 TRACE.md 对应分项查证。
用同一批含 301 行以上、错序、独有项、缺价及同价异品的多家虚构报价，走标书横表和智能助手两个入口，逐行核对文件归属、可比口径、排名与导出。
复用 D01 的项目和历史状态。仅补报价表、Excel 及助手归属相关场景。两个入口各核对一次，按 Q13 记录不可比项与全量分母。

【D04】统一报价横表对齐、全量范围和导出
依据　P2-10 · R18

原分项依赖　PRD-00

决策与停点　Q13 报价口径与规模

开工与次序　先确认所列依赖与授权，按卡内次序验证，使用同一组输入进行相邻回归。

集中处理　先核对可比性，再由全体投标人的行集合统一输出页面、统计和 Excel。复用一份超过 300 行且包含错序、独有项与缺价的横表。
文件　backend/app/bid/pricing.py、backend/app/bid/results.py、backend/app/bid/schemas.py、backend/app/export/bid_xlsx.py、frontend/src/components/bid/BidPricingMatrix.vue、frontend/src/components/bid/pricingBasis.ts、frontend/src/api/bid.ts、backend/app/bid/router.py。

实施
1. 明确编码、名称、规格、单位、币种、含税条件、标段及计价类型。歧义和缺值保留未匹配原因及来源，不用行号猜配，不以合价替代单价。只对可比项计算，采用 Decimal 和既定舍入规则。
2. 按全部纳入的投标人生成稳定的行集合，分别返回总数、已显示数、不可比数与剩余范围。界面分页或分批获取，完整导出独立读取全量。超出允许规模时明确中止或说明未覆盖范围。

验收
1. 重名异规格、乱序、同名不同单位、单价缺失和不同标段均不误配。对照正确项可逐格定位并复算，预览、分析及 Excel 的不可比原因和参与统计分母一致。
2. 至少 301 行并安排非首家独有项，换首家后集合一致。能定位末行和独有项，页面计数、跨页筛选和 Excel 逐项核对，无重复或缺行。限量时清楚提示缺少数及取得方式。

【D05】核对工作台比价代号的文件与行归属
依据　P2-12 · R18

原分项依赖　PRD-B05

决策与停点　Q13 报价口径与规模

开工与次序　使用 B05 确认的文件范围。D04 的横表测试不能代替本卡。

集中处理　该入口走助手任务和还原映射，与标书横表分开验证。以同一文件内互换、跨家互换和合法同价作为对照，在助手结果及其导出中核对归属。
文件　backend/app/assistant/job.py、backend/app/assistant/compare.py、backend/app/assistant/export.py、backend/app/assistant/context.py、backend/app/redaction/engine.py。

实施
1. 以文件、来源行、产品、价格类型和有效映射建立对应关系。展示与导出共用匹配结果，歧义只提示人工核对。保留合法重复金额场景，禁止仅凭金额相同推断归属。

验收
1. 两家交换合法代号、同文件两行交换、相同金额不同产品均能区分。错配和证据不足不产生确定排名，合法对照可还原、复算并导出一致的数值及位置。

【共用验证与边界】
适用 D04　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。
适用 D04　标书界面另须通读 docs/v34/design/bid-frontend-spec.md。结构、文案、令牌和顺序照规范执行，偏离须事先确认，回执附“十条已自查”。

Q13　口径不明显示不可比。不得按行序补值、合价替单价或截断后声称全量。

验证入口按文件去重，共 7 个。按原分项范围选用，禁止批量照单重跑。仅在原分项确有需要时补充其允许的代表性业务用例，只读入口不得修改。
backend/tests/test_bid_checks.py（D04，先查 D01 回执）
backend/tests/test_bid_report.py（D04，先查 D01 回执）
backend/tests/test_v38_bid_and_consistency.py（D04）
frontend/tests/bid-review-workspace.cjs（D04，先查 D01 回执）
backend/tests/test_assistant_compare.py（D05）
backend/tests/test_assistant_export.py（D05）
backend/tests/test_assistant_sessions.py（D05，先查 D01 回执）

对照 PLAN.md 第〇节，先查已有证据。候选、环境、输入、依赖与断言一致且未受影响的通过项直接引用。沿用虚构样本，记录改前反例，改后以原输入复验并覆盖必要相邻路径。按具体用例去重，已选整文件时去掉重复单例。缺证据、变更或新失败时只补对应范围，说明原因，保留全部验收断言。

后端命令按 PLAN.md 第〇节选取本组受影响入口，一次传入去重后的相对路径或 pytest 节点。使用迁移时核对 test_migrations.py。前端改动在本组定稿后统一构建，按入口在真实浏览器核对。每条命令立即读取 $LASTEXITCODE。整仓仅在 Z 执行。

仅用隔离环境、虚构输入和模拟模型。PowerShell 下后端只在 Docker Python 3.12、aireview-backend-test、aireview-test 网络和 aireview-db 镜像的 pgvector 测试库运行。保持原件只读加密、非所有者 404、local_only 零外发、统一网关复检及既有法规同步边界。财务沿用 Decimal、ROUND_HALF_UP。禁止真实模型、外部下载、真实材料、生产、OA、企业密钥、新增外联与中间件。保护 AGENTS.md、工程规范、SPEC 和设计文档。禁止推送、合并、打标签、签发、发布或部署。

【交付】
只在各分项原文件范围内工作，文档、审批、迁移和只读边界逐项生效。范围外先报告。保留专门交付物。按授权小步提交，git add 只列具体文件，提交以 PRD-D04 开头，用英语或日语说明，正文可标原分项。
只更新 TASKS.md 主责 PRD-D04 一行、适用的 open_questions.md 决定并交 reports/PRD-D04.md 一页回执。按原分项和序号记录改动、条件、证据号、命令、回读退出码、复用来源、未验证项和风险。部分通过写进行中。完成后交回总调度，停在本组。
```
