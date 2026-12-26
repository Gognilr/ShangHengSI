# PRD-B07 · 独立复验最终请求、权限和历史还原

[实施卡](../PLAN.md#prd-b07) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p1-01) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-B07「独立复验最终请求、权限和历史还原」。只执行获准的本卡范围。只做本卡列明的文档、核查和验证，不改业务代码或运行配置。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P1-01、P1-02、P1-03、P1-04、P1-05、P1-06、P2-01、P2-02、P2-03 · R10

完成依赖　PRD-B01、PRD-A03、PRD-B02、PRD-B03、PRD-B04、PRD-B05、PRD-B06

决策与停点　Q07 样本与风险阈值、Q09 轮次、来源和历史回放

开工与次序　须取得 B01 完整评分以及所列各卡的对应工程证据。只核查和回放，不改实现。

集中处理　独立回放真实拼装后的模拟请求。按入口核对预览、授权、发送、异常和导出，只交付差异和证据。发现问题返负责卡按原输入复验，后续改到发送点时仅重放受影响样本。

修改范围和验证入口

文件　拟新增 docs/proposals/audit-20261226/privacy-evidence.md。

验证入口　backend/tests/test_redaction_golden.py、backend/tests/test_a03_outbound.py、backend/tests/test_review_dispatch_gate.py、backend/tests/test_gateway_stream.py、backend/tests/test_bid_original_access.py。入口只读。

实施

1. 在隔离实例用同一批虚构值走普通、会话、标书、追问和仅本地流程。对照解析、预览、全部提示消息、模型替身实收、错误日志、回执与重导出。涵盖解析失败、映射异常、策略切换和中途阻断。

验收

1. 按入口、类型列出样本数与漏检、错还原、误遮和未覆盖数。未授权原值、跨文件错还原和仅本地调用均为零。预检拒绝时零发送，中途阻断须如实显示已发范围。无真实模型结论。

未决事项处理
Q07　准许只读设计样本。无有效分母不得下总体覆盖结论，未获授权不得以真实材料或模型补数。
Q09　禁止用最新映射、最新规则或整任务去填补缺失的范围与证据。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_redaction_golden.py tests/test_a03_outbound.py tests/test_review_dispatch_gate.py tests/test_gateway_stream.py tests/test_bid_original_access.py
$LASTEXITCODE

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-B07.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-B07 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
