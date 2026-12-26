# PRD-B04 · 让图片区域、OCR 计数和覆盖说明一致

[实施卡](../PLAN.md#prd-b04) · [任务清单](../TASKS.md) · [审核依据](../AUDIT.md#p2-02) · [决策事项](../open_questions.md)

以下整段用于单卡派发。本文件不构成执行授权。

```text
你负责商衡 SI 的 PRD-B04「让图片区域、OCR 计数和覆盖说明一致」。只执行获准的本卡范围。同一负责人集中完成，按可运行的小步验证，不为卡内每个问题单独派工。

先完整阅读 CLAUDE.md 与 AGENTS.md。计划目录为 docs/proposals/audit-20261226/。读 PLAN.md 第〇节和本卡、TASKS.md、AUDIT.md 所列问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对实际分支、git log、候选 SHA 与已有差异。未获授权不实施，不在 main 上开发，不自动创建或切换分支。仅按已有证据确认已完成部分。

依据　P2-02 · R09

完成依赖　PRD-B01

决策与停点　Q07 样本与风险阈值

开工与次序　需 B01 已签认的样本与分母。先确认区域，再按区域核对识别数。

集中处理　从同一份混合文档逐图建立来源、归属和状态，普通审核与标书复用同一口径。沿解析、确认、最终请求到导出逐项对照，分别验收区域边界与识别成功数。

修改范围和验证入口

文件　backend/app/parsing/docx.py、backend/app/parsing/docx_images.py、backend/app/parsing/image.py、backend/app/parsing/model.py、backend/app/tasks/pipeline.py、backend/app/bid/pipeline.py、backend/app/redaction/outbound.py、backend/app/tasks/schemas.py、backend/app/export/report_docx.py、backend/app/export/bid_docx.py、frontend/src/components/ConfirmWorkbench.vue、frontend/src/components/bid/BidStatus.vue、frontend/src/api/tasks.ts。

验证入口　backend/tests/test_parse_docx.py、backend/tests/test_parse_pdf_layout.py、backend/tests/test_parse_xlsx.py、backend/tests/test_image_ocr.py、backend/tests/test_a03_outbound.py、backend/tests/test_redaction_golden.py、backend/tests/test_ocr_structure_gate.py、backend/tests/test_bid_report.py、backend/tests/test_report_docx.py。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

专项要求　仅增补 backend/tests/fixtures/redaction_golden/ 下本卡虚构 .txt 和 .yaml 配对标注，识别不另写测试函数。涉及还原和出站以 golden 和 test_a03_outbound.py 验证。

专项要求　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

专项要求　标书界面另须通读 docs/v34/design/bid-frontend-spec.md。结构、文案、令牌和顺序照规范执行，偏离须事先确认，回执附“十条已自查”。

实施

1. 沿嵌套表格、合并单元格与浮动图片传递区域、页和节点信息。按照现行规则处理未识别来源，保留本地原件回看。抽验 PDF 重复页眉、Excel 隐藏行与嵌套表格，不把图片或签章本身发往模型。
2. 按图统计识别有效文字、无字、失败、尺寸跳过、预算耗尽和区域排除，定义去重及分类优先级。把未覆盖位置提交确认页和报告，印章识别不作签章有效性结论。

验收

1. 同一虚构串在正文、文本框、页眉页脚和两层表格中可分别定位，排除区域的 OCR 文字未进入请求，合格正文只出现一次。PDF 和 Excel 的未覆盖区域如实列出，不擅改其业务规则。
2. 一份混合样本涵盖证照、印章、损坏图、空白图、页眉、文本框及超限图。各互斥状态之和等于发现数，成功数只含有效文字。普通任务与标书提示、原件定位、导出一致。

未决事项处理
Q07　准许只读设计样本。无有效分母不得下总体覆盖结论，未获授权不得以真实材料或模型补数。

聚焦验证命令。在仓库根按受影响范围选用，确认过的同候选证据不重复跑。
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_parse_docx.py tests/test_parse_pdf_layout.py tests/test_parse_xlsx.py tests/test_image_ocr.py tests/test_a03_outbound.py tests/test_redaction_golden.py tests/test_ocr_structure_gate.py tests/test_bid_report.py tests/test_report_docx.py
$LASTEXITCODE

执行与交接
1. 先记录同一批虚构输入下的现状及反例。逐步复验，各条验收单独判定，已有修复可凭同输入实证销项。若有阻断，保留卡内已完成结果和剩余条件。与其他卡重叠先核共享证据，不得私自扩大范围。
2. 使用 PowerShell 5.1，后端只在 Docker Python 3.12 中执行，测试环境为 aireview-backend-test、aireview-test 网络和基于 aireview-db 镜像的 pgvector 测试库 aireview-test-db。只用隔离环境、虚构输入及模拟模型，不接真实模型、OA、密钥和生产环境，不下载外部文件。整仓仅在 Z 执行。不降断言，不新增脚本、样式或容器测试。
3. 保持 owner 隔离、原件只读加密、非所有者 404、local_only 零外发。仅现有模型网关和法律同步可按批准用途出网，不新增模型或中间件。财务沿用 Decimal、ROUND_HALF_UP。保护他人改动和项目规范，不改 CLAUDE.md、AGENTS.md、docs/SPEC.md 或设计文件。超出本卡范围先说明原因并停止相关步骤。
4. 除列明文件外，只能更新本目录 TASKS.md 本行、open_questions.md 本卡决定和 reports/PRD-B04.md。共用一份一页报告，按验收序号记录实际环境、输入、结果、命令、回读退出码、复用证据和未验风险。部分通过写进行中。未获提交授权不提交，获准后用 git add 指明具体文件，小步提交说明以 PRD-B04 开头，正文用英语或日语。不推送、合并、打标签、签发或部署。
5. 最后说明本卡范围、完成与未完成项、报告及下一张依赖已满足的卡号和备选执行者，停在本卡。
```
