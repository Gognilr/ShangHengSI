# PRD-B06 · 冻结排队规则与实际请求的还原依据

[实施卡](../PLAN.md#prd-b06) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p2-05) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-B06「冻结排队规则与实际请求的还原依据」。只执行获准的本卡范围。同一负责人集中完成，按可运行的小步验证，不为卡内每个问题单独派工。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P2-05、P2-01 · R13、R08

完成依赖　PRD-A03、PRD-B05

决策与停点　Q09 轮次、来源和历史回放、Q04 回执正文、期限和密钥

开工与次序　00 后可先做排队版本。请求映射依赖 A03 的回执读写和 B05 的选材结果。

集中处理　明确两个时间点。入队时固定审核规则与模板，实际发送时固定每个请求的映射和日期。共用一次版本切换与后加材料回放，分别验证旧规则、未知代号、日期及回执，禁止让新映射倒灌。

修改范围和验证入口

文件　backend/app/review/service.py、backend/app/review/job.py、backend/app/review/requirements.py、backend/app/review/prompt.py、backend/app/admin/requirements.py、backend/app/export/report_docx.py、backend/app/redaction/engine.py、backend/app/redaction/restore.py、backend/app/redaction/dates.py、backend/app/chat/service.py、backend/app/llm/gateway.py。

验证入口　backend/tests/test_admin_requirements.py、backend/tests/test_requirements.py、backend/tests/test_review_prompt.py、backend/tests/test_review_job.py、backend/tests/test_session_review.py、backend/tests/test_restore.py、backend/tests/test_redaction_dates.py、backend/tests/test_redaction_golden.py、backend/tests/test_a03_outbound.py、backend/tests/test_runs_api.py、backend/tests/test_report_docx.py。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

专项要求　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。

专项要求　仅增补 backend/tests/fixtures/redaction_golden/ 下本卡虚构 .txt 和 .yaml 配对标注，识别不另写测试函数。涉及还原和出站以 golden 和 test_a03_outbound.py 验证。

实施

1. 复用已有要求快照，记录系统提示模板、企业要求与说明、内置规则、审核立场及版本摘要。worker 按确认时的版本恢复，快照缺失时暂停重新确认，禁止静默切换。 不改现有提示词内容。
2. 按实际请求冻结有效映射与日期关系，追问、范本补充的新增映射仅服务对应回复。已知代号严格按快照还原，未知、歧义或缺快照时保留显式标记。快照的加密和清理遵循原件策略。

验收

1. A 版本入队，改成 B 再执行。各段、重试、回执及 Word 都采用 A，或重新确认后全用 B。快照缺失不给出伪造版本，历史轮次可解释。
2. 首轮出现未知金额代号，次轮恰好生成同代号。回看首轮页面和 Word 仍为未知。换主体、日期偏移、重复金额、追问和缺快照均不串用，已知值只还原一次。

未决事项处理
Q09　禁止用最新映射、最新规则或整任务去填补缺失的范围与证据。
Q04　先去非必要展示。历史正文清除、期限改变、扩大调阅范围与密钥轮换须另确认。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。若用了迁移，另核 tests/test_migrations.py。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_admin_requirements.py tests/test_requirements.py tests/test_review_prompt.py tests/test_review_job.py tests/test_session_review.py tests/test_restore.py tests/test_redaction_dates.py tests/test_redaction_golden.py tests/test_a03_outbound.py tests/test_runs_api.py tests/test_report_docx.py
$LASTEXITCODE

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-B06.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-B06 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
