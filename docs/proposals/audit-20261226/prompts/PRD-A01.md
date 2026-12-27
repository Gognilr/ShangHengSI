# PRD-A01 · 持续集成、升级与恢复

[任务清单](../TASKS.md) · [执行与复用](../PLAN.md#rules) · [决定](../open_questions.md) · [A01 细则](../PLAN.md#prd-a01) · [A04 细则](../PLAN.md#prd-a04)

由总调度授权后将下方整段交给一个新会话。

```text
你是商衡 SI 的 PRD-A01 执行者，使用 Codex GPT-6.3 Astra Medium。按 A01 → A04 顺序，在本会话完成 4 组验收，只交一份 PRD-A01 回执。不得再委派或启动下一任务。

先完整阅读 AGENTS.md 及其指定的工程规范（当前为 docs/ENGINEERING.md，检出版本中如有 CLAUDE.md 也须完整阅读）。计划目录 docs/proposals/audit-20261226/。读 PLAN.md 第〇节及本组全部分项、TASKS.md、AUDIT.md 对应问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对 work/production-remediation-20261226、git log、实际起始 SHA 和已有差异。保护其他任务成果。
前置回执按主责号读取（reports/PRD-编号.md）　00。另查上一组最新交接。原分项依赖在组内按顺序满足，跨组按 TRACE.md 对应分项查证。
以同一候选和制品摘要串起本地 CI、签名预检、配置差异、业务健康与恢复。先核命令及失败返回，再在隔离 VM 用临时测试密钥演练。
复用 A03 的备份与清理证据。分列全量、增量、故障和恢复结果。Q02 限制远端操作，Q05 限制签发和现场操作。CI 配置检查不能代替 VM 实测。

【A01】补齐主线和 PR 的可核验 CI
依据　P1-13 · R02

原分项依赖　PRD-00

决策与停点　Q02 远端检查与仓库设置

开工与次序　先确认所列依赖与授权，按卡内次序验证，使用同一组输入进行相邻回归。

集中处理　沿现有专项工作流核对实际触发事件，先核本地命令，再分开收集 PR、默认分支与分支保护的真实证据。远端未授权时停在本地结论。
文件　拟新增 .github/workflows/product-checks.yml、拟新增 docs/proposals/audit-20261226/ci-matrix.md。
验证方式　按本卡场景核对证据或隔离演练，不新增自动化套件。

实施
1. 保留现有 oneclick-isolated 用途。为实际默认分支和 PR 配置只读最小权限检查，覆盖前端构建、后端代表性业务测试、迁移及隐私样本。用可重现的 Python 3.12、pgvector 和 Node 环境，不用生产凭据。记录路径过滤、跳过语义及所需保护项。

验收
1. 隔离环境先核工作流、命令和故障返回码。获授权后提供PR 的头部提交和默认分支实际提交各自对应的 SHA、真实运行链接及必需检查列表，说明合并后的 SHA 差异，失败样例确实阻断。无远端授权标为待远端核验，不制造提交。

【A04】统一升级预检、配置保护和业务恢复
依据　P1-14、P2-15 · R04

原分项依赖　PRD-00

决策与停点　Q05 升级信任、配置与恢复目标

开工与次序　签名预检和配置保护可先分别核对。两项通过后才做可用性与恢复联验。

集中处理　按同一升级包走管理入口、宿主执行器及升级脚本。先分别验证签名和配置预检，再用同一虚拟机基线走升级、业务探针和恢复。快照人工确认、默认业务备份和签名核验分开留证。
文件　backend/app/ops/server_upgrade.py、backend/app/ops/release_package.py、backend/app/ops/router.py、deploy/ops-agent/server_upgrade_runner.py、deploy/ops-agent/upgrade_agent.py、deploy/scripts/sign_server_release.py、frontend/src/components/ops/ServerUpgrade.vue、frontend/src/api/ops.ts、deploy/scripts/upgrade.sh、deploy/scripts/build_release.sh、deploy/scripts/lib.sh、deploy/Caddyfile、deploy/caddy/start.sh、docs/ops/运维说明.md、deploy/scripts/restore.sh、backend/app/ops/service.py。

实施
1. 沿页面实际触发路径核对两套升级入口。复用已签名发布清单与离线公钥，在执行前再次验证签名、对象摘要、版本、架构和增量基线。停用不符合约束的旧入口。密钥和真实签发均由负责人控制。 正式脚本与 SSH 手动入口采用同一校验和必需备份或快照策略，任一缺失在迁移前停止。 区分应用备份和运维人员确认的快照，注明无法由程序验证的部分。
2. 区分发行模板、托管配置与现场定制。预检差异并先备份，已知模板按规则升级，未知改动生成候选与差异并停在切换前。使文档、实际路径和回滚动作一致。
3. 升级前核对备份、镜像、磁盘、密钥、迁移链与配置快照。升级后验证数据库版本、后端、worker 消费、文件解密及离线虚构任务。异常时停止确认成功，按迁移可逆性分流到镜像回切或备份恢复。 只读复用现有 hosted_upgrade_vm.py 演练入口，不自动覆库。

验收
1. 隔离 VM 使用临时测试信任根。合法全量和增量各通过一次。缺签、非信任签名、包不一致、基线不符时执行器均在写入前停止，任务有原因和审计记录。只有 SHA 相同也不能放行。
2. 在隔离 VM 走原始模板、已定制、配置校验失败、回退四条路径。保留域名与证书引用，冲突时当前站点仍可用，备份能恢复原文件及权限。记录前后摘要，不放现场配置。
3. 同版本 VM 留下正常升级、端口通但 worker 不消费、迁移后恢复三组结果。失败绝不显示成功，恢复后旧任务可读、新任务可处理，记录实际耗时、丢失窗口与批准目标的差距。 补测应用异常、转换失败和迁移中断。恢复后核对原件、映射、权限、报告和再次备份。

【共用验证与边界】
适用 A04　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。
适用 A04　只在隔离 VM 用临时测试密钥和虚构配置演练，禁止动真实服务、正式密钥和生产库。

Q02　只给本地核对结果。未获授权不推送、不发 PR、不改分支保护，不把 CI 写成已绿。
Q05　仅做隔离 VM 演练。签名私钥、生产机、正式备份及覆库操作一律排除。

验证入口按文件去重，共 6 个。按原分项范围选用，禁止批量照单重跑。仅在原分项确有需要时补充其允许的代表性业务用例，只读入口不得修改。
backend/tests/test_server_upgrade.py（A04）
backend/tests/test_release_package.py（A04）
backend/tests/test_ops_upgrade.py（A04）
frontend/tests/ops-release-job-browser.cjs（A04）
backend/tests/test_backup_restore.py（A04）
backend/tests/test_ops.py（A04）

对照 PLAN.md 第〇节，先查已有证据。候选、环境、输入、依赖与断言一致且未受影响的通过项直接引用。沿用虚构样本，记录改前反例，改后以原输入复验并覆盖必要相邻路径。按具体用例去重，已选整文件时去掉重复单例。缺证据、变更或新失败时只补对应范围，说明原因，保留全部验收断言。

后端命令按 PLAN.md 第〇节选取本组受影响入口，一次传入去重后的相对路径或 pytest 节点。使用迁移时核对 test_migrations.py。前端改动在本组定稿后统一构建，按入口在真实浏览器核对。每条命令立即读取 $LASTEXITCODE。整仓仅在 Z 执行。

仅用隔离环境、虚构输入和模拟模型。PowerShell 下后端只在 Docker Python 3.12、aireview-backend-test、aireview-test 网络和 aireview-db 镜像的 pgvector 测试库运行。保持原件只读加密、非所有者 404、local_only 零外发、统一网关复检及既有法规同步边界。财务沿用 Decimal、ROUND_HALF_UP。禁止真实模型、外部下载、真实材料、生产、OA、企业密钥、新增外联与中间件。保护 AGENTS.md、工程规范、SPEC 和设计文档。禁止推送、合并、打标签、签发、发布或部署。

【交付】
只在各分项原文件范围内工作，文档、审批、迁移和只读边界逐项生效。范围外先报告。保留专门交付物。按授权小步提交，git add 只列具体文件，提交以 PRD-A01 开头，用英语或日语说明，正文可标原分项。
只更新 TASKS.md 主责 PRD-A01 一行、适用的 open_questions.md 决定并交 reports/PRD-A01.md 一页回执。按原分项和序号记录改动、条件、证据号、命令、回读退出码、复用来源、未验证项和风险。部分通过写进行中。完成后交回总调度，停在本组。
```
