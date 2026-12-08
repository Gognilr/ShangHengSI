# V3.8 计划 · PDF 与扫描件结构层升级

2026-12-07 · 状态：**已发布并部署至 `172.16.11.252`（3.8.0，标签 `v3.8.0`）**。基线为 `main` 的 `33de0119`，正式服务器 `172.16.11.252` 现为 `3.8.0`（迁移 `0064`）。问题与架构取舍见 [open_questions.md](open_questions.md)（`V38Q-01` 起）。目标发布版本号 `3.8.0`，标签 `v3.8.0`。

## 〇、范围、原则与规则

**来源与目标**：采纳《PP-StructureV3 结构层 PoC 计划》及《Snap2Excel-PP 借鉴备忘》中经审核通过的高性价比部分，并承接 [V3.7.3](../v373/PLAN.md) 已落地的 `version=1` 表格逻辑网格（`V373-D-01`、`D-02`）。在不触碰文字识别层的前提下，解决扫描件密集有线表塌缩与纵向合并（`rowspan`）缺失、扫描无线框表、PDF 文字页非报价类无线框信息表、双栏排版阅读穿插问题，并让 PDF / 扫描表格与 DOCX 共用同一套逻辑网格完成确认页渲染、多级表头脱敏继承、本地金额核对与标书初审提取。

**核心原则（按 SPEC 2A 技术路线）**：
* **识别层不动**：继续沿用 `RapidOCR 3.10.0 + PP-OCRv6 small + DAZ + 半核禁自旋`（[V36-OCR-perf](../v36/reports/V36-OCR-perf.md)），不改识别模型、不改渲染 DPI。
* **确定性 CV / 几何优先，轻量模型凭门槛条件准入**：
  * 先在仓库外建立 20–30 页真实翻车黄金语料（冻结现有 `OcrLine` 输出，只评结构），跑清三臂数据；
  * 优先落地零新模型依赖的 **原图 CV 提线并查集重建 + `rowspan/colspan` 反推 + Snap2Excel-PP 几何纠错三规则 + 确定性分栏/文字表扩展**（`S-01`、`S-02`）；
  * 结构模型（`M-01`）设为**条件准入卡**：必须使用 `onnxruntime` CPU 离线推理（半核线程、无 GPU）并通过零模型几何预筛分流触发。仅当 `P-01` 实测证明其在 `S-01 + S-02` 吃不下的扫描无线框/混排表上有显著净增益，且满足 **半核 CPU 触发页 P95 ≤ 5 秒/页、常驻内存增量 ≤ 2.0 GB、误触发率 < 10%** 时，经用户确认选型后接入；不达标则跳过 `M-01`，绝不硬塞重型模型。
* **技术栈硬红线**：任何镜像不得引入 `paddlepaddle`、`paddleocr`、`torch`、`transformers` 或 GPU 依赖；模型导出（如需）只在仓库外一次性容器中完成，生产运行严格遵守 [本地模型接入规范](../v31/design/local-models.md) 与 [deploy/models.yaml](../../deploy/models.yaml)。

**不做**：
* 新增侧栏菜单、页面或数据库迁移（PDF 与扫描表格复用 `TaskFile.docx_grid` 的 `version=1` JSONB 结构保存逻辑跨度，不存原文，见 `V38Q-03`）。
* 新建独立重型结构容器：解析属于交互主线，须在无 GPU 基线机（10 vCPU、15 GiB）同步可用。
* 用视觉模型重做跨页续表合并：单页表提准后，继续由 `redaction/tables.py` 的 `continued_tables` 在逻辑层跨页拼接。
* 改动模型网关、出口复检规则或任务归属权限；`V36-OCR-perf` 遗留的实体识别（NER）提速另行立项，不混入本版。

**执行顺序**：
**`V38-00` → `V38-P-01`（停点：用户确认 M-01 准入或跳过）→ `V38-S-01` → `V38-S-02` → `[V38-M-01]` → `V38-G-01` → `V38-B-01` → `V38-Z`**

