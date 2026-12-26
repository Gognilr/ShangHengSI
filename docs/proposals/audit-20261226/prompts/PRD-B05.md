# PRD-B05 · 让所选文件约束检索、校验和历史报告

[实施卡](../PLAN.md#prd-b05) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p1-06) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-B05「让所选文件约束检索、校验和历史报告」。只执行获准的本卡范围。同一负责人集中完成，按可运行的小步验证，不为卡内每个问题单独派工。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P1-06 · R08

完成依赖　PRD-B01

决策与停点　Q09 轮次、来源和历史回放、Q04 回执正文、期限和密钥

开工与次序　需 B01 已签认的样本与分母。文件集合验证后即可供依赖选材的步骤复用。

集中处理　先固定轮次可用的文件集合，统一约束范本、法条、正文、引文和跨文件校验，再冻结该轮检查与导出依据。复用 A、B、C 逐次追加的会话覆盖当前轮和旧轮。

修改范围和验证入口

文件　backend/app/review/service.py、backend/app/review/job.py、backend/app/review/prompt.py、backend/app/review/validate.py、backend/app/redaction/engine.py、backend/app/standards/service.py、backend/app/standards/compare.py、backend/app/laws/retrieve.py、backend/app/checks/service.py、backend/app/review/coverage.py、backend/app/checks/router.py、backend/app/export/report_docx.py、backend/app/export/router.py、frontend/src/api/localFindings.ts、frontend/src/components/result/LocalCheckList.vue。

验证入口　backend/tests/test_session_review.py、backend/tests/test_review_job.py、backend/tests/test_standards_compare.py、backend/tests/test_law_refs.py、backend/tests/test_checks_service.py、backend/tests/test_review_validate.py、backend/tests/test_local_findings_api.py、backend/tests/test_report_docx.py、backend/tests/test_report_api.py、backend/tests/test_runs_api.py。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

专项要求　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。

专项要求　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

实施

1. 由服务端从该轮有效文件和材料版本建立范围，传给正文、范本候选、法律检索、本地检查、引用与覆盖统计。区分未指定、明确空集、已删或失权文件。范围缺失时先停止。 跨文件检查须验证全部来源，不仅核对主归属。
2. 持久化轮次对应的材料清单、版本和本地检查依据，页面与导出共用同一授权读取路径。对无可信范围的老记录标为无法回溯，禁止默认展示最新结果。

验收

1. 在 A、B 放入同句和独有标记。单段、多段、范本、法规和补审均不含 B 的正文、前缀或位置，来自 B 的引文不能核实。空集及失效范围无调用，显式 A+B 可用两份。
2. 先仅审 A，再追加 B、C、多次重算并重开旧轮。旧页面和 Word 中的文件、问题、数值、引用及总数保持一致，删除或过期按政策显示不可用。另一用户无读取权限。

未决事项处理
Q09　禁止用最新映射、最新规则或整任务去填补缺失的范围与证据。
Q04　先去非必要展示。历史正文清除、期限改变、扩大调阅范围与密钥轮换须另确认。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。若用了迁移，另核 tests/test_migrations.py。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_session_review.py tests/test_review_job.py tests/test_standards_compare.py tests/test_law_refs.py tests/test_checks_service.py tests/test_review_validate.py tests/test_local_findings_api.py tests/test_report_docx.py tests/test_report_api.py tests/test_runs_api.py
$LASTEXITCODE

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-B05.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-B05 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
