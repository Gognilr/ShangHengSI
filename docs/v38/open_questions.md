# V3.8 问题与决定

## V38Q-01 · 结构层基线纠偏与真缺口收敛

2026-12-07，V38-00。审核《PP-StructureV3 结构层 PoC 计划》时核对 `main`（`33de0119`）源码确认：
1. 文字识别层已是 `RapidOCR 3.10.0 + PP-OCRv6 small + DAZ + 半核禁自旋`（`backend/app/parsing/ocr.py`，100/500 页标书实测每 OCR 页 1.37–1.71 s），本阶段不动识别层。
2. V34-D-02 / D-03 已落地扫描页 OpenCV 线框表（`ocr_table.py`，含去红章、旋正、行内缺竖线 `colspan`）、PDF 文字页受限报价表兜底（`pdf.py:_text_tables`）、多页重复页眉页脚（`pdf.py:_mark_running`）和读表层跨页续表拼接（`redaction/tables.py:continued_tables`）。
3. V3.8 不重复建设上述已有能力，收敛聚焦四个真实缺口：① 扫描有线表的纵向合并（`rowspan`）与密集表断线/塌缩纠错；② 扫描无线框/半线框表；③ PDF 文字页非纯数字类的无线框信息表（业绩、人员表）；④ 双栏排版左右穿插阅读顺序与标书延后 OCR 页的页眉页脚标记一致性。

## V38Q-02 · 结构模型运行时红线与条件准入门槛

2026-12-07，V38-00。原 PoC 草案拟“进程内调用 PaddleOCR，超时则只保留 GPU 路线”，与项目约束冲突，修正如下：
1. **运行时约束**：严禁在任何生产镜像引入 `paddlepaddle`、`paddleocr`、`torch`、`transformers`；目标服务器（`172.16.11.252`，28 vCPU Xeon E5-2630 v4）与基线配置（10 vCPU、15 GiB）均无 GPU，不设 GPU 路线。候选结构模型必须导出并在 `onnxruntime` CPU（半核线程：本机 8 / 服务器 14，开 DAZ、禁自旋）下评测与运行。
2. **两步走与准入停点**：先落零新模型的 CV 并查集 + Snap2Excel-PP 几何纠错三规则（`V38-S-01`、`S-02`）。轻量 ONNX 结构模型（`V38-M-01`）作为条件卡：仅当 `V38-P-01` 实测证明其在确定性方案之上有显著准确率净增益，且满足 **触发页半核 CPU P95 ≤ 5 秒/页、常驻内存增量 ≤ 2.0 GB、普通页误触发率 < 10%、零模型几何预筛分流** 时，经用户按 `docs/v31/design/local-models.md` 第七节确认后接入；否则跳过 `V38-M-01`。

## V38Q-03 · PDF 与扫描表格复用 `version=1` 逻辑网格协议

2026-12-07，V38-00。`V373-D-01`、`D-02` 已在 `TaskFile.docx_grid`（JSONB）中建立 `version=1` 表格逻辑网格（表列数、单元格起始行列、`col_span`、`row_span`、`merge_master_loc`，不含原文文本），并打通了 `ConfirmCanvas.vue` 合并格绘制与 `redaction/tables.py`、`quotes.py`、`outbound.py` 的多级表头继承。

V3.8 在 `V38-G-01` 中将 PDF 文字表、扫描表、图片表与 DOCX 内嵌图片表统一产出同构的 `version=1` 逻辑网格，直接存入 `TaskFile.docx_grid`（保持列名兼容，零 Alembic 迁移），同时放开 `redaction/tables.py` 对 `F\d+-PG\d+-T\d+` 与 `F\d+-IM\d+-T\d+` 表格标识的网格上下文匹配。旧任务 `docx_grid` 为空时维持既有回退逻辑不变，显式 `reparse` 后获得网格。

## V38Q-04 · 黄金语料（Golden）与样本安全边界