**规则（沿用 V3.6～V3.7.3）**：
* 在 `main` 上串行，一次一卡，每卡单独开新会话；全阶段任务统一使用 **NEON** 执行。开工只读 `CLAUDE.md`（另按需读 `AGENTS.md`）、本节、当前卡、关联规范、上一卡报告与 `git log`。
* 提交说明以任务编号开头（英/日语），小步提交；`git add` 只暂存本卡列出的具体路径，**保留工作区中不属于本卡的既有未提交改动**（如发票客户端目录等）。
* 真实标书与真实合同只在本机仓库外目录评测，原文、真实名称、金额、密码绝不进仓库、日志或报告（两组过期公开标书按 `V34Q-39` 执行）；仓库内测试只放虚构改写样本。
* 需要下载外部模型权重或工具包时，先列出文件、来源、许可证与大小，取得用户同意后再下载（`V31Q-06`）。
* 后端测试一律在 Docker Python 3.12 与带 pgvector 的 `aireview-db` 中跑本卡专项；前端改动跑 `npm --prefix frontend run build`；整仓全量测试只在 `V38-Z` 集中跑一次。
* 执行卡不改 `docs/SPEC.md`、`CLAUDE.md` 与 `AGENTS.md`，修改建议写进各卡一页报告（`docs/v38/reports/`），由 `V38-Z` 统一合并。

---

## 一、任务表

| 编号 | 任务与交付 | 依赖 | 执行模型与强度 | 验收停点 | 状态 |
|---|---|---|---|---|---|
| V38-00 | 结构层方案审核与 V3.8 基线规划 | 3.7.3 | NEON · high | 用户确认本计划后开工 | 已确认（2026-12-07，本文件及 `open_questions.md`） |
| V38-P-01 | 黄金语料冻结与三臂基准对跑（基线 / CV+纠错 / ONNX结构+纠错） | 00 | NEON · high | 对照表交用户拍板 M-01 去留 | 已完成（2026-12-07，NEON，docs/v38/reports/V38-P-01.md） |
| V38-S-01 | 扫描页有线表 CV 并查集网格、`rowspan` 与几何纠错层 | P-01 | NEON · high | 虚构印章断线/跨行表专项通过 | 已完成（2026-12-08，NEON，docs/v38/reports/V38-S-01.md） |
| V38-S-02 | PDF 文字页无线框信息表、双栏阅读顺序与延后页眉页脚 | P-01 | NEON · high | 文字表、双栏与延后页眉专项通过 | 已完成（2026-12-08，NEON，docs/v38/reports/V38-S-02.md） |
| V38-M-01 | 按需分流轻量 ONNX 结构模型接入（条件卡，按 P-01 决定去留） | S-01、P-01 确认 | NEON · high | 断网 `model-check --smoke` 与性能达标 | 已跳过（2026-12-08，用户采纳 V38-P-01 建议） |
| V38-G-01 | 统一表格逻辑网格：PDF/扫描表接入确认页、列头脱敏与金额核对 | S-01、S-02（及 M-01） | NEON · high | 确认页跨度渲染与脱敏/核对对格走通 | 已完成（2026-12-08，NEON，docs/v38/reports/V38-G-01.md） |
| V38-B-01 | 标书初审与单证核对的结构层联动校准及公开标书复测 | G-01 | NEON · high | 标书专项通过 + 本机公开标书前后对照 | 已完成（2026-12-08，NEON，docs/v38/reports/V38-B-01.md） |
| V38-Z | 集中复核、规范合并、版本 3.8.0、整仓全量与候选归档 | 全部前卡 | NEON · high | 整仓退出码 0；推标签与升级前问用户 | 已完成（2026-12-08，NEON，docs/v38/reports/V38-Z.md；已推 `v3.8.0` 并升级 172.16.11.252） |

---

## 二、实施卡

### V38-P-01 · 黄金语料冻结与三臂基准对跑（仓库外 PoC）

* **文件**：仓库内只写 `docs/v38/reports/V38-P-01.md` 与 `docs/v38/open_questions.md`；评测脚本、候选模型与样本一律放在仓库外本机目录（如 `E:/商衡评测-v38-struct/`），**不改商衡任何生产代码**。下载外部候选权重前先列清单经用户同意。
* **黄金语料（Golden）与冻结纪律**：
  * 从 `3.7.3` 现有解析确实翻车的真实/公开过期材料中抽 20–30 页，四类真缺口各 ≥ 5 页：① 扫描密集有线报价表（含纵向合并 `rowspan` 或印章断线退回 `ocr_block`）；② 扫描无线框/半线框表；③ PDF 文字页非纯数字无线框信息表（业绩、人员资历等被 `_text_tables` 过滤的页）；④ 多栏混排页与标书延后 OCR 页眉页脚页。
  * 先用 `3.7.3` 的 `ocr.py`（PP-OCRv6 small）与 `pdfplumber` 提取并**冻结每页文字行与坐标**，人工标注逐格真值（表区域、总行列、每格 `row/col/row_span/col_span` 及文字归属、块阅读顺序、页眉页脚）。跑前冻结基线与评分口径；严禁为让数字好看修改基线，确有标注笔误须列明细经用户同意。
