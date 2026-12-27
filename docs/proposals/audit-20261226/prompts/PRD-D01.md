# PRD-D01 · 招标要求、证照、严重项与人工处置

[任务清单](../TASKS.md) · [执行与复用](../PLAN.md#rules) · [决定](../open_questions.md) · [D01 细则](../PLAN.md#prd-d01) · [D02 细则](../PLAN.md#prd-d02) · [D03 细则](../PLAN.md#prd-d03)

由总调度授权后将下方整段交给一个新会话。

```text
你是商衡 SI 的 PRD-D01 执行者，使用 Codex GPT-6.3 Astra Medium。按 D01 → D02 → D03 顺序，在本会话完成 8 组验收，只交一份 PRD-D01 回执。不得再委派或启动下一任务。

先完整阅读 AGENTS.md 及其指定的工程规范（当前为 docs/ENGINEERING.md，检出版本中如有 CLAUDE.md 也须完整阅读）。计划目录 docs/proposals/audit-20261226/。读 PLAN.md 第〇节及本组全部分项、TASKS.md、AUDIT.md 对应问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对 work/production-remediation-20261226、git log、实际起始 SHA 和已有差异。保护其他任务成果。
前置回执按主责号读取（reports/PRD-编号.md）　00。另查上一组最新交接。原分项依赖在组内按顺序满足，跨组按 TRACE.md 对应分项查证。
复用同一组招标文件、补遗、投标人和证照。先逐要求判定，再补查并核准严重项，最后重算证据，核对处置继承与历史、工作台及 Word 计数。
一次准备项目，保留可恢复的初始输入，顺序交换和缺答等反例各自取独立副本。共用要求、结论、报告与工作台验证，按 Q12 分别核准证据与状态。

【D01】从多份招标材料提取要求并逐条判定
依据　P1-09、P1-08 · R16

原分项依赖　PRD-00

决策与停点　Q12 招投标判断及处置

开工与次序　先确认所列依赖与授权，按卡内次序验证，使用同一组输入进行相邻回归。

集中处理　复用同一组招标文件、补遗和双阈值承诺。先按文件重置章节并核对提取分母，再保留比较符与适用范围，最后按投标人和要求计算，不让同类要求共用首条结果。
文件　backend/app/bid/requirements.py、backend/app/bid/extract.py、backend/app/bid/results.py、frontend/src/components/bid/BidRequirements.vue、frontend/src/components/bid/BidClauseSources.vue、backend/app/bid/checks.py、backend/app/bid/compliance.py、backend/app/bid/conclusion.py、backend/app/export/bid_docx.py。

实施
1. 每份文件单独识别章节与区域，保留补遗、澄清、标段与来源位置。覆盖核查从原始显式标记独立计数，记录格式页等排除依据，不能让同一过滤器同时消去分子和分母。
2. 只消除无语义的格式差异。比较符、小数点、百分比、单位、正负号、否定、标段及适用范围参与区分。完全等价项保留所有来源，冲突补遗交人工判定适用关系。
3. 按投标人、标段、要求及其适用范围传递独立参数和原件证据。可复用事实提取，判定及原因逐条计算。没有明确适用关系或依据不足时进入人工核对。

验收
1. 原招标文件末尾为投标文件格式页，下一份无标题补遗首句含否决标记。交换顺序仍提取首句，真正格式页有排除原因。去掉一项提取结果时覆盖检查会暴露缺口。
2. 压力 ≥1.5 MPa 和 ≤15 MPa 分别保存，纯排版重复可合并且每处均可定位。相同文字但不同标段不串用，冲突条件均可见。
3. 两项上限 30 天与 20 天，承诺 25 天，正反顺序均一项满足、一项不满足。换标段、缺原件时不套用判断。页面、清单和 Word 的编号、依据、位置相同。

【D02】核准证照候选、补查完整性和严重项依据
依据　P2-11、P1-10 · R17

原分项依赖　PRD-00

决策与停点　Q12 招投标判断及处置

开工与次序　短页召回和重复补查可分别查证，证书严重度须在两条路径都打通后复核。

集中处理　从真实准备入口选出证照短页，跟踪待答单元格、实际回答和最终等级。区分召回失败、答复缺失、证据不充分，统一执行本地与模型的证照门槛。
文件　backend/app/bid/model.py、backend/app/bid/requirements.py、backend/app/bid/certificates.py、backend/app/bid/results.py、backend/app/bid/conclusion.py、backend/app/bid/extract.py、backend/app/export/bid_docx.py、frontend/src/components/bid/BidModelCheck.vue、frontend/src/api/bid.ts、backend/app/bid/checks.py、frontend/src/components/bid/BidEvidence.vue。

实施
1. 识别关键要求实际涉及的证照种类，在正常检索遗漏时补短页候选。约束投标人、材料、具体证照、字数和调用预算。继续展示脱敏后的待发片段并服从材料变更和仅本地限制。
2. 冻结投标人、要求及材料版本的预期集合。验证完整性、唯一性、身份与证据后写入，旧说明和旧单元格同轮处理。漏答、重复、越界或失效的项标为待核，允许回看上轮决定。
3. 共用服务端证据判定。证书类别、招标原文明确要求指定日期有效、明确属于否决条件、可核查原件与适用日期均齐全，才允许将过期列为严重风险。任务日期冲突、补遗不明或 OCR 置信度低时提示人工核对。

验收
1. 从项目补查准备入口进入，含资格语义的否决条款能带出相关证照短页，其他投标人的证照不能混入。无关条件和仅本地项目不新增调用，超预算明确说明遗漏。
2. 首次不响应但理由不足产生提示。重复补查分别返回空集、漏答、重复、错误身份和完整答案。前四种无严重升级且缺口可见，完整有效时方可完成。页面与报告按同一批次展示。
3. 有效、明确过期、同类多证、无否决条文、任务日期冲突、补遗改期、低置信度分别核对。本地、模型、页面与报告同判，缺必要证据时零确定性严重结论，始终保留人工决定。

【D03】统一证据处置、待核计数和导出
依据　P1-11、P3-02 · R17、R19

原分项依赖　PRD-D01、PRD-D02

决策与停点　Q12 招投标判断及处置

开工与次序　00 后可先修处置继承，汇总需要 D01 和 D02 对应的已验结论。

集中处理　用同一对投标人重算旧线索、增加新证据并逐步处置，先保证决定对应具体证据，再统一历史、工作台、结果和导出的统计。
文件　backend/app/bid/conclusion.py、backend/app/bid/review_marks.py、backend/app/bid/results.py、backend/app/bid/similar.py、backend/app/export/bid_docx.py、frontend/src/components/bid/BidReviewRow.vue、backend/app/bid/service.py、backend/app/bid/router.py、backend/app/assistant/service.py、frontend/src/views/History.vue、frontend/src/components/bid/BidResults.vue、frontend/src/api/bid.ts。

实施
1. 将决定绑定到稳定的证据种类、文件版本、来源与内容。证据相同才继承，证据变化或旧记录不能判明时恢复待核并保留历史。合并展示也要保留每条的处置粒度。
2. 后端统一汇总来源，区分合并事项与原始明细、待核、已确认、已排除、需澄清及签章人工核对。定义哪些互斥，哪些独立计数，并标注报告筛选范围。

验收
1. 保留两家投标人，排除甲线索后原样重算仍排除。增加乙线索后乙进入默认待核及 Word，甲历史未丢。撤销、顺序交换、跨项目和失权访问分别核验。
2. 新增、合并、排除、确认、澄清、撤销及处理签章后逐次刷新，工作台、历史、结果和同筛选导出一致。处理完待核为零，历史仍可查，不展示其他用户数量。

【共用验证与边界】
适用 D01、D02、D03　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。
适用 D01、D02、D03　标书界面另须通读 docs/v34/design/bid-frontend-spec.md。结构、文案、令牌和顺序照规范执行，偏离须事先确认，回执附“十条已自查”。
适用 D02、D03　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建该分项所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。

Q12　有冲突或缺证据转人工。不得自动作废投标、作中标推荐或把新线索沿用旧排除。

验证入口按文件去重，共 12 个。按原分项范围选用，禁止批量照单重跑。仅在原分项确有需要时补充其允许的代表性业务用例，只读入口不得修改。
backend/tests/test_bid_requirements.py（D01、D02）
backend/tests/test_bid_projects.py（D01、D03）
frontend/tests/bid-materials-browser.cjs（D01）
backend/tests/test_bid_checks.py（D01）
backend/tests/test_bid_conclusion.py（D01、D02、D03）
backend/tests/test_bid_report.py（D01、D02、D03）
backend/tests/test_bid_model.py（D02）
backend/tests/test_bid_certificates.py（D02）
frontend/tests/bid-review-workspace.cjs（D02、D03）
frontend/tests/bid-certificate-evidence.mjs（D02）
backend/tests/test_bid_original_access.py（D03，先查 B07 回执）
backend/tests/test_assistant_sessions.py（D03）

对照 PLAN.md 第〇节，先查已有证据。候选、环境、输入、依赖与断言一致且未受影响的通过项直接引用。沿用虚构样本，记录改前反例，改后以原输入复验并覆盖必要相邻路径。按具体用例去重，已选整文件时去掉重复单例。缺证据、变更或新失败时只补对应范围，说明原因，保留全部验收断言。

后端命令按 PLAN.md 第〇节选取本组受影响入口，一次传入去重后的相对路径或 pytest 节点。使用迁移时核对 test_migrations.py。前端改动在本组定稿后统一构建，按入口在真实浏览器核对。每条命令立即读取 $LASTEXITCODE。整仓仅在 Z 执行。

仅用隔离环境、虚构输入和模拟模型。PowerShell 下后端只在 Docker Python 3.12、aireview-backend-test、aireview-test 网络和 aireview-db 镜像的 pgvector 测试库运行。保持原件只读加密、非所有者 404、local_only 零外发、统一网关复检及既有法规同步边界。财务沿用 Decimal、ROUND_HALF_UP。禁止真实模型、外部下载、真实材料、生产、OA、企业密钥、新增外联与中间件。保护 AGENTS.md、工程规范、SPEC 和设计文档。禁止推送、合并、打标签、签发、发布或部署。

【交付】
只在各分项原文件范围内工作，文档、审批、迁移和只读边界逐项生效。范围外先报告。保留专门交付物。按授权小步提交，git add 只列具体文件，提交以 PRD-D01 开头，用英语或日语说明，正文可标原分项。
只更新 TASKS.md 主责 PRD-D01 一行、适用的 open_questions.md 决定并交 reports/PRD-D01.md 一页回执。按原分项和序号记录改动、条件、证据号、命令、回读退出码、复用来源、未验证项和风险。部分通过写进行中。完成后交回总调度，停在本组。
```
