# PRD-A02 · 闭合账号找回和历史原件授权

[实施卡](../PLAN.md#prd-a02) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p1-12) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-A02「闭合账号找回和历史原件授权」。只执行获准的本卡范围。同一负责人集中完成，按可运行的小步验证，不为卡内每个问题单独派工。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P1-12 · R03

完成依赖　PRD-00

决策与停点　Q03 账号恢复与材料授权

开工与次序　业务与安全负责人确认恢复矩阵后才允许进入实现。

集中处理　先交一张找回权限矩阵。Q03 未签认时停在矩阵，不实施登录路径。签认后按同一矩阵一次修改管理端、本人入口、会话和设备撤销，并复验历史原件权限。

修改范围和验证入口

文件　拟新增 docs/proposals/audit-20261226/recovery-policy.md、backend/app/admin/users.py、backend/app/auth/router.py、backend/app/auth/service.py、backend/app/auth/schemas.py、backend/app/security/sessions.py、backend/app/security/deps.py、backend/app/audit/service.py、frontend/src/api/admin.ts、frontend/src/api/auth.ts、frontend/src/views/settings/Users.vue、frontend/src/components/ChangePasswordDialog.vue、frontend/src/views/Login.vue。

验证入口　backend/tests/test_admin_users.py、backend/tests/test_auth.py、backend/tests/test_admin_roles.py、backend/tests/test_bid_original_access.py、frontend/tests/account-organization-browser.cjs。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

专项要求　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。

专项要求　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

实施

1. 列出本人、账号管理员、审批人、系统管理员对旧会话、设备、历史原件和派生文件的权限表。优先采用可独立核验本人的已有渠道，缺失时只允许冻结并转线下核验。明确恢复凭据的签发、时限、撤销、通知及审计。
2. 由后端执行身份确认、授权隔离、过期与一次性状态。旧接口停止接受管理员代设的可用登录密码，撤销旧会话及设备凭据，审计不落凭据。无可用渠道采用已批准的冻结流程。

验收

1. 矩阵覆盖本人正常改密、他人发起、同人自批、重复申请、超时、无核验渠道、重新启用与离职。各情形均有服务端决定和历史材料可见性，业务与安全负责人确认方案后才能实施。
2. 用虚构甲乙账号与独立管理员验证。管理员不能单方取得甲的原件、预览、下载或导出，乙跨用户仍返回 404。正常本人恢复成功，旧会话、超时或已用凭据均失效，审计可追踪且无明文。

未决事项处理
Q03　可先出角色矩阵。禁止启用管理员单方接管、代用密码或新增外部渠道。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。若用了迁移，另核 tests/test_migrations.py。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_admin_users.py tests/test_auth.py tests/test_admin_roles.py tests/test_bid_original_access.py
$LASTEXITCODE

浏览器或前端验证先阅读上述入口所需配置，按测试要求在隔离环境运行。禁止指向真实站点。

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-A02.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-A02 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
