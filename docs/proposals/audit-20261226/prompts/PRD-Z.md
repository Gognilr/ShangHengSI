# PRD-Z · 同一候选联合验收

[任务清单](../TASKS.md) · [执行与复用](../PLAN.md#rules) · [决定](../open_questions.md) · [Z 细则](../PLAN.md#prd-z)

由总调度授权后将下方整段交给一个新会话。

```text
你是商衡 SI 的 PRD-Z 独立验收者，只做列明的核查、验证和文档，不改实现、测试或运行配置，使用 Codex GPT-6.3 Astra Medium。按 Z 顺序，在本会话完成 1 组验收，只交一份 PRD-Z 回执。不得再委派或启动下一任务。

先完整阅读 AGENTS.md 及其指定的工程规范（当前为 docs/ENGINEERING.md，检出版本中如有 CLAUDE.md 也须完整阅读）。计划目录 docs/proposals/audit-20261226/。读 PLAN.md 第〇节及本组全部分项、TASKS.md、AUDIT.md 对应问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对 work/production-remediation-20261226、git log、实际起始 SHA 和已有差异。保护其他任务成果。
前置回执按主责号读取（reports/PRD-编号.md）　A01、A05、C01、D04、U01。另查上一组最新交接。原分项依赖在组内按顺序满足，跨组按 TRACE.md 对应分项查证。
由全新的独立会话冻结候选，核对所有前置报告、34 个问题、53 组验收和 13 处文档差异，执行唯一一次整仓门禁并出具 release-decision.md。
回读已有证据，按变更补受影响联验。整仓一次，前端构建按 Z 要求核实。同一冻结候选已有完整 Z 记录时直接引用。只做验收，缺陷交回纠偏。

【Z】冻结同一候选并联合验收
依据　全局 · R23

原分项依赖　PRD-A01、PRD-A05、PRD-C02、PRD-C04、PRD-D05、PRD-U01、PRD-U02、PRD-U03

决策与停点　Q01 候选、分支和签收人、Q02 远端检查与仓库设置、Q05 升级信任、配置与恢复目标、Q06 双授权与依赖交付、Q07 样本与风险阈值、Q14 阅读、性能及现场验收

开工与次序　先核对所有直接及传递前置，核实适用的业务结论和未决现场范围。只验收，不夹带整改。

集中处理　按实际候选和变更影响复核全链路。先查全部任务报告与 34 项风险，再按仓库命令整仓一次，最后区分工程、隔离 VM、现场、签发及用户验收。工具箱不参与。
文件　拟新增 docs/proposals/audit-20261226/release-decision.md、docs/proposals/audit-20261226/doc-reconciliation.md。
验证方式　按联合验收顺序回读证据并在同一候选上执行整仓。

实施
1. 核对所有前置卡、34 条问题与 13 条说明差异。冻结候选，在 Docker 按仓库 Z 规则执行一次整仓后端测试、前端构建和代表性联验，核对同 SHA 的 CI、许可清单与隔离升级恢复。逐项标明模拟、独立审核、真实 Windows、Word 或 WPS、低配机 24 小时、现场与用户验收状态。

验收
1. 保留命令、环境、样本、制品摘要、退出码回读、失败与复验记录。签发前所有适用 P1 均有实证且无未决阻断。逐项写出可交付范围和不能放行原因。无真实批准只能给工程结论，不能签发、部署、覆盖生产、合并或打标签。

【共用验证与边界】
适用 Z　整仓后端使用仓库根挂载到 /srv，工作目录 /srv/backend，确保 deploy 和 frontend 可见。前端执行 npm --prefix frontend run build。保留失败项与未经许可的现场停点。

Q01　本地授权按 Q01 最新记录，核对实际候选、签收与文档改动边界。
Q02　只给本地核对结果。未获授权不推送、不发 PR、不改分支保护，不把 CI 写成已绿。
Q05　仅做隔离 VM 演练。签名私钥、生产机、正式备份及覆库操作一律排除。
Q06　先整理证据和候选文案。无明确分发依据的制品暂停对外交付，不自行重写许可证。
Q07　准许只读设计样本。无有效分母不得下总体覆盖结论，未获授权不得以真实材料或模型补数。
Q14　有测量才报改善。未做真实设备测试写待现场，设计偏离或新页面须单独批准。

先核对各组证据及缺口。按冻结候选做独立联合验收，复用不受影响的专项记录。

Z 唯一整仓命令。先核实是否已有本次冻结候选的 Z 记录，缺失时在仓库根执行并回读退出码。前端按工程规范构建并回读退出码。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}:/srv" -w /srv/backend aireview-backend-test pytest -q
$LASTEXITCODE

仅用隔离环境、虚构输入和模拟模型。PowerShell 下后端只在 Docker Python 3.12、aireview-backend-test、aireview-test 网络和 aireview-db 镜像的 pgvector 测试库运行。保持原件只读加密、非所有者 404、local_only 零外发、统一网关复检及既有法规同步边界。财务沿用 Decimal、ROUND_HALF_UP。禁止真实模型、外部下载、真实材料、生产、OA、企业密钥、新增外联与中间件。保护 AGENTS.md、工程规范、SPEC 和设计文档。禁止推送、合并、打标签、签发、发布或部署。

【交付】
只在各分项原文件范围内工作，文档、审批、迁移和只读边界逐项生效。范围外先报告。保留专门交付物。按授权小步提交，git add 只列具体文件，提交以 PRD-Z 开头，用英语或日语说明，正文可标原分项。
只更新 TASKS.md 主责 PRD-Z 一行、适用的 open_questions.md 决定并交 reports/PRD-Z.md 一页回执。按原分项和序号记录改动、条件、证据号、命令、回读退出码、复用来源、未验证项和风险。部分通过写进行中。提交放行建议，交回总调度独立终审。
```
