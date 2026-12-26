# PRD-C04 · 贯通请求配额、流式解析和中断恢复

[实施卡](../PLAN.md#prd-c04) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p2-08) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-C04「贯通请求配额、流式解析和中断恢复」。只执行获准的本卡范围。同一负责人集中完成，按可运行的小步验证，不为卡内每个问题单独派工。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P2-08、P2-09 · R15

完成依赖　PRD-B06、PRD-C01

决策与停点　Q11 配额与送达不明

开工与次序　00 后可先处理首帧空白与配额。完成组恢复须等配额、B06 规则版本、C01 覆盖依据。

集中处理　以同一实际发送为单位跟踪预占、解析、结算与恢复。先验证并发竞争，再消除虚假重试和核对分组恢复，每次只核对一份调用账。未知送达与明确未发送分开处理。

修改范围和验证入口

文件　backend/app/llm/usage.py、backend/app/llm/gateway.py、backend/app/admin/usage.py、backend/app/review/service.py、backend/app/review/job.py、backend/app/review/validate.py、backend/app/worker.py、backend/app/db/jobs.py、backend/app/review/coverage.py。

验证入口　backend/tests/test_gateway.py、backend/tests/test_gateway_stream.py、backend/tests/test_admin_usage.py、backend/tests/test_review_job.py、backend/tests/test_review_validate.py、backend/tests/test_worker.py、backend/tests/test_jobs.py。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

专项要求　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。

实施

1. 在数据库事务中对批准的计量维度做唯一预占，按同轮请求、失败未发、重试、已发、取消和超时区分结算。按实际调用记录费用，保持流式与普通路径一致。
2. 区分等待更多字符、合法结束和最终无效。读取前检查缓冲区边界，保留分片解析状态及已有的最终结构校验。
3. 在现有 PostgreSQL 队列内记录领取者、有效期和分组段进度，以轮次及输入摘要识别同一请求。恢复时区分未发、已提交、已完成和送达未知。未知保留人工核对与费用提示。

验收

1. 两个不同任务并发抢最后一次，只允许一个实际发送。同轮多分组不多扣次数，明确未发可释放，已发不重复结算。分别核对统计、费用、失败和撤销路径。
2. 首帧空格、连续换行和拆开的代码块标记后接合法 JSON，完整解析且仅一次调用。空流、截断、无效终帧均明确失败，不产生假完成或重复发现。
3. 首组成功后中断再启动，已完成组的实际请求仍为一次。尚未到期的执行任务不能被第二个领取者重复处理，送达未知暂停。恢复后分组、缺口、配额、费用与回执能对账。

未决事项处理
Q11　未知状态不自动重发，不重复收费或自动释放疑似已用额度。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。若用了迁移，另核 tests/test_migrations.py。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_gateway.py tests/test_gateway_stream.py tests/test_admin_usage.py tests/test_review_job.py tests/test_review_validate.py tests/test_worker.py tests/test_jobs.py
$LASTEXITCODE

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-C04.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-C04 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
