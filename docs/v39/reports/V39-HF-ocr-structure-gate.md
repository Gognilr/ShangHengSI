# V39-F3 · 先验证报价归属，不重复引入结构模型

**范围**：仅离线脚本，不改生产解析、模型清单、依赖、接口或数据库。V3.8 已有裁线、跨度、几何纠错、原页定位；[V38-P-01](../../v38/reports/V38-P-01.md) 的 45 页旧试验，确定性方案逐格 77.9%，SLANet_plus 无端到端增益，StructureV3 为 74.1%，峰值内存增量约 1.17 GB。不是本轮数据，不重新下载模型。

**增量**：`backend/scripts/ocr_structure_gate.py` 的 baseline 共用现有 RapidOCR 和线框网格；shadow 仅在现路径未识别到表时尝试清晰的六列报价表，要求独立框、唯一表头与货币依据、数量与单价乘积对得上、至少三行且连续，金额用 Decimal；结果一律是待核候选。连字、断行、可疑合计或单位不清宁可无结果（不证明页面没有报价）。不是 PP-StructureV3，不进入对用户的判定。score 同时验金额、币种单位、行列、表头、单元格与单位的原页框；重复输出或多余高可信金额也能否决。全额错列但字符串仍出现在本页不会得分。

**盲测纪律与判定**：输入清单钉住图片 SHA、源文档组、尺寸、独立冻结的标注摘要。开发与留出按文档组隔开，近重复变体同组。两个运行臂只读清单与图，score 才读真值；不同人负责封存/解盲。随仓用例复用公开虚构样本：1 张开发预热，2 张同组复杂表（25 个单价/合价格），2 张普通对照；仅评分器验收，不能充当现场盲集。新盲集需另经授权，仅在内网运行，标注完整金额区，至少 20 张复杂、20 张普通对照、3 个留出文档组。任一高置信错额/错列/错单位/错定位、普通页平白产出金额表、分流误触率 ≥10%、可信正确格退步或总无净增益均 No-Go。

**仅同机 CPU**：同一 Linux CPU 主机、镜像、亲和核、线程、输入、200 DPI、同一开发页全程预热一次；各臂用独立进程，无网络、无 GPU。记录 CPU/逻辑核、实际亲和集、OpenCV/ORT/引擎版本、OCR 权重 SHA，强制并回读每个 ORT 会话仅 CPU provider 和线程数。热机 P95 包含图像解码+OCR+结构，不能与 V3.8 结构增量口径直接比；超过 5 s 不放行。内存为各进程峰值 RSS，不是新增模型大小。回放或不可比条件不展示耗时/内存，人员须另核导入回执的真实性。独立开发时尚未运行真实 OCR；随后 [联合 Docker 验证](https://github.com/Gognilr/ShangHengSI/actions/runs/48554169544) 用包内实际 RapidOCR、同机同 2 线程跑了虚构留出页，两臂均为 10/25 格联合核验正确、各 2 格高置信候选未通过，No-Go。未用授权现场集或目标办公 CPU，不报告相对于现场的速度或准确率，不批准生产分流。

在已有的 CPU Docker 评测镜像内（`--network none --cpuset-cpus 0-3`，只读虚构输入、输出落私有临时目录），设置 `SI_OCR_BENCH_HOST=bench-a OCR_THREADS=4`。从 backend 目录分别运行 `python scripts/ocr_structure_gate.py baseline tests/fixtures/ocr_eval/structure_inputs.json tests/fixtures/ocr_eval /tmp/a.json` 和同命令的 `shadow ... /tmp/b.json`。再运行 `python scripts/ocr_structure_gate.py score tests/fixtures/ocr_eval/structure_inputs.json tests/fixtures/ocr_eval/structure_gold.json /tmp/a.json /tmp/b.json`。退出 1 表示输入/运行失败；2 为 No-Go（虚构包必为 2）；0 仅允许人工复审，不自动推广。在同一容器先后起独立进程或仅共享受控输出卷；原始回执含识别字段，只看聚合计数，评测后销毁。专项：`pytest -q tests/test_ocr_structure_gate.py`。
