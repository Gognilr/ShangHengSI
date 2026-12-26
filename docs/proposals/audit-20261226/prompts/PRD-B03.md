# PRD-B03 · 统一保留词审批和局部放行范围

[实施卡](../PLAN.md#prd-b03) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p1-03) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-B03「统一保留词审批和局部放行范围」。只执行获准的本卡范围。同一负责人集中完成，按可运行的小步验证，不为卡内每个问题单独派工。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P1-03、P1-04 · R07

完成依赖　PRD-B01

决策与停点　Q08 保留词和局部授权

开工与次序　需 B01 已签认的样本与分母，评分实现可随后补齐。

集中处理　沿个人保留、共享审批、单次例外三种操作核对授权来源和有效期。统一执行优先级，跨用户审批与同值跨位置仍分别验证。不得将局部确认写成共享许可。

修改范围和验证入口

文件　backend/app/redaction/keep_terms.py、backend/app/redaction/engine.py、backend/app/admin/redaction.py、frontend/src/components/settings/KeepTerms.vue、frontend/src/api/admin.ts、backend/app/redaction/leaks.py、backend/app/redaction/recheck.py、backend/app/redaction/outbound.py、backend/app/redaction/router.py、backend/app/llm/gateway.py、frontend/src/components/LeakPanel.vue、frontend/src/api/redaction.ts。

验证入口　backend/tests/test_keep_terms.py、backend/tests/test_admin_redaction.py、backend/tests/test_redaction_golden.py、backend/tests/test_a03_outbound.py、backend/tests/test_recheck.py、backend/tests/test_redaction_api.py、backend/tests/test_review_dispatch_gate.py。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

专项要求　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。

专项要求　仅增补 backend/tests/fixtures/redaction_golden/ 下本卡虚构 .txt 和 .yaml 配对标注，识别不另写测试函数。涉及还原和出站以 golden 和 test_a03_outbound.py 验证。

专项要求　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

实施

1. 两个用户重复保留只能产生待审候选。移除未审批共享命中对默认识别的影响，梳理旧候选和缓存，撤销后及时失效。敏感词和强规则优先，审批不得展示其他用户原文。
2. 绑定材料版本、文件、节点、字符范围、内容指纹与本次发送授权。确认页复检和实际发送共用相同判断，无法对齐的片段保持拦截。旧的无位置许可不得等效成全局白名单。

验收

1. 甲乙各保留同一虚构项目简称，丙仍遮盖。批准后仅在约定边界生效，撤销后新任务恢复遮盖。强规则同名仍受保护，前端状态和最终请求一致。
2. 同值两处及跨文件重复，确认第一处仍拦第二处。修改文档、重新分段、切换轮次后旧许可不得扩散，未通过时模拟发送次数为零。验证合法同轮重试与只检查模式。

未决事项处理
Q08　无审批禁止共享，无法定位或已经过期按拦截处理，旧的全局例外不得直接继承。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。若用了迁移，另核 tests/test_migrations.py。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_keep_terms.py tests/test_admin_redaction.py tests/test_redaction_golden.py tests/test_a03_outbound.py tests/test_recheck.py tests/test_redaction_api.py tests/test_review_dispatch_gate.py
$LASTEXITCODE

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-B03.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-B03 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
