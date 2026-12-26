# PRD-A03 · 统一外发审计、正文留存和异常日志

[实施卡](../PLAN.md#prd-a03) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p1-05) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-A03「统一外发审计、正文留存和异常日志」。只执行获准的本卡范围。同一负责人集中完成，按可运行的小步验证，不为卡内每个问题单独派工。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P1-05、P2-03 · R03、R10

完成依赖　PRD-00

决策与停点　Q04 回执正文、期限和密钥、Q05 升级信任、配置与恢复目标

开工与次序　权限、日志可分别查证。迁移前完成访问限制，并取得留存和恢复授权。

集中处理　用同一批正常、拒发、上游异常和流中断记录追到管理端、本人回执、数据库与容器日志。先收紧访问，再按获批期限处理存量，最后以同一组标记检查清理、恢复和错误路径。Q04 或 Q05 未决时不碰存量和密钥。

修改范围和验证入口

文件　backend/app/admin/data.py、backend/app/security/permissions.py、backend/app/review/service.py、backend/app/bid/results.py、backend/app/audit/service.py、frontend/src/api/admin.ts、frontend/src/views/settings/Data.vue、backend/app/llm/gateway.py、backend/app/review/job.py、backend/app/backup/retention.py、backend/app/security/rotate.py、backend/app/security/crypto.py、backend/app/backup/restore.py、backend/app/admin/settings_store.py、backend/app/main.py、backend/app/security/errors.py、backend/app/worker.py、backend/app/tasks/pipeline.py、backend/app/assistant/job.py、backend/app/bid/model.py、backend/app/db/session.py、backend/app/config.py、deploy/docker-compose.yml。

验证入口　backend/tests/test_admin_data.py、backend/tests/test_admin_roles.py、backend/tests/test_runs_api.py、backend/tests/test_bid_original_access.py、backend/tests/test_gateway.py、backend/tests/test_gateway_stream.py、backend/tests/test_retention.py、backend/tests/test_rotate_key.py、backend/tests/test_backup_restore.py、backend/tests/test_log_safety.py、backend/tests/test_worker.py。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

专项要求　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。

专项要求　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

实施

1. 逐项核对列表、详情、错误、原件与按轮回执的响应字段。移除常规审计接口的请求、响应、自由文本异常和可复原片段，保留状态、时间、字符计数与关联号。例外查阅需另经批准。
2. 按批准期限最小化留存。用既有加密设施保护需保留的请求、响应，去除非必要错误正文。分批迁移遗留明文，校验后再清旧字段，协调独立审计事务、计数、密钥轮换及备份还原。
3. 先用虚构标记检查服务器日志、SQLAlchemy 参数、数据库异常与嵌套堆栈。不虚构已发生泄露。逐层核对解析异常、输入校验、数据库异常、网关超时或异常响应、流中断、worker 失败。使用允许字段清单，限制堆栈和嵌套异常输出。独立检查日志、任务失败原因、审计和客户端四处。

验收

1. 以本人、另一用户、仅审计、管理员四种身份核对成功、失败、拦截、已清理记录。非所有者不能取正文或错误片段，元数据不泄露，本人可查保留期内对应轮次，访问事件有据可查。
2. 在隔离库回放新旧、成功、失败、流式、撤销和到期记录。裸字段及错误中无虚构标记，合法解密回执一致，清理后不可读。中断重试、轮换及从备份恢复后重跑过期策略均有证据，不依赖回退到明文。
3. 四类失败中布置不同虚构标记，逐一检查上述四处及容器输出。原文、文件名、映射、密钥与上游回显零命中，均可用关联号定位失败阶段。若发现新落点在范围外，列明路径后停。

未决事项处理
Q04　先去非必要展示。历史正文清除、期限改变、扩大调阅范围与密钥轮换须另确认。
Q05　仅做隔离 VM 演练。签名私钥、生产机、正式备份及覆库操作一律排除。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。若用了迁移，另核 tests/test_migrations.py。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_admin_data.py tests/test_admin_roles.py tests/test_runs_api.py tests/test_bid_original_access.py tests/test_gateway.py tests/test_gateway_stream.py tests/test_retention.py tests/test_rotate_key.py tests/test_backup_restore.py tests/test_log_safety.py tests/test_worker.py
$LASTEXITCODE

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-A03.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-A03 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
