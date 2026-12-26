# PRD-B01 · 统一虚构样本、改前基线和评测口径

[实施卡](../PLAN.md#prd-b01) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p2-14) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-B01「统一虚构样本、改前基线和评测口径」。只执行获准的本卡范围。同一负责人集中完成，按可运行的小步验证，不为卡内每个问题单独派工。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P2-14 · R10

完成依赖　PRD-00

决策与停点　Q07 样本与风险阈值

开工与次序　冻结并签认样本和分母后，允许 B02～B05 先使用该部分证据。评分未验不得把 B01 标为完成。

集中处理　先冻结虚构金标、分母和原评分结果，再用同一输入校正匹配与评分。保留原始结果供后续复算。

修改范围和验证入口

文件　拟新增 docs/proposals/audit-20261226/quality-baseline.md、拟新增 backend/tests/fixtures/eval_fidelity/audit_cases.yaml、backend/tools/fidelity_metrics.py、backend/tools/eval_review.py、backend/tools/eval_leak.py、backend/tools/eval_precision.py、backend/tools/README.md。

验证入口　backend/tests/test_redaction_golden.py、backend/tests/test_a03_outbound.py、backend/tests/test_eval_review.py。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

专项要求　仅增补 backend/tests/fixtures/redaction_golden/ 下本卡虚构 .txt 和 .yaml 配对标注，识别不另写测试函数。涉及还原和出站以 golden 和 test_a03_outbound.py 验证。

专项要求　离线评测按 backend/tools/README.md 要求使用独立评测库和模拟端点，不得指向联调库或生产。评分工具只读金标，不能用预测改答案。

实施

1. 选择少量中英文虚构合同、分层表格、扫描页、招标补遗和多家报价。逐例标明应遮盖实体与位置、允许保留项、预期映射、应审范围、引文和严重度。固定模型替身、环境、样本摘要和漏检、误报、错还原各自分母。
2. 每个预测最多匹配一项金标，区分 ok、na、未答和位置不符。输出按类别的分子分母、精确率与召回率、错还原、严重误报、未覆盖、重复稳定性和人工核查耗时，保留旧指标用于可比性说明。

验收

1. 对照一份有意留空的 OCR 页和一组相同关键词不同位置的引文，能分别标成未覆盖、错定位。每类记录样本数、真实运行与模拟范围，无法执行的模型项不计通过。
2. 同关键词错位置、一条匹配两项、ok 与 na 互换、金额单位错和漏一页都导致相应分项下降。无分母和未跑的 OCR、NER、真实模型分别标出，不能算满分。复算改前标注与改后结果。

未决事项处理
Q07　准许只读设计样本。无有效分母不得下总体覆盖结论，未获授权不得以真实材料或模型补数。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_redaction_golden.py tests/test_a03_outbound.py tests/test_eval_review.py
$LASTEXITCODE

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-B01.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-B01 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