2026-12-07，V38-00。`V38-P-01` 的 20–30 页真实翻车文档、冻结的 `OcrLine` 输出及逐格真值标注一律存放于仓库外本机目录，原文、真实单位/人名、金额、密码不进入 Git 仓库、提交说明、日志或报告（两组过期公开标书遵循 `V34Q-39`）。真值基线与评分口径在开跑前冻结，不因迁就候选方案得分而逆向修改基线。各实施卡进入仓库 `backend/tests/fixtures/` 的自动化回归样本一律使用虚构改写内容。

## V38Q-05 · V38-P-01 三臂实测口径与 M-01 跳过建议

2026-12-07，V38-P-01。在仓库外 `E:/商衡评测-v38-struct/` 冻结 25 页四类真缺口黄金语料（`golden_truth.sha256: 946d315e...`）与 20 页普通对照页并完成同口径对跑（详报告 `docs/v38/reports/V38-P-01.md`）：
1. 本机两组公开过期标书的 171 个文字页中，业绩/清单表均为矢量有线表，无自然生成的 ≥3 列纯无线框信息表；为严格评测 `Cat 3`（非纯数字无线框信息表），抽取 5 页真实业绩/清单文字页，先由原矢量框线提取 100% 精确逐格真值，再仅剥离矢量框线（100% 保留原始字符与坐标）构造无线框对照输入，另加 1 页原页有线 `rowspan` 表。
2. 实测结论：臂 B（零新模型、+23.2 MB RSS）已将扫描密集有线表逐格正确率由 22.8% 提至 99.5%、双栏与延后页眉页脚提至 100.0%；臂 C1（`SLANet_plus` 7.8 MB，0.13 s P95，+80.6 MB RSS）虽在精确表框裁剪下的网页截图无线框表上可达 100%，但端到端零模型裁剪下净增益为 0.0%；臂 C2（PP-StructureV3 三模型 627 MB，1.61 s P95，+1.17 GB RSS）端到端净增益为 -3.8%。用户已于 2026-12-08 确认**跳过 `V38-M-01`**，直接按 `V38-S-01 → V38-S-02 → V38-G-01 → V38-B-01 → V38-Z` 推进。

## V38Q-06 · 扫描有线表并查集门槛与几何纠错层接口约定

2026-12-08，V38-S-01。落地 `ocr_table.py` 并查集网格与引擎无关几何纠错层时明确以下实现口径：
1. **严格矩形校验优先于容错强拼**：当扫描断线导致并查集连通分量构成非矩形（如 L 形）时，宁可整表安全回退 `ocr_block` 也不做外接矩形强拼，确保不串列、不吞字；在仓库外 Cat 1 冻结语料 7 页（1,199 格）实测 99.50%，未发生误拒。
2. **局部小框门槛**：要求有效有线表至少含 4 个非空单元格（`MIN_TABLE_CELLS = 4`）、水平落入率 ≥ 80%、格内非空白字符保留量 ≥ 95%，普通扫描对照页误检率为 0/14。
3. **跨度结构与 `version=1` 网格桥接**：`ocr_table.Cell` 保留 `row_span`/`col_span`，`ocr_table.Table` 保留 `column_count`/`row_count`/`bbox` 并通过 `model.build_grid_table` 导出 `DocxGridTable`，供 `V38-G-01` 直接装配落库，不改动既有 `image.py`/`pdf.py` 调用签名。

## V38Q-07 · 文字页无线框信息表、双栏 XY-Cut 与延后页眉页脚实现口径

2026-12-08，V38-S-02。落地 `pdf.py`、`ocr.py`、`image.py` 与 `bid/pipeline.py` 时明确以下口径：
1. **文字页表格跨度与空主格**：`pdf.extract_page_tables` 产出的 `PdfTable` 保留空主格及 `row_span`/`col_span` 并提供 `to_grid_table(loc)` 供 `V38-G-01` 装配 `version=1` 网格；`_parse_text_page` 仍只为非空单元格生成 `ParsedNode`，保持历史节点口径兼容。
2. **文字页双栏不破坏既有单栏页**：文字页先按词块间距构造保留栏缝的行视图跑 `ocr.split_two_columns`；未检出双栏时 100% 回退既有 `page.extract_text_lines()`，确保非双栏页零回归。页顶/页底 12% 内的居中短标题与页码不阻断正文栏缝，页尾 30% 签字栏不触发双栏切分。
3. **延后 OCR 页眉页脚补标与版本号**：标书投标文件全部 `ocr_pending` 页落库后立即按整份 PDF 页面高度与全部非表格节点补跑 `pdf._mark_running`；同步升级解析标识为 `pdf-2`、`image-2`。

