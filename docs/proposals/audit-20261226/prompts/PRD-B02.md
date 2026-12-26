# PRD-B02 · 一次核对数字账号与编号文字出站

[实施卡](../PLAN.md#prd-b02) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p1-01) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-B02「一次核对数字账号与编号文字出站」。只执行获准的本卡范围。同一负责人集中完成，按可运行的小步验证，不为卡内每个问题单独派工。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P1-01、P1-02 · R06

完成依赖　PRD-B01

决策与停点　Q07 样本与风险阈值

开工与次序　需 B01 已签认的样本与分母，评分实现可随后补齐。

集中处理　从正文数字和编号自由文字两处进入同一识别、拼接及发送链路。共用一组含表格、编号和普通数量的虚构样本，复检最终请求并回看原位置。

修改范围和验证入口

文件　backend/app/redaction/engine.py、backend/app/redaction/suspects.py、backend/app/redaction/detect.py、backend/app/redaction/tables.py、backend/app/redaction/recheck.py、backend/app/parsing/docx.py、backend/app/tasks/pipeline.py、backend/app/redaction/outbound.py、backend/app/review/prompt.py。

验证入口　backend/tests/test_redaction_golden.py、backend/tests/test_a03_outbound.py、backend/tests/test_suspects.py、backend/tests/test_detect_bare_amounts.py、backend/tests/test_parse_docx.py、backend/tests/test_review_prompt.py。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

专项要求　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。

专项要求　仅增补 backend/tests/fixtures/redaction_golden/ 下本卡虚构 .txt 和 .yaml 配对标注，识别不另写测试函数。涉及还原和出站以 golden 和 test_a03_outbound.py 验证。

实施

1. 覆盖字段与值分离、跨页表头、合并单元格、独立长数字、OCR 空格和大写金额。结合来源、列义和上下文区分账号、价格、普通数量与规格，不能判明时转人工确认。
2. 把安全的结构编号和可变文字分离。自由文字与正文同样识别、映射并接受完整请求复检。检查单独的编号字段落盘及预览回放，避免重复拼接。对存量未保护字段采用安全回退。

验收

1. 在 DOCX、XLSX、扫描 PDF 逐一核对标记位置、确认页、最终完整模拟请求和还原。未经批准的高风险串零出站，正常数量和规格对照不误遮，金额不能参与错误的账号替换。
2. 常规“第一条”和多级 1.2.3 保持可读。夹带虚构公司、项目名的自定义编号在预览、模拟请求、外发记录和非必要明文字段均无未授权原值，本人能定位原始编号。

未决事项处理
Q07　准许只读设计样本。无有效分母不得下总体覆盖结论，未获授权不得以真实材料或模型补数。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。若用了迁移，另核 tests/test_migrations.py。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_redaction_golden.py tests/test_a03_outbound.py tests/test_suspects.py tests/test_detect_bare_amounts.py tests/test_parse_docx.py tests/test_review_prompt.py
$LASTEXITCODE

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-B02.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-B02 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
