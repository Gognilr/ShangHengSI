# PRD-C02 · 让增量复审继承缺口并复评移位改字

[实施卡](../PLAN.md#prd-c02) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p1-07) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-C02「让增量复审继承缺口并复评移位改字」。只执行获准的本卡范围。同一负责人集中完成，按可运行的小步验证，不为卡内每个问题单独派工。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P1-07、P2-06 · R12、R13

完成依赖　PRD-C01

决策与停点　Q10 分段覆盖与可判定范围

开工与次序　复用 C01 的缺口和 B05 的材料范围，先验证基准继承再核对移动与修改。

集中处理　将基准缺口和差异映射放进同一增量计划。复用一份有漏答的基准稿，依次回放不改、纯移动、移位改字和补审，核对旧发现及未覆盖位置。

修改范围和验证入口

文件　backend/app/review/delta.py、backend/app/review/job.py、backend/app/review/coverage.py、backend/app/review/service.py、backend/app/export/report_docx.py、frontend/src/components/ReRunDialog.vue、frontend/src/components/result/ReceiptStrip.vue、backend/app/review/drafts.py、backend/app/review/contract_compare.py、backend/app/review/prompt.py、backend/app/export/diff_docx.py、frontend/src/components/result/DiffRail.vue、frontend/src/views/ContractCompare.vue。

验证入口　backend/tests/test_delta_review.py、backend/tests/test_review_job.py、backend/tests/test_coverage.py、backend/tests/test_report_docx.py、frontend/tests/review-session-reads-browser.cjs、backend/tests/test_drafts.py、backend/tests/test_contract_compare.py、backend/tests/test_review_prompt.py。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

专项要求　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

实施

1. 将基准缺口按来源映射到新材料，纳入本轮补查或明确继承。无法映射时要求全审或保留未覆盖。仅在相关要求和位置确有新答复后销项。
2. 分离位置关联与文字一致性。做保守规范化后比较，保留旧新位置、差异和关联要求。对比和增量复审复用变化分类，同时区分不确定匹配。

验收

1. 部分完成后无改动复审不能变为完整。补一处只消一处，另一处和既有严重发现仍在。删段或换附件后说明变化，页面和导出可回溯到基准轮。
2. 分别移动付款、交货、违约条款，纯移动与移动改字两个对照。后者在预览、请求、报告中均列变更并触发相关旧发现复评，纯移动保持准确关联。

未决事项处理
Q10　缺口不消失，不宣称完整审核。不得为容纳长文静默删正文、规则或放宽输出要求。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_delta_review.py tests/test_review_job.py tests/test_coverage.py tests/test_report_docx.py tests/test_drafts.py tests/test_contract_compare.py tests/test_review_prompt.py
$LASTEXITCODE

浏览器或前端验证先阅读上述入口所需配置，按测试要求在隔离环境运行。禁止指向真实站点。

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-C02.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-C02 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
