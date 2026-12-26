# PRD-D05 · 核对工作台比价代号的文件与行归属

[实施卡](../PLAN.md#prd-d05) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p2-12) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-D05「核对工作台比价代号的文件与行归属」。只执行获准的本卡范围。同一负责人集中完成，按可运行的小步验证，不为卡内每个问题单独派工。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P2-12 · R18

完成依赖　PRD-B05

决策与停点　Q13 报价口径与规模

开工与次序　使用 B05 确认的文件范围。D04 的横表测试不能代替本卡。

集中处理　该入口走助手任务和还原映射，与标书横表分开验证。以同一文件内互换、跨家互换和合法同价作为对照，在助手结果及其导出中核对归属。

修改范围和验证入口

文件　backend/app/assistant/job.py、backend/app/assistant/compare.py、backend/app/assistant/export.py、backend/app/assistant/context.py、backend/app/redaction/engine.py。

验证入口　backend/tests/test_assistant_compare.py、backend/tests/test_assistant_export.py、backend/tests/test_assistant_sessions.py。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

实施

1. 以文件、来源行、产品、价格类型和有效映射建立对应关系。展示与导出共用匹配结果，歧义只提示人工核对。保留合法重复金额场景，禁止仅凭金额相同推断归属。

验收

1. 两家交换合法代号、同文件两行交换、相同金额不同产品均能区分。错配和证据不足不产生确定排名，合法对照可还原、复算并导出一致的数值及位置。

未决事项处理
Q13　口径不明显示不可比。不得按行序补值、合价替单价或截断后声称全量。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_assistant_compare.py tests/test_assistant_export.py tests/test_assistant_sessions.py
$LASTEXITCODE

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-D05.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-D05 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
