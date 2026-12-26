# PRD-A04 · 统一升级预检、配置保护和业务恢复

[实施卡](../PLAN.md#prd-a04) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p1-14) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-A04「统一升级预检、配置保护和业务恢复」。只执行获准的本卡范围。同一负责人集中完成，按可运行的小步验证，不为卡内每个问题单独派工。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P1-14、P2-15 · R04

完成依赖　PRD-00

决策与停点　Q05 升级信任、配置与恢复目标

开工与次序　签名预检和配置保护可先分别核对。两项通过后才做可用性与恢复联验。

集中处理　按同一升级包走管理入口、宿主执行器及升级脚本。先分别验证签名和配置预检，再用同一虚拟机基线走升级、业务探针和恢复。快照人工确认、默认业务备份和签名核验分开留证。

修改范围和验证入口

文件　backend/app/ops/server_upgrade.py、backend/app/ops/release_package.py、backend/app/ops/router.py、deploy/ops-agent/server_upgrade_runner.py、deploy/ops-agent/upgrade_agent.py、deploy/scripts/sign_server_release.py、frontend/src/components/ops/ServerUpgrade.vue、frontend/src/api/ops.ts、deploy/scripts/upgrade.sh、deploy/scripts/build_release.sh、deploy/scripts/lib.sh、deploy/Caddyfile、deploy/caddy/start.sh、docs/ops/运维说明.md、deploy/scripts/restore.sh、backend/app/ops/service.py。

验证入口　backend/tests/test_server_upgrade.py、backend/tests/test_release_package.py、backend/tests/test_ops_upgrade.py、frontend/tests/ops-release-job-browser.cjs、backend/tests/test_backup_restore.py、backend/tests/test_ops.py。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

专项要求　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

专项要求　只在隔离 VM 用临时测试密钥和虚构配置演练，禁止动真实服务、正式密钥和生产库。

实施

1. 沿页面实际触发路径核对两套升级入口。复用已签名发布清单与离线公钥，在执行前再次验证签名、对象摘要、版本、架构和增量基线。停用不符合约束的旧入口。密钥和真实签发均由负责人控制。 正式脚本与 SSH 手动入口采用同一校验和必需备份或快照策略，任一缺失在迁移前停止。 区分应用备份和运维人员确认的快照，注明无法由程序验证的部分。
2. 区分发行模板、托管配置与现场定制。预检差异并先备份，已知模板按规则升级，未知改动生成候选与差异并停在切换前。使文档、实际路径和回滚动作一致。
3. 升级前核对备份、镜像、磁盘、密钥、迁移链与配置快照。升级后验证数据库版本、后端、worker 消费、文件解密及离线虚构任务。异常时停止确认成功，按迁移可逆性分流到镜像回切或备份恢复。 只读复用现有 hosted_upgrade_vm.py 演练入口，不自动覆库。

验收

1. 隔离 VM 使用临时测试信任根。合法全量和增量各通过一次。缺签、非信任签名、包不一致、基线不符时执行器均在写入前停止，任务有原因和审计记录。只有 SHA 相同也不能放行。
2. 在隔离 VM 走原始模板、已定制、配置校验失败、回退四条路径。保留域名与证书引用，冲突时当前站点仍可用，备份能恢复原文件及权限。记录前后摘要，不放现场配置。
3. 同版本 VM 留下正常升级、端口通但 worker 不消费、迁移后恢复三组结果。失败绝不显示成功，恢复后旧任务可读、新任务可处理，记录实际耗时、丢失窗口与批准目标的差距。 补测应用异常、转换失败和迁移中断。恢复后核对原件、映射、权限、报告和再次备份。

未决事项处理
Q05　仅做隔离 VM 演练。签名私钥、生产机、正式备份及覆库操作一律排除。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_server_upgrade.py tests/test_release_package.py tests/test_ops_upgrade.py tests/test_backup_restore.py tests/test_ops.py
$LASTEXITCODE

浏览器或前端验证先阅读上述入口所需配置，按测试要求在隔离环境运行。禁止指向真实站点。

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-A04.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-A04 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
