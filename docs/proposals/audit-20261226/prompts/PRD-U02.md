# PRD-U02 · 集中优化长正文、大表和 PDF 定位

[实施卡](../PLAN.md#prd-u02) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p2-17) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-U02「集中优化长正文、大表和 PDF 定位」。只执行获准的本卡范围。同一负责人集中完成，按可运行的小步验证，不为卡内每个问题单独派工。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P2-17 · R21

完成依赖　PRD-00

决策与停点　Q14 阅读、性能及现场验收

开工与次序　先确认所列依赖与授权，按卡内次序验证，使用同一组输入进行相邻回归。

集中处理　同设备、同一批问题先测改前数据。正文网格和 PDF 页调度分别定位瓶颈，沿同一组跳转、切换及返回动作复测。没有证据的部分保留原实现。

修改范围和验证入口

文件　frontend/src/components/ConfirmCanvas.vue、frontend/src/components/result/ResultCanvas.vue、frontend/src/components/result/FindingsRail.vue、frontend/src/components/workspace/ReviewPane.vue、frontend/src/components/DocPreview.vue、frontend/src/api/preview.ts。

验证入口　frontend/tests/review-long-load-browser.cjs、frontend/tests/review-density-browser.cjs、frontend/tests/review-save-browser.cjs、frontend/tests/review-session-reads-browser.cjs、backend/tests/test_preview_api.py。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

专项要求　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

实施

1. 先按同机同输入记录首屏、跳转、长任务和峰值内存。优先显示命中附近上下文，允许双向扩展。确有瓶颈再限制大表渲染窗口，保留合并格、行列标题、选区、键盘顺序和编辑偏移。
2. 测量加载顺序与跳转耗时。优先获取目标页和可见页信息，逐步修正占位高度，撤销旧请求或忽略过期结果，继续复用现有画布回收、文件授权和失效逻辑。

验收

1. 在 2,000 段、含合并格大表、超长单段及 100 处问题样本上，首中尾定位准确，切换视图和返回不漂移，编辑和保存位置正确。报告同机前后测量与目标差距，未见收益不引入复杂渲染。
2. 300 页虚构 PDF 含混合页宽。首屏、首跳远页、连续点击、切文件和失权场景均核对。最后目标及高亮正确，返回保持位置，旧页不覆盖新页，连续操作后画布可回收。附 P95、峰值内存及低配实测状态。

未决事项处理
Q14　有测量才报改善。未做真实设备测试写待现场，设计偏离或新页面须单独批准。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_preview_api.py
$LASTEXITCODE

浏览器或前端验证先阅读上述入口所需配置，按测试要求在隔离环境运行。禁止指向真实站点。

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-U02.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-U02 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