## V38Q-08 · 统一 `version=1` 表格逻辑网格接入、重解析与跨度核对口径

2026-12-08，V38-G-01。打通 PDF 文字表、扫描表、图片表与 DOCX 内嵌图片表的 `version=1` 逻辑网格时明确以下实现口径：
1. **统一落库与旧任务 `reparse`**：`pdf.py`、`image.py` 始终输出 `DocxGrid(version=1)`（无表时 `tables=[]`），以此与历史旧任务的 `docx_grid=None` 区分；`tasks/service.py` 的 `reparse_docx_task` 与 `_docx_grid_notices` 同步覆盖 `pdf` / `jpg` / `png`，旧任务保持原回退行为，调用 `POST /tasks/{id}/reparse` 后获得新网格。
2. **多级表头纵跨格与信息列槽位**：`redaction/tables.py:docx_contexts` 对仅在多级表头内部纵跨的列头（`row + row_span - 1 <= 表头块末行`）按列头处理，向数据行延伸的非已知列名格仍作纵向分组；`information_slots` 结合网格表头路径补充敏感信息列槽位；`outbound.py` 对凡命中网格上下文的表格（含 `F\d+-PG\d+-T\d+`、`F\d+-IM\d+-T\d+`）输出表头/分组/单位后缀与 `SourceSpan`。
3. **跨页续表、金额核对与确认页保序**：`continued_tables` 放开至含 ≥2 个已知信息列名的非纯报价跨页信息表，有网格时按 `column_count` 与共享主格列边界对齐；`checks/amounts.py` 防护纵跨分组名含“合计/总计”误截断数据行，排除广义小计行并支持横跨合并合计格；`ConfirmCanvas.vue` 按 `populatedRoots` 保序渲染乱序合并网格，并在 `locate` 中经 `masterByCell` 将延续格定位落回主格。

## V38Q-09 · 标书初审与单证核对的结构层联动口径

2026-12-08，V38-B-01。完成标书初审与单证核对对 `version=1` 表格逻辑网格及页眉页脚分离的联动校准，明确以下口径：
1. **模块映射记录**：`PLAN.md` 实施卡文本所列 `backend/app/bid/quotes.py` 在仓库中实际对应 `backend/app/bid/pricing.py`（报价表与总价分析）与 `backend/app/bid/compliance.py`（工期/类似业绩等确定性符合项）；单证核对的 `version=1` 网格透传同时覆盖 `backend/app/checks/consistency.py` 与 `backend/app/checks/service.py`。
2. **标书节点页眉页脚过滤统一**：`bid/checks.py:_load` 过滤条件由 `part != "comment"` 统一为 `part.in_(("body", "textbox"))`，与 `bid/model.py`、`bid/results.py:_context` 对齐。延后 OCR 补标为 `header/footer` 的重复页眉页脚不再参与串标、报价、业绩与签章页速览，避免重复页眉误触发签章页，同时保持 `V373-B-01/B-02` 的覆盖摘要计数口径一致。
3. **跨页业绩表、多级表头与扫描图片核验**：`bid/compliance.py` 接入 `continued_tables(..., grids=grids)` 续接跨页类似业绩表，并支持多级表头二级行与 `name` 列 `row_span > 1` 继承；`checks/consistency.py` 改用 `layout.total_node()` 与 3 行表头回溯支持横跨合并合计格（`L-05/L-06`）及多级表头跨文件单价一致性（`L-19`）；`checks/service.py:run_table_checks` 扩展纳入 `jpg/png` 扫描表。
