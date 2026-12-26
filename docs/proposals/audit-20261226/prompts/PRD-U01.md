# PRD-U01 · 把审核范围、实发记录和关键提示放在同一工作台核对

[实施卡](../PLAN.md#prd-u01) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p2-16) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-U01「把审核范围、实发记录和关键提示放在同一工作台核对」。只执行获准的本卡范围。同一负责人集中完成，按可运行的小步验证，不为卡内每个问题单独派工。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P2-16、P3-01 · R20

完成依赖　PRD-A03、PRD-B06、PRD-C01

决策与停点　Q04 回执正文、期限和密钥、Q14 阅读、性能及现场验收

开工与次序　00 后可以先查对比度。历史发送视图须等 A03 正文权限、B06 映射和 C01 覆盖结果。

集中处理　沿经办人从确认范围、看实发记录、定位缺口到导出的路径复核状态、操作顺序和对比度。同一浏览器场景分别记录失败回退、视觉可读性与核查用时。

修改范围和验证入口

文件　frontend/src/components/result/ResultCanvas.vue、frontend/src/components/ConfirmCanvas.vue、frontend/src/components/result/SentDrawer.vue、frontend/src/components/result/ReceiptStrip.vue、frontend/src/components/result/RailSummary.vue、frontend/src/components/workspace/RunResult.vue、frontend/src/api/runs.ts、backend/app/review/router.py、backend/app/review/service.py、frontend/src/components/result/FindingsRail.vue、frontend/src/components/ResultToolbar.vue、frontend/src/components/result/ExportButton.vue、frontend/src/components/assistant/WorkbenchHome.vue、frontend/src/styles/theme.css。

验证入口　backend/tests/test_runs_api.py、backend/tests/test_session_review.py、frontend/tests/review-session-reads-browser.cjs、frontend/tests/review-result-filters-browser.cjs、frontend/tests/workbench-browser.cjs、frontend/tests/review-density-browser.cjs。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

专项要求　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

实施

1. 标题区依次显示本轮材料、已审范围、缺口和下一个动作。分离三个视图及其加载、失败、已清理和无权限状态。按轮次和分段说明哪些是已记录的用户消息，分别说明失败、重试、未知、未发和部分显示。不得补造历史内容。 在原结果页复用已有原件、引用和处理入口，保留键盘跳转与筛选，不增加独立页面。
2. 遵守设计令牌。按真实背景选择正文颜色和字号，保留焦点、字号缩放、无动画及键盘操作。先检查现有令牌能否满足，避免为局部问题改动全局主题或添加装饰。

验收

1. 改映射后回看旧轮，发送记录与模拟网关相应片段一致。映射加载失败、清理、部分成功、增量及无权限时均无错误原文回退。能从缺口定位并返回，处理与导出状态互不混淆。 从范围确认到核对依据、处置、下一项、导出逐步计时，记录未察觉缺口次数与卡住步骤。
2. 逐视图实测普通提示文字至少 4.5∶1，常规正文以 14px 规范为准。正常及放大字号下不截断关键动作、不仅靠颜色区分状态。附浏览器实测值、窗口和不同主题的手核记录。

未决事项处理
Q04　先去非必要展示。历史正文清除、期限改变、扩大调阅范围与密钥轮换须另确认。
Q14　有测量才报改善。未做真实设备测试写待现场，设计偏离或新页面须单独批准。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_runs_api.py tests/test_session_review.py
$LASTEXITCODE

浏览器或前端验证先阅读上述入口所需配置，按测试要求在隔离环境运行。禁止指向真实站点。

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-U01.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-U01 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
