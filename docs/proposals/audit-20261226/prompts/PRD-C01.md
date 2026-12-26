# PRD-C01 · 统一请求分段预算与逐要求覆盖

[实施卡](../PLAN.md#prd-c01) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p2-07) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-C01「统一请求分段预算与逐要求覆盖」。只执行获准的本卡范围。同一负责人集中完成，按可运行的小步验证，不为卡内每个问题单独派工。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P2-07、P1-07 · R12

完成依赖　PRD-B05、PRD-B06

决策与停点　Q10 分段覆盖与可判定范围

开工与次序　00 后可以先修现有分段漏答，切分预算需 B05 选材及 B06 排队版本。两项最终都按新分段联合验。

集中处理　由同一份分段计划给发送端和结果合并端提供分母。先在既有分段上复现漏答，再处理固定开销、超长节点与偏移，最后核对未返回项和已发现问题并存。

修改范围和验证入口

文件　backend/app/review/chunking.py、backend/app/review/prompt.py、backend/app/review/job.py、backend/app/review/service.py、backend/app/review/coverage.py、backend/app/review/clauses.py、backend/app/review/validate.py、backend/app/export/report_docx.py、frontend/src/components/result/RequirementList.vue、frontend/src/components/result/ReceiptStrip.vue、frontend/src/api/runs.ts。

验证入口　backend/tests/test_chunking.py、backend/tests/test_review_prompt.py、backend/tests/test_review_job.py、backend/tests/test_coverage.py、backend/tests/test_review_validate.py、backend/tests/test_review_unable.py、backend/tests/test_report_docx.py、frontend/tests/review-result-filters-browser.cjs。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

专项要求　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。

专项要求　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

实施

1. 分别计算正文上限和模型上下文预算，计入全部消息、分组要求、附件、范本、输出预留及保守余量。按可回查位置切分，保留原行及偏移，避开代号和结构边界。固定部分已超限时明确中止。
2. 以计划中的分组、要求、相关段为分母，区分已答、不适用、无法判断、未答和失败。合并时保留缺口与有效发现，统一计算轮次状态、回执、工作台与报告，避免缺口被成功片段覆盖。

验收

1. 超长表格、无换行段落、双语及大量要求下，每次请求满足两类预算。按来源偏移可重组完整原文，重叠段不重复报同一发现。无法满足的请求不发送，明确受影响范围。
2. 三段分别返回 ok、漏答、na，必须显示部分完成及第二段位置。另测已有严重项同时漏答、整段失败、全部答齐。回执、页面、Word 的缺口和问题总数一致。

未决事项处理
Q10　缺口不消失，不宣称完整审核。不得为容纳长文静默删正文、规则或放宽输出要求。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。若用了迁移，另核 tests/test_migrations.py。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_chunking.py tests/test_review_prompt.py tests/test_review_job.py tests/test_coverage.py tests/test_review_validate.py tests/test_review_unable.py tests/test_report_docx.py
$LASTEXITCODE

浏览器或前端验证先阅读上述入口所需配置，按测试要求在隔离环境运行。禁止指向真实站点。

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-C01.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-C01 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