* **三臂同口径对跑**：
  * **臂 A（现行对照组）**：`3.7.3` 生产 `pdf.py` + `ocr_table.py`。
  * **臂 B（纯确定性增强）**：原图 CV 提线并查集重建 + `rowspan/colspan` 反推 + Snap2Excel-PP 几何纠错三规则 + 文字表信息列名扩展 + XY-Cut 分栏。
  * **臂 C（轻量 ONNX 结构模型 + 几何纠错）**：在 `onnxruntime`（开 DAZ、禁自旋、锁半核线程：本机 8 线程 / `.252` 服务器虚构页 14 线程）上运行表格结构/版面 ONNX 候选模型（如导出 ONNX 的 StructureV3 表格子模块或同源轻量 SLANet-plus / RapidTable，Apache-2.0），叠臂 B 的零模型几何触发器与纠错三规则。
* **评分与停点**：逐单元格比对统计单元格行列与跨度完全正确率、整表完全正确占比、跨页续表拼接正确率、阅读顺序与页眉页脚一致率、半核 CPU 中位/P95 耗时、进程峰值内存增量、普通页误触发率。输出一页对照表与触发规则建议，**停下请用户决定 `V38-M-01` 是准入开发还是跳过**。

### V38-S-01 · 扫描页有线表 CV 并查集网格、`rowspan` 与几何纠错层

* **文件**：`backend/app/parsing/{ocr_table,model}.py`、`backend/tests/test_parse_image.py`、`backend/tests/test_parse_pdf_layout.py`（及 `backend/tests/fixtures/` 下新增虚构扫描表格图片）。
* **有线表并查集与双向合并**：
  * 保留 `ocr_table.py` 既有的 RGB 最大通道去红章与长横线旋正；升级网格提取为自适应线条提取 + 交点/断线容差并查集重建。
  * 同时检测同行内竖线缺失（`col_span > 1`）与同列内横线缺失（`row_span > 1`），校验合并区域是否构成严格矩形；主格固定在左上角 `(row, col)`，延续格不重复产出 `table_cell` 文本节点，但在返回的表格结构中完整记录 `column_count` 与各格跨度。
  * 密集有线表兜底门槛：重提网格须满足合并区严格矩形、格内文字保留量 ≥ 95%、落入率达标；否则安全回退，不吞字、不阻断解析。
* **引擎无关几何纠错层**（借鉴 Snap2Excel-PP，Apache-2.0，封装为独立纯函数供 CV 网格及可选的 `M-01` 共用）：
  * ① 漏判 `rowspan` 修正：文字框纵向跨过多条水平网格线且列内无分隔文本时，按框吸附网格线反推 `row_span`；
  * ② 误合并相邻行拆分：同一格内多行文字分属不同网格行且存在水平分隔证据时，按网格 bbox 拆回独立行格；
  * ③ 溢出表外行过滤：紧贴表头上方或表尾下方的说明行按行中心 `y` 过滤出表，归还 `rest` 走普通 `ocr_block`。
* **验收**：构造虚构扫描报价表样本（含纵向合并分组、横向小计合并、红章压线、表尾紧贴备注行），验证行列号、跨度元数据、文字零丢失及异常回退。

### V38-S-02 · PDF 文字页无线框信息表、双栏阅读顺序与延后页眉页脚

* **文件**：`backend/app/parsing/{pdf,ocr,image}.py`、`backend/app/bid/pipeline.py`、`backend/tests/test_parse_pdf.py`、`backend/tests/test_parse_pdf_layout.py`。
* **文字页表格跨度与无线框信息表**：
  * `pdfplumber` 线框表提取时，根据 `row.cells` 中单元格 bbox 与表列/行网格边界同步算出 `row_span` 与 `col_span`（空主格保留格位，被合并覆盖的 `None` 子格指向左上主格）。
  * 扩展 `_text_tables` 受限兜底：除原“前 5 行含两类报价表头 + ≥3 列纯数字”外，新增信息表分支——表头行含 ≥2 个已知列名（复用 `redaction/tables.py` 已知表头词表：序号、姓名、单位名称、项目名称、规格型号、合同金额、签订日期等）且表头无纯数字，后续连续 ≥2 行每行 ≥3 列在列边界上稳定对齐，遇到连续两行单格叙述或宽段落即截止；不满足条件的整张丢弃，杜绝把普通条款切成单元格。
