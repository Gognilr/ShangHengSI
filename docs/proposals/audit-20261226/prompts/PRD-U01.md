# PRD-U01 · 工作台、长文阅读与说明校正

[任务清单](../TASKS.md) · [执行与复用](../PLAN.md#rules) · [决定](../open_questions.md) · [U01 细则](../PLAN.md#prd-u01) · [U02 细则](../PLAN.md#prd-u02) · [U03 细则](../PLAN.md#prd-u03)

由总调度授权后将下方整段交给一个新会话。

```text
你是商衡 SI 的 PRD-U01 执行者，使用 Codex GPT-6.3 Astra Medium。按 U01 → U02 → U03 顺序，在本会话完成 6 组验收，只交一份 PRD-U01 回执。不得再委派或启动下一任务。

先完整阅读 AGENTS.md 及其指定的工程规范（当前为 docs/ENGINEERING.md，检出版本中如有 CLAUDE.md 也须完整阅读）。计划目录 docs/proposals/audit-20261226/。读 PLAN.md 第〇节及本组全部分项、TASKS.md、AUDIT.md 对应问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对 work/production-remediation-20261226、git log、实际起始 SHA 和已有差异。保护其他任务成果。
前置回执按主责号读取（reports/PRD-编号.md）　A03、B05、C01、00、A02、A01、A05、B07、D01、D04。另查上一组最新交接。原分项依赖在组内按顺序满足，跨组按 TRACE.md 对应分项查证。
同机先测长文、大表和 PDF，再联合处理本轮范围、实发记录、引文跳转与可读性。界面定稿后，按各组证据逐项核定 W01～W13。
前端定稿后集中构建，复用一轮浏览器会话测试两类工作。U03 仅做文档，沿用已有证据，不因改说明重跑业务。受保护文件只提建议，现场和签发状态单列。

【U01】把审核范围、实发记录和关键提示放在同一工作台核对
依据　P2-16、P3-01 · R20

原分项依赖　PRD-A03、PRD-B06、PRD-C01

决策与停点　Q04 回执正文、期限和密钥、Q14 阅读、性能及现场验收

开工与次序　00 后可以先查对比度。历史发送视图须等 A03 正文权限、B06 映射和 C01 覆盖结果。

集中处理　沿经办人从确认范围、看实发记录、定位缺口到导出的路径复核状态、操作顺序和对比度。同一浏览器场景分别记录失败回退、视觉可读性与核查用时。
文件　frontend/src/components/result/ResultCanvas.vue、frontend/src/components/ConfirmCanvas.vue、frontend/src/components/result/SentDrawer.vue、frontend/src/components/result/ReceiptStrip.vue、frontend/src/components/result/RailSummary.vue、frontend/src/components/workspace/RunResult.vue、frontend/src/api/runs.ts、backend/app/review/router.py、backend/app/review/service.py、frontend/src/components/result/FindingsRail.vue、frontend/src/components/ResultToolbar.vue、frontend/src/components/result/ExportButton.vue、frontend/src/components/assistant/WorkbenchHome.vue、frontend/src/styles/theme.css。

实施
1. 标题区依次显示本轮材料、已审范围、缺口和下一个动作。分离三个视图及其加载、失败、已清理和无权限状态。按轮次和分段说明哪些是已记录的用户消息，分别说明失败、重试、未知、未发和部分显示。不得补造历史内容。 在原结果页复用已有原件、引用和处理入口，保留键盘跳转与筛选，不增加独立页面。
2. 遵守设计令牌。按真实背景选择正文颜色和字号，保留焦点、字号缩放、无动画及键盘操作。先检查现有令牌能否满足，避免为局部问题改动全局主题或添加装饰。

验收
1. 改映射后回看旧轮，发送记录与模拟网关相应片段一致。映射加载失败、清理、部分成功、增量及无权限时均无错误原文回退。能从缺口定位并返回，处理与导出状态互不混淆。 从范围确认到核对依据、处置、下一项、导出逐步计时，记录未察觉缺口次数与卡住步骤。
2. 逐视图实测普通提示文字至少 4.5∶1，常规正文以 14px 规范为准。正常及放大字号下不截断关键动作、不仅靠颜色区分状态。附浏览器实测值、窗口和不同主题的手核记录。

【U02】集中优化长正文、大表和 PDF 定位
依据　P2-17 · R21

原分项依赖　PRD-00

决策与停点　Q14 阅读、性能及现场验收

开工与次序　先确认所列依赖与授权，按卡内次序验证，使用同一组输入进行相邻回归。

集中处理　同设备、同一批问题先测改前数据。正文网格和 PDF 页调度分别定位瓶颈，沿同一组跳转、切换及返回动作复测。没有证据的部分保留原实现。
文件　frontend/src/components/ConfirmCanvas.vue、frontend/src/components/result/ResultCanvas.vue、frontend/src/components/result/FindingsRail.vue、frontend/src/components/workspace/ReviewPane.vue、frontend/src/components/DocPreview.vue、frontend/src/api/preview.ts。

实施
1. 先按同机同输入记录首屏、跳转、长任务和峰值内存。优先显示命中附近上下文，允许双向扩展。确有瓶颈再限制大表渲染窗口，保留合并格、行列标题、选区、键盘顺序和编辑偏移。
2. 测量加载顺序与跳转耗时。优先获取目标页和可见页信息，逐步修正占位高度，撤销旧请求或忽略过期结果，继续复用现有画布回收、文件授权和失效逻辑。

验收
1. 在 2,000 段、含合并格大表、超长单段及 100 处问题样本上，首中尾定位准确，切换视图和返回不漂移，编辑和保存位置正确。报告同机前后测量与目标差距，未见收益不引入复杂渲染。
2. 300 页虚构 PDF 含混合页宽。首屏、首跳远页、连续点击、切文件和失权场景均核对。最后目标及高亮正确，返回保持位置，旧页不覆盖新页，连续操作后画布可回收。附 P95、峰值内存及低配实测状态。

【U03】逐项核定并校正 13 处说明差异（限文档）
依据　A7 · R23

原分项依赖　PRD-A02、PRD-A04、PRD-A06、PRD-B07、PRD-C01、PRD-C03、PRD-D03、PRD-D04

决策与停点　Q01 候选、分支和签收人、Q06 双授权与依赖交付、Q05 升级信任、配置与恢复目标

开工与次序　00 后可先记录差异，按 W01～W13 逐项确认涉及的证据，写入前核实文档授权。与 Z 相关的发行状态留给最终候选复核。

集中处理　先登记 W01–W13。每项用其负责卡实测核对，确认后只改授权范围内的用户和运维说明。保护文件交具体替换建议，留给 Z 核对。
文件　拟新增 docs/proposals/audit-20261226/doc-reconciliation.md、README.md、README.zh-CN.md、README.ja.md、docs/ops/运维说明.md、docs/ops/服务器升级规范.md。
验证方式　按本卡场景核对证据或隔离演练，不新增自动化套件。

实施
1. 按 TRACE 中 W01–W13 填写当前文字、实现、预期行为、修复或改文档的责任、建议替换段落、需决策人及证据。区分源码、已发布安装包、已部署现场和待签发候选。实现仍未通过的保留待核。
2. 仅改 W01–W13 已有证据且授权修改的说明。逐语核对桌面版本与发行地址、直接访问与账号恢复、许可范围、签名和配置差异处理。对受保护文件交付逐项替换建议，保持原文不动。

验收
1. 13 项各有可用于合并的具体说明或明确待决条件。区分直接权限与找回身份、实际升级与文档流程、当前候选与历史发布。受保护文件零改动，交 Z 按最终证据复核。
2. 用户可按说明核对所见版本、适用授权及权限。按 VM 已验流程逐步核对升级、配置与恢复章节，未核实的状态无成功承诺。13 条都有已校正路径或待授权的具体建议和负责人。

【共用验证与边界】
适用 U01、U02　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

Q01　本地授权按 Q01 最新记录，核对实际候选、签收与文档改动边界。
Q04　先去非必要展示。历史正文清除、期限改变、扩大调阅范围与密钥轮换须另确认。
Q05　仅做隔离 VM 演练。签名私钥、生产机、正式备份及覆库操作一律排除。
Q06　先整理证据和候选文案。无明确分发依据的制品暂停对外交付，不自行重写许可证。
Q14　有测量才报改善。未做真实设备测试写待现场，设计偏离或新页面须单独批准。

验证入口按文件去重，共 9 个。按原分项范围选用，禁止批量照单重跑。仅在原分项确有需要时补充其允许的代表性业务用例，只读入口不得修改。
backend/tests/test_runs_api.py（U01，先查 B05、C01 回执）
backend/tests/test_session_review.py（U01，先查 B05 回执）
frontend/tests/review-session-reads-browser.cjs（U01、U02，先查 C01 回执）
frontend/tests/review-result-filters-browser.cjs（U01，先查 C01 回执）
frontend/tests/workbench-browser.cjs（U01）
frontend/tests/review-density-browser.cjs（U01、U02）
frontend/tests/review-long-load-browser.cjs（U02）
frontend/tests/review-save-browser.cjs（U02）
backend/tests/test_preview_api.py（U02）

对照 PLAN.md 第〇节，先查已有证据。候选、环境、输入、依赖与断言一致且未受影响的通过项直接引用。沿用虚构样本，记录改前反例，改后以原输入复验并覆盖必要相邻路径。按具体用例去重，已选整文件时去掉重复单例。缺证据、变更或新失败时只补对应范围，说明原因，保留全部验收断言。

后端命令按 PLAN.md 第〇节选取本组受影响入口，一次传入去重后的相对路径或 pytest 节点。使用迁移时核对 test_migrations.py。前端改动在本组定稿后统一构建，按入口在真实浏览器核对。每条命令立即读取 $LASTEXITCODE。整仓仅在 Z 执行。

仅用隔离环境、虚构输入和模拟模型。PowerShell 下后端只在 Docker Python 3.12、aireview-backend-test、aireview-test 网络和 aireview-db 镜像的 pgvector 测试库运行。保持原件只读加密、非所有者 404、local_only 零外发、统一网关复检及既有法规同步边界。财务沿用 Decimal、ROUND_HALF_UP。禁止真实模型、外部下载、真实材料、生产、OA、企业密钥、新增外联与中间件。保护 AGENTS.md、工程规范、SPEC 和设计文档。禁止推送、合并、打标签、签发、发布或部署。

【交付】
只在各分项原文件范围内工作，文档、审批、迁移和只读边界逐项生效。范围外先报告。保留专门交付物。按授权小步提交，git add 只列具体文件，提交以 PRD-U01 开头，用英语或日语说明，正文可标原分项。
只更新 TASKS.md 主责 PRD-U01 一行、适用的 open_questions.md 决定并交 reports/PRD-U01.md 一页回执。按原分项和序号记录改动、条件、证据号、命令、回读退出码、复用来源、未验证项和风险。部分通过写进行中。完成后交回总调度，停在本组。
```
