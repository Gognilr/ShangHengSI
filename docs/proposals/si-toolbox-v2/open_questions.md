# 免登录办公工具箱二期 · 决策与待验

用户已确认页面并要求严格按原稿开发。设计、开发和验收分工按[页面还原与验收](页面还原与验收.md)执行。后续只追加需要核实的实际问题和用户决定，保留原稿。

| 事项 | 建议或核实动作 | 归属与当前状态 |
| --- | --- | --- |
| TB2Q-01　首页和交互 | 用户确认[桌面方案](screens/mainpage.png)、[窄屏方案](screens/mobile-home.png)和同版交互样稿。产品名“办公工具箱”，八图与[对照册](页面对照册.html)随文交付。Codex 定设计，反重力按稿还原，禁止自行发挥，缺稿交回设计会话 | 已确认设计，成品待验 |
| TB2Q-02　首发范围扩展 | [二期任务书](开发任务书.md)统筹 PDF、Office、OCR 三批。专用实例复用 Writer、Calc、现有离线识别和公共纯函数。匿名工具箱与主站保持隔离。实施分支按任务书约定为 feat/si-toolbox-v2 | 任务书已定稿，按卡派发，未启动开发 |
| TB2Q-03　PDF 子功能 | 已用本地 JAR（v0.46.2，SHA-256 `8062b24a...`）实测确认：`pdf-to-text` 走 PDFBox 且不受 `LibreOffice` 组限制，可独立启用；`add-page-numbers` 支持跳过封面（`2-N` 从 1 起编）；`overlay-pdfs` `SequentialOverlay` 支持 1 页底板重复套用、`overlayPosition` 0=上方/1=下方；`extract-images` 无图时返回 22 B 空 ZIP，适配器已拦截并报 `no_images_found`；`scale-pages` 仅支持标准纵向 A4（`595.3×841.9 pt`），横向页亦等比居中放入纵向 A4，`orientation` 保留契约待后续增强。去空白页坚持“本机勾选 + `remove_blank`/`remove_pages` 仅删确认页、禁止删空整份” | TB2-01 已实测闭环；`normalize_size` 横向 A4 纸框增强留待后续按需评估 |
| TB2Q-04　Office 打包 | 经用户 2026-12-29 确认联网构建专用镜像 `shangheng-toolbox-office:dev`（1.0 GiB，清单摘要 `6cc89e09d7d2`）。Debian `trixie-security` 已将 LibreOffice 升级至 `4:26.8.3.1-0+deb13u1`（原 `4:25.2.3-2+deb13u9` 已下架），已按同规则显式改钉 `libreoffice-{writer,calc,impress}-nogui=4:26.8.3.1-0+deb13u1`（MPL-2.0，主站 `converter/Dockerfile` 保持不变），配齐可分发字体 `fonts-noto-cjk`（`1:20240730+repack1-1`，SIL OFL 1.1）、`fonts-wqy-microhei`（`0.2.0-beta-4`，Apache-2.0/GPLv3）、`fonts-liberation`（`1:2.1.5-3`，SIL OFL 1.1）。已断网实测中文 DOCX/宽表 XLSX（`fit_to_page_width` 2→1 页）/含隐藏页 PPTX（3→2 页）/DOC/XLS/批量 ZIP 及双容器 6 页混合合并，峰值子进程 RSS 199.4 MiB | TB2-02 已实测闭环 |
| TB2Q-05　OCR 和版式 | 已实测闭环：复用锁定的 `pypdfium2==5.14.0` 原生 C API（`FPDFText_LoadFont` + `FPDF_TEXTRENDERMODE_INVISIBLE` + `FPDFPageObj_SetMatrix`）与 `fonts-wqy-microhei`（Apache-2.0/GPLv3 font exception）写入中文 CID 隐形文字层，零新增第三方 PDF 库。在 0°/90°/180°/270° 旋转页与非零 `CropBox` 下实测中文检索/复制完整、选区宽度对齐（误差 ≤1.2 pt）、原图渲染像素差为 0、混排页不重字。已从 `backend/app/parsing/` 抽离零依赖 `clause_no.py` 并将 6 个纯模块改用相对导入（对 `app.redaction.tables` 可选加载），独立镜像 `shangheng-toolbox-recognition:dev`（810 MB，清单 `32fc7d6982a7`）仅打包此 6 模块与锁定依赖，不含任何主站业务或测试包。复杂无线框表、手写与精确版式还原不作保证并在空表/低置信时返回明确提示 | TB2-03 已实测闭环 |
| TB2Q-06　配额与现场 | 按匿名容器 CPU/内存实测确定引擎限额、OCR 页数和临时空间。TB2-03 断网独立运行镜像实测（`cpus: 2.0`, `mem_limit: 1536m`, `OCR_THREADS=2`）：峰值 RSS 787.3 MiB、单页耗时 0.84–2.2 s、临时区峰值 2.5 MiB，建议并下发 OCR 默认上限 `TB_OCR_MAX_PAGES=30` 页（`limits.ocr.max_pages`）。离线包、图纸和打印样张分别记录 | 各卡给证据，TB2-Z 汇总。现场未执行 |
