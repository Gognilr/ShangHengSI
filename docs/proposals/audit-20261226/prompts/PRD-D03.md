# PRD-D03 · 统一证据处置、待核计数和导出

[实施卡](../PLAN.md#prd-d03) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p1-11) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-D03「统一证据处置、待核计数和导出」。只执行获准的本卡范围。同一负责人集中完成，按可运行的小步验证，不为卡内每个问题单独派工。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P1-11、P3-02 · R17、R19

完成依赖　PRD-D01、PRD-D02

决策与停点　Q12 招投标判断及处置

开工与次序　00 后可先修处置继承，汇总需要 D01 和 D02 对应的已验结论。

集中处理　用同一对投标人重算旧线索、增加新证据并逐步处置，先保证决定对应具体证据，再统一历史、工作台、结果和导出的统计。

修改范围和验证入口

文件　backend/app/bid/conclusion.py、backend/app/bid/review_marks.py、backend/app/bid/results.py、backend/app/bid/similar.py、backend/app/export/bid_docx.py、frontend/src/components/bid/BidReviewRow.vue、backend/app/bid/service.py、backend/app/bid/router.py、backend/app/assistant/service.py、frontend/src/views/History.vue、frontend/src/components/bid/BidResults.vue、frontend/src/api/bid.ts。

验证入口　backend/tests/test_bid_conclusion.py、backend/tests/test_bid_report.py、backend/tests/test_bid_original_access.py、frontend/tests/bid-review-workspace.cjs、backend/tests/test_bid_projects.py、backend/tests/test_assistant_sessions.py。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

专项要求　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。

专项要求　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

专项要求　标书界面另须通读 docs/v34/design/bid-frontend-spec.md。结构、文案、令牌和顺序照规范执行，偏离须事先确认，回执附“十条已自查”。

实施

1. 将决定绑定到稳定的证据种类、文件版本、来源与内容。证据相同才继承，证据变化或旧记录不能判明时恢复待核并保留历史。合并展示也要保留每条的处置粒度。
2. 后端统一汇总来源，区分合并事项与原始明细、待核、已确认、已排除、需澄清及签章人工核对。定义哪些互斥，哪些独立计数，并标注报告筛选范围。

验收

1. 保留两家投标人，排除甲线索后原样重算仍排除。增加乙线索后乙进入默认待核及 Word，甲历史未丢。撤销、顺序交换、跨项目和失权访问分别核验。
2. 新增、合并、排除、确认、澄清、撤销及处理签章后逐次刷新，工作台、历史、结果和同筛选导出一致。处理完待核为零，历史仍可查，不展示其他用户数量。

未决事项处理
Q12　有冲突或缺证据转人工。不得自动作废投标、作中标推荐或把新线索沿用旧排除。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。若用了迁移，另核 tests/test_migrations.py。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_bid_conclusion.py tests/test_bid_report.py tests/test_bid_original_access.py tests/test_bid_projects.py tests/test_assistant_sessions.py
$LASTEXITCODE

浏览器或前端验证先阅读上述入口所需配置，按测试要求在隔离环境运行。禁止指向真实站点。

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-D03.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-D03 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
