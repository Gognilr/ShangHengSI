# PRD-B05 · 选材、规则快照与历史还原

[任务清单](../TASKS.md) · [执行与复用](../PLAN.md#rules) · [决定](../open_questions.md) · [B05 细则](../PLAN.md#prd-b05) · [B06 细则](../PLAN.md#prd-b06)

由总调度授权后将下方整段交给一个新会话。

```text
你是商衡 SI 的 PRD-B05 执行者，使用 Codex GPT-6.3 Astra Medium。按 B05 → B06 顺序，在本会话完成 4 组验收，只交一份 PRD-B05 回执。不得再委派或启动下一任务。

先完整阅读 AGENTS.md 及其指定的工程规范（当前为 docs/ENGINEERING.md，检出版本中如有 CLAUDE.md 也须完整阅读）。计划目录 docs/proposals/audit-20261226/。读 PLAN.md 第〇节及本组全部分项、TASKS.md、AUDIT.md 对应问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对 work/production-remediation-20261226、git log、实际起始 SHA 和已有差异。保护其他任务成果。
前置回执按主责号读取（reports/PRD-编号.md）　B01、A03。另查上一组最新交接。原分项依赖在组内按顺序满足，跨组按 TRACE.md 对应分项查证。
同一会话先审 A，再加 B、C，穿插规则改版、歧义代号和日期偏移。先确定该轮材料，再冻结入队规则和逐请求映射，最后同看模拟实收、旧轮页面及 Word。
先查 B04 的报告和出站证据。B05、B06 共用会话、任务、轮次和报告测试。主体说明 OUT 失败沿原输入核实，若涉及 B03 范围交回原责任项，B07 前须有结论。

【B05】让所选文件约束检索、校验和历史报告
依据　P1-06 · R08

原分项依赖　PRD-B01

决策与停点　Q09 轮次、来源和历史回放、Q04 回执正文、期限和密钥

开工与次序　需 B01 已签认的样本与分母。文件集合验证后即可供依赖选材的步骤复用。

集中处理　先固定轮次可用的文件集合，统一约束范本、法条、正文、引文和跨文件校验，再冻结该轮检查与导出依据。复用 A、B、C 逐次追加的会话覆盖当前轮和旧轮。
文件　backend/app/review/service.py、backend/app/review/job.py、backend/app/review/prompt.py、backend/app/review/validate.py、backend/app/redaction/engine.py、backend/app/standards/service.py、backend/app/standards/compare.py、backend/app/laws/retrieve.py、backend/app/checks/service.py、backend/app/review/coverage.py、backend/app/checks/router.py、backend/app/export/report_docx.py、backend/app/export/router.py、frontend/src/api/localFindings.ts、frontend/src/components/result/LocalCheckList.vue。

实施
1. 由服务端从该轮有效文件和材料版本建立范围，传给正文、范本候选、法律检索、本地检查、引用与覆盖统计。区分未指定、明确空集、已删或失权文件。范围缺失时先停止。 跨文件检查须验证全部来源，不仅核对主归属。
2. 持久化轮次对应的材料清单、版本和本地检查依据，页面与导出共用同一授权读取路径。对无可信范围的老记录标为无法回溯，禁止默认展示最新结果。

验收
1. 在 A、B 放入同句和独有标记。单段、多段、范本、法规和补审均不含 B 的正文、前缀或位置，来自 B 的引文不能核实。空集及失效范围无调用，显式 A+B 可用两份。
2. 先仅审 A，再追加 B、C、多次重算并重开旧轮。旧页面和 Word 中的文件、问题、数值、引用及总数保持一致，删除或过期按政策显示不可用。另一用户无读取权限。

【B06】冻结排队规则与实际请求的还原依据
依据　P2-05、P2-01 · R13、R08

原分项依赖　PRD-A03、PRD-B05

决策与停点　Q09 轮次、来源和历史回放、Q04 回执正文、期限和密钥

开工与次序　00 后可先做排队版本。请求映射依赖 A03 的回执读写和 B05 的选材结果。

集中处理　明确两个时间点。入队时固定审核规则与模板，实际发送时固定每个请求的映射和日期。共用一次版本切换与后加材料回放，分别验证旧规则、未知代号、日期及回执，禁止让新映射倒灌。
文件　backend/app/review/service.py、backend/app/review/job.py、backend/app/review/requirements.py、backend/app/review/prompt.py、backend/app/admin/requirements.py、backend/app/export/report_docx.py、backend/app/redaction/engine.py、backend/app/redaction/restore.py、backend/app/redaction/dates.py、backend/app/chat/service.py、backend/app/llm/gateway.py。

实施
1. 复用已有要求快照，记录系统提示模板、企业要求与说明、内置规则、审核立场及版本摘要。worker 按确认时的版本恢复，快照缺失时暂停重新确认，禁止静默切换。 不改现有提示词内容。
2. 按实际请求冻结有效映射与日期关系，追问、范本补充的新增映射仅服务对应回复。已知代号严格按快照还原，未知、歧义或缺快照时保留显式标记。快照的加密和清理遵循原件策略。

验收
1. A 版本入队，改成 B 再执行。各段、重试、回执及 Word 都采用 A，或重新确认后全用 B。快照缺失不给出伪造版本，历史轮次可解释。
2. 首轮出现未知金额代号，次轮恰好生成同代号。回看首轮页面和 Word 仍为未知。换主体、日期偏移、重复金额、追问和缺快照均不串用，已知值只还原一次。

【共用验证与边界】
适用 B05、B06　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建该分项所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。
适用 B05　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。
适用 B06　仅增补 backend/tests/fixtures/redaction_golden/ 下本卡虚构 .txt 和 .yaml 配对标注，识别不另写测试函数。涉及还原和出站以 golden 和 test_a03_outbound.py 验证。

Q04　先去非必要展示。历史正文清除、期限改变、扩大调阅范围与密钥轮换须另确认。
Q09　禁止用最新映射、最新规则或整任务去填补缺失的范围与证据。

验证入口按文件去重，共 17 个。按原分项范围选用，禁止批量照单重跑。仅在原分项确有需要时补充其允许的代表性业务用例，只读入口不得修改。
backend/tests/test_session_review.py（B05、B06）
backend/tests/test_review_job.py（B05、B06）
backend/tests/test_standards_compare.py（B05）
backend/tests/test_law_refs.py（B05）
backend/tests/test_checks_service.py（B05）
backend/tests/test_review_validate.py（B05）
backend/tests/test_local_findings_api.py（B05）
backend/tests/test_report_docx.py（B05、B06）
backend/tests/test_report_api.py（B05）
backend/tests/test_runs_api.py（B05、B06）
backend/tests/test_admin_requirements.py（B06）
backend/tests/test_requirements.py（B06）
backend/tests/test_review_prompt.py（B06）
backend/tests/test_restore.py（B06）
backend/tests/test_redaction_dates.py（B06）
backend/tests/test_redaction_golden.py（B06）
backend/tests/test_a03_outbound.py（B06）

对照 PLAN.md 第〇节，先查已有证据。候选、环境、输入、依赖与断言一致且未受影响的通过项直接引用。沿用虚构样本，记录改前反例，改后以原输入复验并覆盖必要相邻路径。按具体用例去重，已选整文件时去掉重复单例。缺证据、变更或新失败时只补对应范围，说明原因，保留全部验收断言。

后端命令按 PLAN.md 第〇节选取本组受影响入口，一次传入去重后的相对路径或 pytest 节点。使用迁移时核对 test_migrations.py。前端改动在本组定稿后统一构建，按入口在真实浏览器核对。每条命令立即读取 $LASTEXITCODE。整仓仅在 Z 执行。

仅用隔离环境、虚构输入和模拟模型。PowerShell 下后端只在 Docker Python 3.12、aireview-backend-test、aireview-test 网络和 aireview-db 镜像的 pgvector 测试库运行。保持原件只读加密、非所有者 404、local_only 零外发、统一网关复检及既有法规同步边界。财务沿用 Decimal、ROUND_HALF_UP。禁止真实模型、外部下载、真实材料、生产、OA、企业密钥、新增外联与中间件。保护 AGENTS.md、工程规范、SPEC 和设计文档。禁止推送、合并、打标签、签发、发布或部署。

【交付】
只在各分项原文件范围内工作，文档、审批、迁移和只读边界逐项生效。范围外先报告。保留专门交付物。按授权小步提交，git add 只列具体文件，提交以 PRD-B05 开头，用英语或日语说明，正文可标原分项。
只更新 TASKS.md 主责 PRD-B05 一行、适用的 open_questions.md 决定并交 reports/PRD-B05.md 一页回执。按原分项和序号记录改动、条件、证据号、命令、回读退出码、复用来源、未验证项和风险。部分通过写进行中。完成后交回总调度，停在本组。
```