* **双栏阅读顺序（确定性 XY-Cut 栏缝投影）**：
  * 对文字页表外文本行与扫描页表外 `OcrLine`，在 `merge_lines` / `_merge_blocks` 前检测竖向贯通栏缝：当页面中部（横坐标 35%–65%）存在无跨栏文字块穿过的空白带，且左右两侧均至少有 4 行独立正文时，先排跨栏顶块，再按“左栏上→下、右栏上→下”输出块序；底部签章左右并排（行数少或位于页尾签字栏）保持既有顺序不变。
* **延后 OCR 页眉页脚补标**：
  * 标书投标文件在 `bid/pipeline.py` 完成 `ocr_pages` 延后识别落库时，按该文件全部页面高度与非表格节点补跑一次 `pdf._mark_running`，使延后 OCR 页的重复页顶/页底短块与同步解析一样标为 `part=header / footer`（不参与外发与比对，覆盖说明照列）。
  * 更新解析标识为 `pdf-2`、`image-2`。
* **验收**：用虚构双栏技术规范 PDF、无线框人员业绩表 PDF、含线框纵跨表头的文字报价 PDF 及延后 OCR 多页样本跑专项测试，核对块序、单元格定位与 `part` 标记。

### V38-M-01 · 按需分流轻量 ONNX 结构模型接入（条件卡）

* **前置**：仅在 `V38-P-01` 确认达标且用户批准选型后执行；若 `P-01` 决定不引模型，本卡状态标为“已跳过”，直接转 `V38-G-01`。
* **文件**：`deploy/models.yaml`、`deploy/licenses/models/`、`deploy/.env.example`、`deploy/docker-compose.yml`、`deploy/scripts/build_release.sh`、`backend/models/`（仅 `MANIFEST.sha256`）、`backend/scripts/`（离线导出脚本）、`backend/app/parsing/{struct_onnx,ocr_table,pdf,image}.py`、`backend/app/cli.py`、`docs/ops/运维说明.md`、`backend/tests/test_local_models.py`。
* **接入与分流**：
  * 模型仅用 `onnxruntime` CPU 推理，会话开启 `set_denormal_as_zero=1`、关闭自旋，线程数从 `STRUCT_THREADS` 读取（默认半核），在 `worker.ocr_slot()` 内串行复用，常驻内存增量控制在核准预算内。
  * **零模型几何预筛触发**：普通文字页与普通段落扫描页一律不调结构模型；仅当扫描页 / 图片区域经 `S-01` 未能提取出有效线框表，且页面 `OcrLine` 满足多行多列 X 轴簇对齐特征（无线框表候选）时，才调用结构模型并经 `S-01` 几何纠错层输出表格网格；模型置信度不足或网格非法时回退 `ocr_block`。
  * 按 [local-models.md](../v31/design/local-models.md) 第七节配齐 `models.yaml`、`MANIFEST.sha256`、Apache-2.0 / MIT 许可证文本、`python -m app.cli model-check <id> --smoke` 断网冒烟及运维说明三档推荐值。
* **验收**：`--network none` 下 `model-check --smoke` 通过；虚构无线框扫描报价单产出 `table_cell` 与网格，普通段落扫描页零触发、耗时不变。

### V38-G-01 · 统一表格逻辑网格：PDF/扫描表接入确认页、列头脱敏与金额核对

* **文件**：`backend/app/parsing/{model,pdf,image,docx_images}.py`、`backend/app/tasks/{pipeline,service,schemas}.py`、`backend/app/bid/pipeline.py`、`backend/app/redaction/{tables,quotes,outbound,engine}.py`、`backend/app/checks/amounts.py`、`frontend/src/components/ConfirmCanvas.vue` 及对应前后端专项测试。
* **统一 `version=1` 网格保存**：
  * `pdf.py`、`image.py` 及 `docx_images.py` 将解析出的表格结构组装为与 `DocxGrid` 同构的 `version=1` 逻辑网格（表 `loc` 形如 `F1-PG2-T1` 或 `F1-IM1-T1`，记录 `column_count`、每行 `cells` 的 `loc / row / column / col_span / row_span / merge_master_loc`），随 `TaskFile.docx_grid` 落库（不加表、不迁移，只含位置编号与整数跨度，不含任何原文）。
  * 标书延后 OCR（`ocr_pages`）补出扫描页表格时，增量合并更新该文件的网格列表。历史旧任务网格为 `null` 时行为完全不变；用户调用既有 `POST /tasks/{id}/reparse` 重解析后即获得新网格。
