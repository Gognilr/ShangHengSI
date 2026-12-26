# PRD-D02 · 核准证照候选、补查完整性和严重项依据

[实施卡](../PLAN.md#prd-d02) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p2-11) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-D02「核准证照候选、补查完整性和严重项依据」。只执行获准的本卡范围。同一负责人集中完成，按可运行的小步验证，不为卡内每个问题单独派工。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P2-11、P1-10 · R17

完成依赖　PRD-00

决策与停点　Q12 招投标判断及处置

开工与次序　短页召回和重复补查可分别查证，证书严重度须在两条路径都打通后复核。

集中处理　从真实准备入口选出证照短页，跟踪待答单元格、实际回答和最终等级。区分召回失败、答复缺失、证据不充分，统一执行本地与模型的证照门槛。

修改范围和验证入口

文件　backend/app/bid/model.py、backend/app/bid/requirements.py、backend/app/bid/certificates.py、backend/app/bid/results.py、backend/app/bid/conclusion.py、backend/app/bid/extract.py、backend/app/export/bid_docx.py、frontend/src/components/bid/BidModelCheck.vue、frontend/src/api/bid.ts、backend/app/bid/checks.py、frontend/src/components/bid/BidEvidence.vue。

验证入口　backend/tests/test_bid_model.py、backend/tests/test_bid_certificates.py、backend/tests/test_bid_requirements.py、backend/tests/test_bid_conclusion.py、backend/tests/test_bid_report.py、frontend/tests/bid-review-workspace.cjs、frontend/tests/bid-certificate-evidence.mjs。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

专项要求　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。

专项要求　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

专项要求　标书界面另须通读 docs/v34/design/bid-frontend-spec.md。结构、文案、令牌和顺序照规范执行，偏离须事先确认，回执附“十条已自查”。

实施

1. 识别关键要求实际涉及的证照种类，在正常检索遗漏时补短页候选。约束投标人、材料、具体证照、字数和调用预算。继续展示脱敏后的待发片段并服从材料变更和仅本地限制。
2. 冻结投标人、要求及材料版本的预期集合。验证完整性、唯一性、身份与证据后写入，旧说明和旧单元格同轮处理。漏答、重复、越界或失效的项标为待核，允许回看上轮决定。
3. 共用服务端证据判定。证书类别、招标原文明确要求指定日期有效、明确属于否决条件、可核查原件与适用日期均齐全，才允许将过期列为严重风险。任务日期冲突、补遗不明或 OCR 置信度低时提示人工核对。

验收

1. 从项目补查准备入口进入，含资格语义的否决条款能带出相关证照短页，其他投标人的证照不能混入。无关条件和仅本地项目不新增调用，超预算明确说明遗漏。
2. 首次不响应但理由不足产生提示。重复补查分别返回空集、漏答、重复、错误身份和完整答案。前四种无严重升级且缺口可见，完整有效时方可完成。页面与报告按同一批次展示。
3. 有效、明确过期、同类多证、无否决条文、任务日期冲突、补遗改期、低置信度分别核对。本地、模型、页面与报告同判，缺必要证据时零确定性严重结论，始终保留人工决定。

未决事项处理
Q12　有冲突或缺证据转人工。不得自动作废投标、作中标推荐或把新线索沿用旧排除。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。若用了迁移，另核 tests/test_migrations.py。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_bid_model.py tests/test_bid_certificates.py tests/test_bid_requirements.py tests/test_bid_conclusion.py tests/test_bid_report.py
$LASTEXITCODE

浏览器或前端验证先阅读上述入口所需配置，按测试要求在隔离环境运行。禁止指向真实站点。

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-D02.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-D02 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
