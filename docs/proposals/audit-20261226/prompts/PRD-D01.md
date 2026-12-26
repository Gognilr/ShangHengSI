# PRD-D01 · 从多份招标材料提取要求并逐条判定

[实施卡](../PLAN.md#prd-d01) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p1-09) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-D01「从多份招标材料提取要求并逐条判定」。只执行获准的本卡范围。同一负责人集中完成，按可运行的小步验证，不为卡内每个问题单独派工。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P1-09、P1-08 · R16

完成依赖　PRD-00

决策与停点　Q12 招投标判断及处置

开工与次序　先确认所列依赖与授权，按卡内次序验证，使用同一组输入进行相邻回归。

集中处理　复用同一组招标文件、补遗和双阈值承诺。先按文件重置章节并核对提取分母，再保留比较符与适用范围，最后按投标人和要求计算，不让同类要求共用首条结果。

修改范围和验证入口

文件　backend/app/bid/requirements.py、backend/app/bid/extract.py、backend/app/bid/results.py、frontend/src/components/bid/BidRequirements.vue、frontend/src/components/bid/BidClauseSources.vue、backend/app/bid/checks.py、backend/app/bid/compliance.py、backend/app/bid/conclusion.py、backend/app/export/bid_docx.py。

验证入口　backend/tests/test_bid_requirements.py、backend/tests/test_bid_projects.py、frontend/tests/bid-materials-browser.cjs、backend/tests/test_bid_checks.py、backend/tests/test_bid_conclusion.py、backend/tests/test_bid_report.py。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

专项要求　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

专项要求　标书界面另须通读 docs/v34/design/bid-frontend-spec.md。结构、文案、令牌和顺序照规范执行，偏离须事先确认，回执附“十条已自查”。

实施

1. 每份文件单独识别章节与区域，保留补遗、澄清、标段与来源位置。覆盖核查从原始显式标记独立计数，记录格式页等排除依据，不能让同一过滤器同时消去分子和分母。
2. 只消除无语义的格式差异。比较符、小数点、百分比、单位、正负号、否定、标段及适用范围参与区分。完全等价项保留所有来源，冲突补遗交人工判定适用关系。
3. 按投标人、标段、要求及其适用范围传递独立参数和原件证据。可复用事实提取，判定及原因逐条计算。没有明确适用关系或依据不足时进入人工核对。

验收

1. 原招标文件末尾为投标文件格式页，下一份无标题补遗首句含否决标记。交换顺序仍提取首句，真正格式页有排除原因。去掉一项提取结果时覆盖检查会暴露缺口。
2. 压力 ≥1.5 MPa 和 ≤15 MPa 分别保存，纯排版重复可合并且每处均可定位。相同文字但不同标段不串用，冲突条件均可见。
3. 两项上限 30 天与 20 天，承诺 25 天，正反顺序均一项满足、一项不满足。换标段、缺原件时不套用判断。页面、清单和 Word 的编号、依据、位置相同。

未决事项处理
Q12　有冲突或缺证据转人工。不得自动作废投标、作中标推荐或把新线索沿用旧排除。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_bid_requirements.py tests/test_bid_projects.py tests/test_bid_checks.py tests/test_bid_conclusion.py tests/test_bid_report.py
$LASTEXITCODE

浏览器或前端验证先阅读上述入口所需配置，按测试要求在隔离环境运行。禁止指向真实站点。

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-D01.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-D01 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