* **脱敏、外发与金额核对打通**：
  * 放开 `redaction/tables.py`、`quotes.py`、`outbound.py` 中“仅 `F\d+-T\d+` 走网格上下文”的限制，使带 `version=1` 网格的 PDF 与图片表格同样按真实 `col_span / row_span` 继承多级表头路径、计量单位、单价/金额/数量列提示及敏感信息列槽位，纵向分组格仅作用于其覆盖行。
  * 校准 `continued_tables` 与 `checks/amounts.py`：跨页续表在带跨度网格下按主格列范围对齐续接，并兼容非纯报价类的跨页信息表；报价明细本地核对（`L-01`～`L-03`）在纵跨分组列存在时不误报、不漏算、不重复计价。
* **确认页展示**：`ConfirmCanvas.vue` 对返回 `version=1` 网格的 PDF / 图片节点视图复用合并单元格画法，遮盖、撤销与拦截定位精确落回主格。
* **验收**：用含多级横跨表头 + 纵跨分组的虚构 PDF 文字报价表与扫描报价单各一份，端到端走通“解析 → 确认页网格展示 → 脱敏外发文本表头路径 → 本地单价×数量核对 → 模拟审核引用定位”；`npm --prefix frontend run build` 通过。

### V38-B-01 · 标书初审与单证核对的结构层联动校准

* **文件**：`backend/app/bid/{quotes,checks,requirements,results}.py`（仅改受 PDF/扫描表格跨度与页眉分离影响的读取处）、`backend/app/checks/consistency.py`（如需适配表格网格）、`backend/tests/` 下标书与单证专项测试、`docs/v38/reports/V38-B-01.md`。
* **校准要点**：
  * 核对标书初审的四项检查（关键条款响应、报价核对、证书与签章、跨投标人比对）在 PDF 文字表扩充、扫描表带 `rowspan/colspan`、双栏排序及延后 OCR 页眉页脚分离后的表现：分项报价与唱标价核对准确读取跨行表格；资格业绩/人员表从无线框文字表或扫描表中提准行记录；延后页眉标为 `header/footer` 后不误伤正文签章页线索，且 `V373-B-01/B-02` 的覆盖摘要计数口径保持一致。
  * 核对单证核对 / 助手表格核验（`run_table_checks`）在扫描形式发票与报价单上的金额一致性表现。
* **验收**：
  * 仓库内新增 2–3 个虚构标书/报价单 PDF 回归用例（跨页分项报价表、无线框业绩表、扫描有线报价表），Docker 专项通过。
  * 在本机用两组过期公开标书（`V34Q-39`，仓库外运行，报告只记页数、表数、耗时与前后命中变化计数，不写原文与金额）完成实测复核。

### V38-Z · 集中复核、规范合并与 3.8.0 候选交付

* **文件**：`docs/v38/`、`docs/SPEC.md`、`CLAUDE.md`、`AGENTS.md`（仅当 `M-01` 准入时更新本地模型清单描述）、`frontend/src/views/Login.vue` 及发布归档元数据。
* **交付与验收**：
  * 逐卡核对报告、`open_questions.md`、Golden 语料终盘指标、基线机内存/耗时预算及第三方借鉴/模型许可证文本（Apache-2.0 / MIT 随包归档）。
  * 将本阶段确认的解析版本（`pdf-2`、`image-2`）、PDF/扫描表逻辑网格、CV 纠错与分栏/页眉规则（及 `M-01` 若准入的模型条目）合并进 `docs/SPEC.md` 第 3、8.5、9.3 节；同步更新 `SPEC.md`、`CLAUDE.md`、`Login.vue` 版本号为 `3.8.0`。
  * 在同一候选提交上执行 `npm --prefix frontend run build` 与 Docker Python 3.12 + `aireview-db`（pgvector）整仓全量测试一次，落盘并回读数值退出码 `0`。
  * 构建 `3.8.0` 离线发布包（及自 `3.7.3` 的增量包），校验归档、镜像清单与 `SHA256SUMS`。出具 `docs/v38/reports/V38-Z.md` 后停下，等待用户授权推送 `v3.8.0` 标签及升级 `172.16.11.252`。
