# PRD-A05 回执 · 进行中（2026-12-28）

起点 `3249148e77c5275d375134fcfe685debc59f8878`；授权云端隔离工作树。依赖：[00](PRD-00.md) 固定基线；[A01](PRD-A01.md) 复用其构建并另验前端归档实物，不代替 VM、浏览器、业务打印或正式发行物验收。源码改前与 b62c092a 比对，独立程序、主站关于页和静态许可无差异。**3 组验收均未完整通过**。

| 分项 | 改前／改后、证据及停止条件 |
|---|---|
| A05 §1 独立工具 | E1：虚构两行 `样张 < 8 &amp; "甲"-乙 >`、`第二行`。旧版 buildPagePreviewHtml 返回包含原始实体串的 HTML，解码后变成单个 &，与输入不同。6345d876 后模板不含水印正文；布局挂载后逐页通过 textContent 填字，保留透明度、角度、居中与预格式换行，旧配置文字仅读字符串。Node 24.24.0：三文件 node --check、git diff --check 均 0；同样输入 Node VM（布局真实函数、DOM 适配器）8 个断言 → 0。仅逻辑证据，不冒充浏览器或纸面。|
| A05 §1 两个真实入口 | E2：TICKETCHAN_TEST_BROWSER=/usr/bin/chromium node fapiao-print-master/scripts/test-regressions.js → 1，调试端口未启动；启动器 chromium --version → 127，缺真正 Chromium。新增单页／分纸总览字面结果断言未在真实浏览器执行。E3：用 Node 24 + 既有 playwright-core 执行 node --test frontend/tests/invoice-print-browser.cjs → 1，该次运行时缺 frontend/dist/invoice-print/pdf-lib.mjs，未进页面。后获 dist（见 E6），因同镜像浏览器仍缺且已明确验证，不重复启动。未重下依赖。主题／窗口：不适用，未进页面。独立重载、主站输出、原生 PDF 打印、已发行客户端未验。 |
| A06 §1 声明 | E4：3e78cdd3 [分发矩阵](../distribution-matrix.md)。逐条比对根 LICENSE、COMMERCIAL_LICENSE／CLA／TRADEMARK、三语 README 与实际源页面、静态声明；旧 FSL 与当前根条款冲突。保留历史，正式文字与公开源码通道由权利人签认。未改关于页或发行条款，无新主站构建；同版 dist 部分已核（E6），页面交互及整套离线包未验。 |
| A06 §2 实物与授权 | E5：sha256sum 两个 checkout 中的 PDFium DLL → 0，二者同为 a487e1d2…e6905；官方桌面配置未列该 DLL 许可文指向的第三方目录。已核独立版 15 件附属声明、锁与模型清单；FFmpeg/LibreOffice、ECharts/PDF.js、字体、模型、Sumatra 源码、WebView2、OCR 逐项所见与缺口见矩阵。无正式包、镜像 ID、对应源码与书面签收，不放行任何对应的对外交付物。 |

**E6 · 实际静态制品（非浏览器）**：`git diff --stat 49aa0c78..HEAD -- frontend` 无差异；`sha256sum ShangHengSI-A01-ui-49aa0c78.tar.gz` = `0bfe62f86b428a6d9cdcfc637883c0bc83d36fdb301100d056014217fd7815cb`。检查路径、类型、重复和体量后隔离解压，485 项（476 文件、9 目录）；实际主 JS 与 THIRD-PARTY.txt 均含旧 FSL。15/15 票面组件许可、2/2 OFL 及 PDF-lib/JSZip ESM 哈希匹配；102/102 WOFF2 匹配（99 文件 + 3 CSS 内嵌），退出 0。未见 Docker 离线包、原生安装包及法律签认，不等于 Q06 放行。

**最小扩围停点**（卡未列，未改）：① 独立 src/index.html:328 真实单行 input 会丢换行；建议原位多行输入。② 独立 src/print.js:927–1077 浏览器 fallbackPrint 未渲染水印；建议按占用槽写文本节点，复核空页无印。③ 独立 src-tauri/src/pdf_engine.rs:4159–4228 原生位图仅同一基线绘字，且记录水印原文；建议只改该函数按行栅格化、去正文日志。对同一 E1 输入，在真实浏览器和有测试中文字体的 Windows/离线客户端分别保存、重开、打印；保留其余开关及样式。Q06 三方签认独立，未代签。表中未取得的制品不以源码或构建声明替代。未改主站产品、合并、推送、签发、发布、部署或接触个人电脑。
