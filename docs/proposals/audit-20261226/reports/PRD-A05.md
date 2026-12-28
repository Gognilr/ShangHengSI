# PRD-A05 回执 · 进行中（2026-12-28）

起点 `3249148e77c5275d375134fcfe685debc59f8878`；授权云端隔离工作树。依赖：[00](PRD-00.md) 固定基线；[A01](PRD-A01.md) 复用其构建并另验前端归档实物，不代替 VM、浏览器、业务打印或正式发行物验收。源码改前与 b62c092a 比对，独立程序、主站关于页和静态许可无差异。**3 组验收均未完整通过**。

| 分项 | 改前／改后、证据及停止条件 |
|---|---|
| A05 §1 独立工具 | E1：虚构两行 `样张 < 8 &amp; "甲"-乙 >`、`第二行`。旧版 buildPagePreviewHtml 返回包含原始实体串的 HTML，解码后变成单个 &，与输入不同。6345d876 后模板不含水印正文；布局挂载后逐页通过 textContent 填字，保留透明度、角度、居中与预格式换行，旧配置文字仅读字符串。Node 24.24.0：三文件 node --check、git diff --check 均 0；同样输入 Node VM（布局真实函数、DOM 适配器）8 个断言 → 0。仅逻辑证据，不冒充浏览器或纸面。|
| A05 §1 两个真实入口 | E2：TICKETCHAN_TEST_BROWSER=/usr/bin/chromium node fapiao-print-master/scripts/test-regressions.js → 1，调试端口未启动；启动器 chromium --version → 127，缺真正 Chromium。新增单页／分纸总览字面结果断言未在真实浏览器执行。E3：用 Node 24 + 既有 playwright-core 执行 node --test frontend/tests/invoice-print-browser.cjs → 1，该次运行时缺 frontend/dist/invoice-print/pdf-lib.mjs，未进页面。后获 dist（见 E6），因同镜像浏览器仍缺且已明确验证，不重复启动。未重下依赖。主题／窗口：不适用，未进页面。独立重载、主站输出、原生 PDF 打印、已发行客户端未验；本轮追加逻辑见 E7、E8。 |
| A06 §1 声明 | E4：3e78cdd3 [分发矩阵](../distribution-matrix.md)。逐条比对根 LICENSE、COMMERCIAL_LICENSE／CLA／TRADEMARK、三语 README 与实际源页面、静态声明；旧 FSL 与当前根条款冲突。保留历史，正式文字与公开源码通道由权利人签认。未改关于页或发行条款，无新主站构建；同版 dist 部分已核（E6），页面交互及整套离线包未验。 |
| A06 §2 实物与授权 | E5：sha256sum 两个 checkout 中的 PDFium DLL → 0，二者同为 a487e1d2…e6905；官方桌面配置未列该 DLL 许可文指向的第三方目录。已核独立版 15 件附属声明、锁与模型清单；FFmpeg/LibreOffice、ECharts/PDF.js、字体、模型、Sumatra 源码、WebView2、OCR 逐项所见与缺口见矩阵。无正式包、镜像 ID、对应源码与书面签收，不放行任何对应的对外交付物。 |

**E6 · 实际静态制品（非浏览器）**：`git diff --stat 49aa0c78..HEAD -- frontend` 无差异；`sha256sum ShangHengSI-A01-ui-49aa0c78.tar.gz` = `0bfe62f86b428a6d9cdcfc637883c0bc83d36fdb301100d056014217fd7815cb`。检查路径、类型、重复和体量后隔离解压，485 项（476 文件、9 目录）；实际主 JS 与 THIRD-PARTY.txt 均含旧 FSL。15/15 票面组件许可、2/2 OFL 及 PDF-lib/JSZip ESM 哈希匹配；102/102 WOFF2 匹配（99 文件 + 3 CSS 内嵌），退出 0。未见 Docker 离线包、原生安装包及法律签认，不等于 Q06 放行。

**E7 · 定向扩围实做**：用户明确「授权这3处定向扩围（推荐）」；fd513e74553b8333ee4f9ecbb35577bed7d07417：原位 textarea 保留历史换行，单页和总览按行居中；后备浏览器仅已占槽位写 textContent，单双面空页及相纸无印；原生 render_watermark 逐行按实际字宽栅格化、统一旋转和透明度，去掉正文日志。用原 E1 文字，Node 运行前后真实 fallbackPrint 函数配文档/打印适配器，旧 0 印 → 新 2 印/4 页（2 分隔空页，原布局 HTML 相同），20 断言 → 0。未实际打印。真实浏览器新增设置保存、回读与后备断言，未运行。

**E8 · 有限资源与错误闭环**：用户随后「三项一并授权（推荐）」明确允许原生真实尺寸拒绝及同文件调用端传播。1cc2aa39：原位提示且保留超限输入／历史配置，不截断；正常打印/保存、后备入口按保守 300DPI 估算拒绝预算外文字（至多 256 字、12 行、字号 5–50mm、两份位图各 1600 万像素／16384 边长）。7 个小输入预算断言和 3 个后备拒绝弹窗断言（同一文字改 50mm、无分配）→ 0，短单行及关闭水印通过。967745a6：原生按实际字体计算尺寸再检查原图与旋转图上限，缺字体、过长、超尺寸、图像及版面编码/解码报错；generate_pdf_passthrough 错误向外层传播，明确启用非空水印时不进入无水印 printpdf 回退，也不报完成。未扩大协议，未改许可。Node --check 与 git diff --check → 0。新增 Rust 几何/缺字体及 Windows 中文透明度、旋转尺寸小样；当前 rustc/cargo 不存在（127），未编译执行，无实物通过结论。

**E9 · 统一候选补验阻断**：04e10ce61442f2b5ca9ef89ed8bb1315c80124cf 对 25a0b353b233ffe9b60f7c359c859f25999ba1f8 的 fapiao-print-master 差异为零，退出 0。云端 chromium 版本探测仍 127，底层 /usr/lib/chromium/chromium 不存在；未发现可执行替代核心，复用 A01 同云环境已有私有浏览器回环探针拒绝证据。未重复任何测试、未出产品截图/PDF、未访问个人机器或上传源码。最小补验：独立 Edge 临时 profile、Node/CDP、真实同 SHA 页面及两张虚构小图；输入 E1、单页/总览、存储重载、浏览器后备窗口用 Page.printToPDF（不调系统印机）、空白页与短单行对照，同样文字 50mm 明确拒印且不生成新输出。预计具备工具条件后 10–20 分钟；Windows 原生与实际印机分别验收。日志 PRD-A05-cloud-browser-blocker-04e10ce6.txt。不将启动器退出码计为 UI 测试结果。

**保留停点**：真实 Chrome 单页/总览/历史重载/打印，主站已有只读浏览器抽查，Windows 同版原生编译、中文字体 PDF 逐行像素与实际打印、已发行客户端行为；原生边界/错误回归需在具备工具链的隔离 Windows 执行。无真实包或协议变化；Q06 权利人、法务、发行负责人签认独立，未代签，正式文案未改。未合并、推送、签发、发布、部署或接触个人电脑。3 组验收仍未整组通过。
